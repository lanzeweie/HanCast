"""DLNA HTTP 处理器的内存测试。"""

from http.client import HTTPMessage
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from hancast_sidecar.protocol.server import DLNAHandler


@pytest.fixture
def handler():
    handler = DLNAHandler.__new__(DLNAHandler)
    handler.path = '/'
    handler.wfile = BytesIO()
    handler.send_response = Mock()
    handler.send_header = Mock()
    handler.end_headers = Mock()
    handler.send_error = Mock()
    return handler


def test_index_renders_css_and_device_name(handler):
    handler.friendly_name = '客厅 & 电视'

    handler.do_GET()

    body = handler.wfile.getvalue()
    handler.send_response.assert_called_once_with(200)
    handler.send_header.assert_any_call('Content-Length', str(len(body)))
    assert b'body { font-family:' in body
    assert '客厅 &amp; 电视'.encode('utf-8') in body


@pytest.mark.parametrize(('header', 'seconds'), [
    (None, 1800), ('Second-infinite', 1800), ('SECOND-300', 300), ('600', 600),
])
@pytest.mark.parametrize('renew', [False, True])
def test_subscribe_accepts_supported_timeout(handler, header, seconds, renew):
    handler.path = '/AVTransport/event'
    handler.headers = HTTPMessage()
    if header is not None:
        handler.headers['TIMEOUT'] = header
    protocol = SimpleNamespace(
        add_subscribe=Mock(return_value={'SID': 'uuid:test', 'TIMEOUT': f'Second-{seconds}'}),
        renew_subscribe=Mock(return_value=200),
    )
    handler.command_handler = SimpleNamespace(protocol=protocol)
    if renew:
        handler.headers['SID'] = 'uuid:test'
    else:
        handler.headers['CALLBACK'] = '<http://127.0.0.1/event>'

    handler.do_SUBSCRIBE()

    handler.send_response.assert_called_once_with(200)
    if renew:
        protocol.renew_subscribe.assert_called_once_with('uuid:test', seconds)
        handler.send_header.assert_any_call('TIMEOUT', seconds)
    else:
        protocol.add_subscribe.assert_called_once_with('AVTransport', 'http://127.0.0.1/event', seconds)
        handler.send_header.assert_any_call('TIMEOUT', f'Second-{seconds}')


@pytest.mark.parametrize('header', ['Second-invalid', 'Second--1', 'Second-', '900x'])
def test_subscribe_rejects_invalid_timeout(handler, header):
    handler.path = '/AVTransport/event'
    handler.headers = HTTPMessage()
    handler.headers['TIMEOUT'] = header
    handler.headers['SID'] = 'uuid:test'
    handler.command_handler = Mock()

    handler.do_SUBSCRIBE()

    handler.send_error.assert_called_once_with(400, 'Invalid subscription timeout')
    handler.command_handler.protocol.renew_subscribe.assert_not_called()

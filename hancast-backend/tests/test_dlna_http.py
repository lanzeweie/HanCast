"""DLNA HTTP 处理器的内存测试。"""

from io import BytesIO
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

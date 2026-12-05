"""通过内存流验证 DLNA 和 NVA 的 SOAP 请求体边界。"""

from http.client import HTTPMessage
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from hancast_sidecar.protocol.nva import http as nva_http
from hancast_sidecar.protocol.server import DLNAHandler, MAX_CONTROL_BODY_BYTES


@pytest.fixture(params=['DLNA', 'NVA'])
def control_request(request):
    handler = DLNAHandler.__new__(DLNAHandler)
    handler.client_address = ('127.0.0.1', 0)
    handler.headers = HTTPMessage()
    handler.wfile = BytesIO()
    handler.send_error = Mock()
    handler.send_response = Mock()
    handler.send_header = Mock()
    handler.end_headers = Mock()
    protocol = SimpleNamespace(call=Mock(return_value=b'<ok/>'))
    handler.command_handler = SimpleNamespace(protocol=protocol)
    handler.nva_service = SimpleNamespace(
        owns_soap=nva_http.owns_soap, soap_reply=Mock(wraps=nva_http.soap_reply),
    )
    if request.param == 'NVA':
        handler.path = '/NirvanaControl/control'
        service, action = nva_http.SERVICE_ACTION, 'GetAppInfo'
        arguments = ''
    else:
        handler.path = '/AVTransport/control'
        service, action = 'urn:schemas-upnp-org:service:AVTransport:1', 'Play'
        arguments = '<InstanceID>0</InstanceID><Speed>1</Speed>'

    handler.headers['SOAPAction'] = f'"{service}#{action}"'
    body = (
        '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/">'
        f'<s:Body><u:{action} xmlns:u="{service}">{arguments}</u:{action}></s:Body>'
        '</s:Envelope>'
    ).encode('utf-8')
    return handler, body


@pytest.mark.parametrize('size', [None, 0, 'sample', 256 * 1024 - 1, 256 * 1024])
def test_accepts_control_body_within_limit(control_request, size):
    handler, sample = control_request
    assert MAX_CONTROL_BODY_BYTES == 256 * 1024
    if size == 'sample':
        size = len(sample)
    body = sample.ljust(size, b' ') if size else b''
    if size is not None:
        handler.headers['Content-Length'] = str(size)
    handler.rfile = Mock(wraps=BytesIO(body))

    handler.do_POST()

    handler.rfile.read.assert_called_once_with(len(body))
    handler.send_error.assert_not_called()
    handler.send_response.assert_called_once_with(200)
    if handler.path == '/NirvanaControl/control':
        handler.nva_service.soap_reply.assert_called_once_with(handler.headers['SOAPAction'])
        handler.command_handler.protocol.call.assert_not_called()
        assert b'GetAppInfoResponse' in handler.wfile.getvalue()
    else:
        handler.command_handler.protocol.call.assert_called_once_with(body, caller_ip='127.0.0.1')
        handler.nva_service.soap_reply.assert_not_called()


@pytest.mark.parametrize(('headers', 'status'), [
    ([('Content-Length', str(256 * 1024 + 1))], 413),
    ([('Content-Length', '9' * 5000)], 413),
    ([('Content-Length', '-1')], 400),
    ([('Content-Length', 'invalid')], 400),
    ([('Content-Length', '')], 400),
    ([('Content-Length', '5'), ('Content-Length', '5')], 400),
    ([('Transfer-Encoding', 'chunked')], 400),
])
def test_rejects_control_body_before_read(control_request, headers, status):
    handler, _ = control_request
    for name, value in headers:
        handler.headers[name] = value
    handler.rfile = Mock(wraps=BytesIO())

    handler.do_POST()

    assert handler.send_error.call_count == 1
    assert handler.send_error.call_args.args[0] == status
    handler.rfile.read.assert_not_called()
    handler.send_response.assert_not_called()
    handler.command_handler.protocol.call.assert_not_called()
    handler.nva_service.soap_reply.assert_not_called()

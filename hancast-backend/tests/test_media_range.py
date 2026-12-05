"""使用临时文件和内存响应验证单区间媒体传输。"""

from io import BytesIO
from unittest.mock import Mock

import pytest

from hancast_sidecar.media.server import MediaHandler


@pytest.mark.parametrize(('header', 'status', 'content_range', 'body'), [
    (None, 200, None, b'abcdef'),
    ('bytes=1-3', 206, 'bytes 1-3/6', b'bcd'),
    ('bytes=3-99', 206, 'bytes 3-5/6', b'def'),
    ('bytes=4-', 206, 'bytes 4-5/6', b'ef'),
    ('bytes=-2', 206, 'bytes 4-5/6', b'ef'),
    ('bytes=-99', 206, 'bytes 0-5/6', b'abcdef'),
    ('bytes=6-', 416, 'bytes */6', b''),
    ('bytes=3-2', 416, 'bytes */6', b''),
    ('bytes=-0', 416, 'bytes */6', b''),
    ('bytes=1-2,4-5', 200, None, b'abcdef'),
    ('bytes=invalid', 200, None, b'abcdef'),
])
def test_served_media_range(tmp_path, header, status, content_range, body):
    media = tmp_path / 'sample.mp4'
    media.write_bytes(b'abcdef')
    handler = MediaHandler.__new__(MediaHandler)
    handler.path = '/media/sample'
    handler.served_files = {handler.path: str(media)}
    handler.headers = {'Range': header} if header is not None else {}
    handler.wfile = BytesIO()
    handler.send_response = Mock()
    handler.send_header = Mock()
    handler.end_headers = Mock()

    handler.do_GET()

    handler.send_response.assert_called_once_with(status)
    headers = dict(call.args for call in handler.send_header.call_args_list)
    assert headers.get('Content-Range') == content_range
    assert headers['Content-Length'] == str(len(body))
    assert handler.wfile.getvalue() == body

"""验证媒体响应声明 DLNA 拖动能力，以及代理对 HEAD 的支持。"""

from io import BytesIO
from unittest.mock import Mock

import pytest

from hancast_sidecar.media import server
from hancast_sidecar.media.server import DLNA_CONTENT_FEATURES, MediaHandler

REMOTE = "https://cdn.bilivideo.com/video.mp4"


def build(method, path, headers=None, **routes):
    handler = MediaHandler.__new__(MediaHandler)
    handler.command = method
    handler.path = path
    handler.headers = headers or {}
    handler.served_files = {}
    handler.proxy_targets = {}
    for name, target in routes.items():
        getattr(handler, name)[path] = target
    handler.wfile = BytesIO()
    handler.send_response = Mock()
    handler.send_header = Mock()
    handler.end_headers = Mock()
    handler.send_error = Mock()
    return handler


def sent_headers(handler):
    return {call.args[0]: call.args[1] for call in handler.send_header.call_args_list}


def upstream(status_code=200, headers=None):
    resp = Mock(status_code=status_code, headers=headers or {})
    resp.iter_content.return_value = iter([b"abcdef"])
    return resp


def fake_http(monkeypatch, get=None, head=None):
    http = Mock(get=Mock(return_value=get), head=Mock(return_value=head))
    monkeypatch.setattr(server, "http_requests", http)
    return http


@pytest.mark.parametrize(("method", "range_header", "status"), [
    ("HEAD", None, 200),
    ("GET", None, 200),
    ("GET", "bytes=1-2", 206),
])
def test_served_media_declares_byte_seek(tmp_path, method, range_header, status):
    # 渲染器先发 HEAD 再发 GET，两处都要看到声明才开放拖动
    media = tmp_path / "sample.mp4"
    media.write_bytes(b"abcdef")
    headers = {"Range": range_header} if range_header else {}
    handler = build(method, "/media/sample", headers, served_files=str(media))

    getattr(handler, f"do_{method}")()

    handler.send_response.assert_called_once_with(status)
    headers = sent_headers(handler)
    assert headers["contentFeatures.dlna.org"] == DLNA_CONTENT_FEATURES
    assert headers["Accept-Ranges"] == "bytes"


@pytest.mark.parametrize("upstream_headers", [
    {"Accept-Ranges": "bytes"},
    {"Content-Range": "bytes 1-3/6"},
])
def test_proxy_get_declares_byte_seek_when_upstream_supports_ranges(monkeypatch, upstream_headers):
    resp = upstream(headers={"Content-Type": "video/mp4", **upstream_headers})
    fake_http(monkeypatch, get=resp)
    handler = build("GET", "/proxy/abc", {"Range": "bytes=1-3"}, proxy_targets=REMOTE)

    handler.do_GET()

    headers = sent_headers(handler)
    assert headers["contentFeatures.dlna.org"] == DLNA_CONTENT_FEATURES
    assert handler.wfile.getvalue() == b"abcdef"


def test_proxy_get_does_not_declare_seek_without_range_support(monkeypatch):
    fake_http(monkeypatch, get=upstream(headers={"Content-Type": "video/mp4"}))
    handler = build("GET", "/proxy/abc", proxy_targets=REMOTE)

    handler.do_GET()

    assert "contentFeatures.dlna.org" not in sent_headers(handler)


def test_proxy_head_is_forwarded_as_head(monkeypatch):
    # 设备用 HEAD 询问内容能力，此前代理对 HEAD 一律回 404
    resp = upstream(headers={"Content-Type": "video/mp4", "Content-Length": "6", "Accept-Ranges": "bytes"})
    http = fake_http(monkeypatch, head=resp)
    handler = build("HEAD", "/proxy/abc", proxy_targets=REMOTE)

    handler.do_HEAD()

    http.get.assert_not_called()
    assert http.head.call_args.args == (REMOTE,)
    assert http.head.call_args.kwargs["allow_redirects"] is True
    handler.send_response.assert_called_once_with(200)
    headers = sent_headers(handler)
    assert headers["contentFeatures.dlna.org"] == DLNA_CONTENT_FEATURES
    assert headers["Content-Length"] == "6"
    assert handler.wfile.getvalue() == b""    # HEAD 没有响应体
    resp.close.assert_called_once()


def test_proxy_head_forwards_range_header(monkeypatch):
    resp = upstream(status_code=206, headers={
        "Content-Range": "bytes 0-99/79747223", "Content-Length": "100"})
    http = fake_http(monkeypatch, head=resp)
    handler = build("HEAD", "/proxy/abc", {"Range": "bytes=0-99"}, proxy_targets=REMOTE)

    handler.do_HEAD()

    assert http.head.call_args.kwargs["headers"]["Range"] == "bytes=0-99"
    handler.send_response.assert_called_once_with(206)
    assert sent_headers(handler)["Content-Range"] == "bytes 0-99/79747223"


def test_proxy_head_passes_upstream_status(monkeypatch):
    fake_http(monkeypatch, head=upstream(status_code=403, headers={"Content-Type": "text/plain"}))
    handler = build("HEAD", "/proxy/abc", proxy_targets=REMOTE)

    handler.do_HEAD()

    handler.send_response.assert_called_once_with(403)
    assert "contentFeatures.dlna.org" not in sent_headers(handler)


def test_proxy_head_upstream_failure_is_502(monkeypatch):
    http = fake_http(monkeypatch)
    http.head.side_effect = OSError("connection reset")
    handler = build("HEAD", "/proxy/abc", proxy_targets=REMOTE)

    handler.do_HEAD()

    assert handler.send_error.call_args.args[0] == 502

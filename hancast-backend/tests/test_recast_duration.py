import json
from unittest.mock import Mock
import pytest
from hancast_sidecar.models import session
from hancast_sidecar.renderer.mpv import MPVRenderer

URI = "https://example.invalid/video?signature=A"


def response(renderer, request_id, data):
    renderer.update_state(json.dumps({
        "request_id": request_id, "error": "success", "data": data
    }))


def test_recast_snapshot_requires_exact_playing_url():
    renderer = MPVRenderer()
    renderer.send_command = Mock(return_value=True)
    renderer.set_media_url(URI, recast_source=True)
    assert renderer.get_recast_duration(URI) is None

    for sample in [f"no\n19\n{URI}", f"yes\n19\n{URI}1", f"yes\nnan\n{URI}",
                   f"yes\n0\n{URI}", f"yes\n12.5\n{URI}"]:
        renderer.update_state('{"event": "file-loaded"}')
        request_id = renderer.send_command.call_args.args[1]
        response(renderer, request_id, sample)

    assert renderer.get_recast_duration(URI) == "0:00:12"
    assert renderer.get_recast_duration(URI.lower()) is None
    renderer.set_media_stop()
    assert renderer.get_recast_duration(URI) is None


def test_pending_snapshot_discarded_after_replacement_including_same_url():
    renderer = MPVRenderer()
    renderer.send_command = Mock(return_value=True)
    renderer.set_media_url(URI, recast_source=True)
    renderer.update_state('{"event": "file-loaded"}')
    old_request = renderer.send_command.call_args.args[1]

    renderer.set_media_url(URI, recast_source=True)
    renderer.update_state('{"event": "file-loaded"}')
    new_request = renderer.send_command.call_args.args[1]
    response(renderer, old_request, f"yes\n19\n{URI}")
    assert renderer.get_recast_duration(URI) is None
    response(renderer, new_request, f"yes\n43\n{URI}")
    assert renderer.get_recast_duration(URI) == "0:00:43"

    renderer.set_media_url(URI)
    renderer.update_state('{"event": "file-loaded"}')
    assert renderer.get_recast_duration(URI) is None


def test_remote_duration_wins_and_previous_poll_is_discarded(monkeypatch):
    protocol = Mock()
    monkeypatch.setattr(session, "DLNAProtocol", lambda: protocol)
    device = Mock()
    cast = session.DeviceCastSession(device, None)
    cast.start_poll = Mock()

    cast.play(URI, duration_hint="0:00:12")
    generation = cast._media_generation
    cast._update_progress(generation, {"TrackDuration": "NOT_IMPLEMENTED"})
    assert cast.cast_state.duration == "0:00:12"
    cast._update_progress(generation, {"TrackDuration": "00:00:14.500", "TrackURI": URI})
    assert cast.cast_state.duration == "00:00:14.500"
    cast._update_progress(generation, {"TrackDuration": "00:00:00"})
    assert cast.cast_state.duration == "00:00:14.500"

    cast.play(URI + "2")
    cast._update_progress(generation, {"TrackDuration": "00:00:57"})
    assert cast.cast_state.duration == "00:00:00"


def test_remote_different_track_drops_fallback(monkeypatch):
    monkeypatch.setattr(session, "DLNAProtocol", Mock())
    cast = session.DeviceCastSession(Mock(), None)
    cast.start_poll = Mock()
    cast.play(URI, duration_hint="0:00:12")
    cast._update_progress(cast._media_generation, {
        "TrackDuration": "00:00:00.000", "TrackURI": URI + "2"
    })
    assert cast.cast_state.duration == "00:00:00"


@pytest.mark.parametrize("value", [
    "0:00:00", "00:00:00.000", "00:60:00", "NOT_IMPLEMENTED", -1, "nan", None,
])
def test_unknown_durations_rejected(value):
    assert not session._has_duration(value)

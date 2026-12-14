from unittest import TestCase
from unittest.mock import Mock

from hancast_sidecar.commands import CommandHandler
from hancast_sidecar.protocol.nva.session import NvaSession


class TestTrayCastUrl(TestCase):
    def test_inactive_receiver_does_not_publish_old_url(self):
        handler = Mock()
        handler.device_sessions = {}
        handler.protocol.get_state_transport_state.return_value = "STOPPED"
        handler.protocol.get_state_url.return_value = "https://example.test/old.mp4"

        self.assertEqual(CommandHandler._get_cast_url(handler, {})["url"], "")

    def test_paused_receiver_preserves_complete_url(self):
        handler = Mock()
        handler.device_sessions = {}
        handler.protocol.get_state_transport_state.return_value = "PAUSED_PLAYBACK"
        url = "https://example.test/video.mp4?first=a%2Bb&second=two"
        handler.protocol.get_state_url.return_value = url

        self.assertEqual(CommandHandler._get_cast_url(handler, {})["url"], url)

    def test_nva_load_publishes_new_url(self):
        session = Mock()
        url = "https://example.test/new.mp4?part=video"
        NvaSession._render(session, url, start=12)
        session.protocol.set_state_url.assert_called_once_with(url)
        session.renderer.set_media_url.assert_called_once_with(url, start=12)

    def test_outgoing_session_url_is_unchanged(self):
        handler = Mock()
        session = Mock()
        response = {"url": "https://example.test/outgoing.mp4"}
        session.get_cast_info.return_value = response
        handler.device_sessions = {"device": session}

        self.assertEqual(CommandHandler._get_cast_url(handler, {"device_id": "device"}), response)

    def test_protocol_switch_clears_receive_url(self):
        handler = Mock()
        handler.protocol_mode = "nva"
        handler.protocol.get_state_transport_state.return_value = "PLAYING"
        handler._device_name_for.return_value = "HanCast"

        CommandHandler._switch_protocol(handler, "dlna")

        handler.renderer.set_media_stop.assert_called_once()
        handler.protocol.set_state_url.assert_called_once_with("")

import os
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from hancast_sidecar.protocol.nva import constants
from hancast_sidecar.protocol.nva.session import NvaSession
from hancast_sidecar.renderer import mpv


@unittest.skipUnless(os.name == "nt", "MPV window activation is Windows-only")
class TestPlayerActivation(unittest.TestCase):
    def setUp(self):
        self.player = mpv.MPVRenderer()
        self.player.proc = SimpleNamespace(pid=42, poll=lambda: None)
        self.player.send_command = MagicMock(return_value=True)
        self.player.set_state_play = MagicMock()

    @patch.object(mpv, "_activate_mpv_window")
    def test_activate_once_after_loaded_playback(self, activate):
        self.player.set_media_url("https://example.invalid/video", activate_window=True)
        self.player.update_state('{"event":"playback-restart"}')
        self.player.update_state('{"event":"file-loaded"}')
        activate.assert_not_called()
        self.player.update_state('{"event":"playback-restart"}')
        self.player.set_media_pause()
        self.player.set_media_position(20)
        self.player.update_state('{"event":"playback-restart"}')
        activate.assert_called_once_with(42)

    @patch.object(mpv, "_activate_mpv_window")
    def test_failed_command_and_non_cast_load_do_not_activate(self, activate):
        self.player.send_command.return_value = False
        self.player.set_media_url("https://example.invalid/video", activate_window=True)
        self.player.update_state('{"event":"file-loaded"}')
        self.player.update_state('{"event":"playback-restart"}')
        self.player.send_command.return_value = True
        self.player.set_media_url("https://example.invalid/video")
        self.player.update_state('{"event":"file-loaded"}')
        self.player.update_state('{"event":"playback-restart"}')
        activate.assert_not_called()

    def test_active_nva_session_does_not_reactivate_for_another_episode(self):
        session = SimpleNamespace(manager=SimpleNamespace(active_session=None),
                                  _last_play_state=constants.PLAY_STATE_PLAYING)
        self.assertTrue(NvaSession._is_new_cast(session))
        session.manager.active_session = session
        self.assertFalse(NvaSession._is_new_cast(session))
        session._last_play_state = constants.PLAY_STATE_STOPPED
        self.assertTrue(NvaSession._is_new_cast(session))

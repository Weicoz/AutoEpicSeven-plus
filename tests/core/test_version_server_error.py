"""Regression tests for the startup version-server retry dialog.

The dialog's retry chevron matches TOUCH_TO_CLOSE. It must be treated as a
network failure with bounded retries, never as a generic popup.
"""

import unittest
from unittest.mock import Mock, patch

from module.config import server

server.set_lang("global_cn")

from module.config.config import TaskEnd
from module.exception import SessionInterrupted
from tasks.base.popup import PopupHandler
from tasks.base.ui import UI
from tasks.login.login import Login
from tests.support.interaction import scene
from tests.support.login_update import LoginUpdateReplay
from tests.support.offline import ControlledClock

VERSION_ERROR_TEXT = "无法连接至版本服务器。"


class VersionServerErrorTests(unittest.TestCase):
    def setUp(self):
        server.set_lang("global_cn")
        self.clock = ControlledClock()
        self.clock.__enter__()
        self.addCleanup(self.clock.__exit__, None, None, None)
        reward = patch("tasks.activity.entry.SpecialActivityEntry")
        self.reward_type = reward.start()
        self.addCleanup(reward.stop)
        self.reward_type.return_value.run_login_daily_reward.return_value = True

    @staticmethod
    def version_ocr():
        ocr = patch("tasks.base.popup.OcrWhiteLetterOnComplexBackground")
        return ocr

    def login(self, frames):
        replay = LoginUpdateReplay(Login, [scene(), *frames], self.clock)
        replay.task.is_in_main = lambda **kwargs: replay.frame["page"] == "main"
        return replay

    def test_touch_to_close_guard_skips_version_server_dialog(self):
        r = LoginUpdateReplay(PopupHandler, [scene("TOUCH_TO_CLOSE")], self.clock)
        with self.version_ocr() as ocr:
            ocr.return_value.ocr_single_line.return_value = VERSION_ERROR_TEXT
            self.assertTrue(r.task.is_version_server_error())
            self.assertFalse(r.task.handle_touch_to_close())
        self.assertEqual(r.actions, [])

    def test_version_server_dialog_is_not_a_generic_popup(self):
        r = LoginUpdateReplay(UI, [scene("TOUCH_TO_CLOSE")], self.clock)
        with self.version_ocr() as ocr, \
                patch.object(r.task, "handle_network_error", return_value=False):
            ocr.return_value.ocr_single_line.return_value = VERSION_ERROR_TEXT
            self.assertTrue(r.task._is_login_startup_state())

    def test_non_login_recovery_hands_version_server_error_to_login(self):
        r = LoginUpdateReplay(UI, [scene("TOUCH_TO_CLOSE")], self.clock)
        with self.version_ocr() as ocr:
            ocr.return_value.ocr_single_line.return_value = VERSION_ERROR_TEXT
            with self.assertRaisesRegex(SessionInterrupted, "version server unreachable"):
                r.task.handle_ui_recovery()
        self.assertEqual(r.clicks("TOUCH_TO_CLOSE"), [0])

    def test_non_login_network_handler_clicks_retry_then_unwinds(self):
        r = LoginUpdateReplay(PopupHandler, [scene("TOUCH_TO_CLOSE")], self.clock)
        with self.version_ocr() as ocr:
            ocr.return_value.ocr_single_line.return_value = VERSION_ERROR_TEXT
            self.assertFalse(r.task._owns_login_flow)
            with self.assertRaisesRegex(SessionInterrupted, "version server unreachable"):
                r.task.handle_network_error()
        self.assertEqual(r.clicks("TOUCH_TO_CLOSE"), [0])

    def test_login_throttles_version_retries_then_defers_thirty_minutes(self):
        # One-second frames expose the 5s retry cadence; 73 observations cover
        # three retries, one app restart, nine more retries and the deferral.
        replay = self.login([scene("TOUCH_TO_CLOSE", seconds=1)] * 73)
        replay.task._delay_tasks_during_maintenance = Mock()
        with self.version_ocr() as ocr:
            ocr.return_value.ocr_single_line.return_value = VERSION_ERROR_TEXT
            with self.assertRaisesRegex(TaskEnd, "Version server unreachable, waiting 30 minutes"):
                replay.task._handle_app_login()
        self.assertEqual(len(replay.clicks("TOUCH_TO_CLOSE")), 12)
        replay.assert_retried(self, "TOUCH_TO_CLOSE", 5)
        self.assertEqual(
            replay.lifecycle,
            [(19, "app_stop"), (19, "app_start"), (73, "app_stop")],
        )
        replay.task._delay_tasks_during_maintenance.assert_called_once_with(30)
        self.reward_type.return_value.run_login_daily_reward.assert_not_called()

    def test_version_server_retry_stops_once_title_clears(self):
        replay = self.login([
            scene("TOUCH_TO_CLOSE", seconds=1),
            scene("TOUCH_TO_CLOSE", seconds=1),
            *[scene(page="main", seconds=1)] * 8,
        ])
        with self.version_ocr() as ocr:
            ocr.return_value.ocr_single_line.return_value = VERSION_ERROR_TEXT
            self.assertTrue(replay.task._handle_app_login())
        self.assertEqual(replay.clicks("TOUCH_TO_CLOSE"), [1])
        self.assertEqual(replay.lifecycle, [])
        self.assertEqual(replay.frame["page"], "main")


if __name__ == "__main__":
    unittest.main()

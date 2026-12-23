"""Regression tests for the startup version-server retry dialog.

The dialog's retry chevron matches TOUCH_TO_CLOSE. It must be treated as a
network failure with bounded retries, never as a generic popup.
"""

import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

from module.config import server

server.set_lang("global_cn")

from module.alas import AzurLaneAutoScript
from module.config.config import TaskDeferred, TaskEnd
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
            with self.assertRaisesRegex(
                TaskEnd, "Version server unreachable, waiting 30 minutes"
            ) as caught:
                replay.task._handle_app_login()
        self.assertEqual(len(replay.clicks("TOUCH_TO_CLOSE")), 12)
        replay.assert_retried(self, "TOUCH_TO_CLOSE", 5)
        self.assertEqual(
            replay.lifecycle,
            [(19, "app_stop"), (19, "app_start"), (73, "app_stop")],
        )
        replay.task._delay_tasks_during_maintenance.assert_called_once_with(30)
        self.assertEqual(caught.exception.max_consecutive, 3)
        self.assertTrue(caught.exception.app_stopped)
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

    def test_version_retry_survives_single_frame_flicker_and_restarts_once_then_defers(self):
        version = scene("TOUCH_TO_CLOSE", seconds=1)
        flicker = scene(seconds=1)
        frames = []
        for index in range(90):
            # A one-frame gap while the client reconnects must not reset the
            # retry streak or lose the single restart allowance.
            frames.append(flicker if index in (4, 25, 44, 66) else version)
        replay = self.login(frames)
        replay.task._delay_tasks_during_maintenance = Mock()
        with self.version_ocr() as ocr:
            ocr.return_value.ocr_single_line.return_value = VERSION_ERROR_TEXT
            with self.assertRaisesRegex(
                TaskEnd, "Version server unreachable, waiting 30 minutes"
            ):
                replay.task._handle_app_login()
        self.assertEqual(len(replay.lifecycle), 3)
        self.assertEqual(replay.lifecycle[0][1], "app_stop")
        self.assertEqual(replay.lifecycle[1][1], "app_start")
        self.assertEqual(replay.lifecycle[0][0], replay.lifecycle[1][0])
        self.assertEqual(replay.lifecycle[-1][1], "app_stop")
        replay.task._delay_tasks_during_maintenance.assert_called_once_with(30)

    def test_version_retry_defers_before_click_guard_after_restart_budget_consumed(self):
        error = scene("LOGIN_ERROR", seconds=0.5)
        version = scene("TOUCH_TO_CLOSE", seconds=1)
        replay = self.login([error, *[version] * 80])
        replay.task._delay_tasks_during_maintenance = Mock()
        with self.version_ocr() as ocr:
            ocr.return_value.ocr_single_line.return_value = VERSION_ERROR_TEXT
            with self.assertRaisesRegex(
                TaskEnd, "Version server unreachable, waiting 30 minutes"
            ):
                replay.task._handle_app_login()
        self.assertEqual(len(replay.clicks("TOUCH_TO_CLOSE")), 11)
        self.assertEqual(
            replay.lifecycle[:2],
            [(1, "app_stop"), (1, "app_start")],
        )
        self.assertEqual(replay.lifecycle[-1][1], "app_stop")
        replay.task._delay_tasks_during_maintenance.assert_called_once_with(30)

    def test_version_retry_window_rollover_cannot_hit_click_guard(self):
        error = scene("LOGIN_ERROR", seconds=0.5)
        slow_version = scene("TOUCH_TO_CLOSE", seconds=61)
        replay = self.login([error, *[slow_version] * 12])
        replay.task._delay_tasks_during_maintenance = Mock()
        with self.version_ocr() as ocr:
            ocr.return_value.ocr_single_line.return_value = VERSION_ERROR_TEXT
            with self.assertRaisesRegex(
                TaskEnd, "Version server unreachable, waiting 30 minutes"
            ):
                replay.task._handle_app_login()
        self.assertEqual(len(replay.clicks("TOUCH_TO_CLOSE")), 11)
        replay.task._delay_tasks_during_maintenance.assert_called_once_with(30)

    def test_announcement_popup_flow_yields_version_server_error(self):
        frame = scene("ANNOUNCEMENT_CLOSE", "TOUCH_TO_CLOSE", seconds=1)
        replay = LoginUpdateReplay(Login, [frame, frame], self.clock)
        with self.version_ocr() as ocr:
            ocr.return_value.ocr_single_line.return_value = VERSION_ERROR_TEXT
            result = replay.task._handle_login_domain_popup_flow(skip_first_screenshot=True)
        self.assertEqual(result, "network_error")
        self.assertEqual(replay.actions, [])

    def test_deferred_app_stop_skips_goto_main_during_wait(self):
        runner = object.__new__(AzurLaneAutoScript)
        future = datetime.now() + timedelta(minutes=30)
        task = SimpleNamespace(command="Mail", next_run=future, helper=None)
        runner.config = SimpleNamespace(
            Optimization_WhenTaskQueueEmpty="goto_main",
            bind=Mock(),
            get_next=Mock(return_value=task),
            pending_task=[],
            task_call=Mock(),
            task_delay=Mock(),
            is_task_enabled=Mock(return_value=False),
        )
        runner.execution_progress = SimpleNamespace(
            idle_tasks={}, update_pending=Mock(), waiting=Mock()
        )
        runner.device = SimpleNamespace(release_during_wait=Mock())
        runner.is_first_task = True
        runner._deferred_app_stopped = True
        runner.run = Mock()
        runner._wait_for_task = Mock(return_value=True)
        with patch("module.base.resource.release_resources"), patch(
            "tasks.dungeon.runtime.background_repeat_combat_requires_game_client",
            return_value=False,
        ):
            result = runner.get_next_task()
        self.assertEqual(result, "Mail")
        runner.run.assert_not_called()
        runner._wait_for_task.assert_called_once_with(task)
        self.assertFalse(runner._deferred_app_stopped)

    def test_run_records_deferred_app_stopped_flag(self):
        runner = object.__new__(AzurLaneAutoScript)
        runner.config_name = "offline-test"
        runner.config = SimpleNamespace(
            Error_OnePushConfig=None,
            Error_SystemNotification=False,
            task_call=Mock(),
            task_delay=Mock(),
            cross_get=Mock(return_value=None),
        )
        runner.device = SimpleNamespace(
            screenshot=Mock(),
            screenshot_tracking=[],
            sleep=Mock(),
            stuck_record_clear=Mock(),
            click_record_clear=Mock(),
        )
        runner.checker = SimpleNamespace(
            check_now=Mock(), is_available=Mock(return_value=True), wait_until_available=Mock()
        )
        runner.execution_progress = None
        runner._scheduler_active = False
        runner.idle_window = None
        runner.save_error_log = Mock()
        runner.error_postprocess = Mock()

        def deferred():
            error = TaskDeferred("Version server unreachable, waiting 30 minutes")
            error.app_stopped = True
            raise error

        runner.sample_defer = deferred
        with patch("module.alas.logger"), patch(
            "module.alas.record_alas_task_run"
        ), patch("module.alas.record_fault"):
            self.assertIsNone(runner.run("sample_defer"))
        self.assertTrue(runner._deferred_app_stopped)


class AuditR1LoginClickGuardRegressionTests(unittest.TestCase):
    def test_double_key_budget_and_interval_gating_prediction(self) -> None:
        from collections import deque

        from tasks.base.assets.assets_base_popup import TOUCH_TO_CLOSE

        login = object.__new__(Login)
        login.device = SimpleNamespace(
            click_record=deque(
                ("LOGIN_CONFIRM",) * 6 + ("TOUCH_TO_CLOSE",) * 5, maxlen=30
            )
        )
        self.assertTrue(Login._login_click_would_trip_guard(login, TOUCH_TO_CLOSE))

        login.device = SimpleNamespace(
            click_record=deque(("TOUCH_TO_CLOSE",) * 11, maxlen=30)
        )
        calls: list[tuple[object, object]] = []
        login.interval_is_reached = lambda button, interval=5: (
            calls.append((button, interval)) or False
        )
        self.assertFalse(Login._should_defer_login_retry(login, TOUCH_TO_CLOSE))
        self.assertEqual(calls[-1][1], 5)
        login.interval_is_reached = lambda button, interval=5: True
        self.assertTrue(Login._should_defer_login_retry(login, TOUCH_TO_CLOSE))


class AuditR2LoginRetryButtonTests(unittest.TestCase):
    def setUp(self):
        server.set_lang("global_cn")
        self.clock = ControlledClock()
        self.clock.__enter__()
        self.addCleanup(self.clock.__exit__, None, None, None)
        reward = patch("tasks.activity.entry.SpecialActivityEntry")
        self.reward_type = reward.start()
        self.addCleanup(reward.stop)
        self.reward_type.return_value.run_login_daily_reward.return_value = True

    def test_p2_abnormal_only_selects_network_error_abnormal(self):
        from tasks.base.assets.assets_base_popup import (
            NETWORK_ERROR_ABNORMAL,
            NETWORK_ERROR_DISCONNECT,
            TOUCH_TO_CLOSE,
        )

        self.assertIs(
            Login._select_login_retry_button(True, False), NETWORK_ERROR_DISCONNECT
        )
        self.assertIs(
            Login._select_login_retry_button(True, True), NETWORK_ERROR_DISCONNECT
        )
        self.assertIs(Login._select_login_retry_button(False, True), TOUCH_TO_CLOSE)
        self.assertIs(
            Login._select_login_retry_button(False, False), NETWORK_ERROR_ABNORMAL
        )

        replay = LoginUpdateReplay(
            Login,
            [scene(), *[scene("NETWORK_ERROR_ABNORMAL", seconds=1)] * 30],
            self.clock,
        )
        replay.task.is_in_main = lambda **kwargs: replay.frame["page"] == "main"
        replay.task._delay_tasks_during_maintenance = Mock()
        replay.click_record.extend(["TOUCH_TO_CLOSE"] * 11)
        replay.task.interval_reset(TOUCH_TO_CLOSE, interval=5)
        with (
            patch("tasks.login.login.OcrWhiteLetterOnComplexBackground") as ocr,
            patch("tasks.login.login.Duration") as duration,
        ):
            ocr.return_value.ocr_single_line.return_value = ""
            duration.return_value.format_result.return_value = timedelta(0)
            with self.assertRaisesRegex(
                TaskDeferred, "Too many network popups, waiting 60 minutes"
            ):
                replay.task._handle_app_login()
        self.assertEqual(replay.actions, [])
        self.assertEqual(replay.lifecycle[-1][1], "app_stop")
        replay.task._delay_tasks_during_maintenance.assert_called_once_with(60)


if __name__ == "__main__":
    unittest.main()

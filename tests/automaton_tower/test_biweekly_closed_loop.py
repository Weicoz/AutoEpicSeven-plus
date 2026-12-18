"""Offline positive & adversarial tests for Automaton Tower global_cn new-season
entry, Lv.1-5 selection, stage confirm modal, countdown scheduling, and 0-spend red lines.
"""

from __future__ import annotations

import json
import unittest
from datetime import datetime
from unittest.mock import patch

import numpy as np
from PIL import Image

from module.config import server

server.set_lang("global_cn")

from tasks.automaton_tower.assets.assets_automaton_tower import (
    AUTOMATON_TOWER_CHECK,
    AUTOMATON_TOWER_CLEAR,
    AUTOMATON_TOWER_CLEAR_RETURN,
    AUTOMATON_TOWER_DEVICE_CONFIRM,
    AUTOMATON_TOWER_DEVICE_DIALOG,
    AUTOMATON_TOWER_ENTER,
    AUTOMATON_TOWER_LANDING_CHECK,
    AUTOMATON_TOWER_NEXT_FLOOR,
)
from tasks.automaton_tower.assets.assets_automaton_tower_entry import (
    TOWER_SEASON_INFO,
    TOWER_STAGE_CONFIRM,
)
from tasks.automaton_tower.assets.assets_automaton_tower_stage import (
    OCR_TOWER_SEASON_REMAINING,
    OCR_TOWER_SELECTED_STAGE,
    TOWER_STAGE_1,
    TOWER_STAGE_2,
    TOWER_STAGE_3,
    TOWER_STAGE_4,
    TOWER_STAGE_5_SELECTED,
    TOWER_STAGE_5_UNSELECTED,
    TOWER_STAGE_SELECT_CHECK,
)
from tasks.base.season_countdown import (
    SeasonRemaining,
    compute_next_season_reset,
    compute_stamina_recovery_delay_minutes,
    parse_season_remaining,
)
from tests.support.automaton_tower import FLOOR, PREPARE, TowerReplay, capture
from tests.support.offline import ROOT, ControlledClock


def _compose_canvas(*asset_paths: str) -> np.ndarray:
    """Overlay desensitized 1280x720 cropped assets onto a clean RGB canvas."""
    canvas = np.zeros((720, 1280, 3), dtype=np.uint8)
    for rel in asset_paths:
        arr = np.array(Image.open(ROOT / rel).convert("RGB"))
        mask = np.any(arr > 0, axis=2)
        canvas[mask] = arr[mask]
    return canvas


class _CustomTowerReplay(TowerReplay):
    def __init__(self, frames, clock, custom_images: dict[str, np.ndarray]):
        self._preset_images = {k: v.copy() for k, v in custom_images.items()}
        super().__init__(frames, clock)

    def screenshot(self):
        if not self.images and self._preset_images:
            self.images.update(self._preset_images)
        super().screenshot()


class SeasonCountdownTests(unittest.TestCase):
    def test_parse_season_remaining_valid_and_invalid_inputs(self) -> None:
        self.assertEqual(parse_season_remaining("剩余16天"), SeasonRemaining(days=16))
        self.assertEqual(parse_season_remaining("剩餘4天"), SeasonRemaining(days=4))
        self.assertEqual(parse_season_remaining("剩余10小时"), SeasonRemaining(hours=10))
        self.assertEqual(parse_season_remaining("剩余 1 天 12 小时"), SeasonRemaining(days=1, hours=12))
        self.assertEqual(parse_season_remaining("剩余45分钟"), SeasonRemaining(minutes=45))
        self.assertEqual(parse_season_remaining("16d 5h"), SeasonRemaining(days=16, hours=5))

        for bad in ("", None, "没有排名", "剩余0天", "剩余0小时", "剩余999天", "abc"):
            with self.subTest(bad=bad):
                self.assertIsNone(parse_season_remaining(bad))

    def test_compute_next_season_reset_aligns_whole_days_to_server_update(self) -> None:
        # Before daily reset (18:00 Global): 16d remaining -> +16d at 10:00 -> same-day 18:10
        now_before = datetime(2026, 12, 14, 10, 0, 0)
        target_before = compute_next_season_reset(
            SeasonRemaining(days=16), "18:00", now=now_before, buffer_minutes=10
        )
        self.assertEqual(target_before, datetime(2026, 12, 30, 18, 10, 0))

        # After daily reset (18:00 Global): 16d remaining -> +16d at 20:00 -> next-day 18:10
        now_after = datetime(2026, 12, 14, 20, 0, 0)
        target_after = compute_next_season_reset(
            SeasonRemaining(days=16), "18:00", now=now_after, buffer_minutes=10
        )
        self.assertEqual(target_after, datetime(2026, 12, 31, 18, 10, 0))

        # Pure-hour countdown ("剩余10小时"):
        # Case 1: server_update ("18:00") falls inside [now+10h (17:20), now+11h (18:20)] -> align to 18:10!
        now_near_boundary = datetime(2026, 12, 14, 7, 20, 0)
        target_hour_aligned = compute_next_season_reset(
            SeasonRemaining(hours=10), "18:00", now=now_near_boundary, buffer_minutes=10
        )
        self.assertEqual(target_hour_aligned, datetime(2026, 12, 14, 18, 10, 0))

        # Case 2: server_update ("02:00") outside [now+10h (20:00), now+11h (21:00)] -> +1h ceiling + buffer (21:10),
        # never waking up 49 minutes early if real remaining is 10h59m!
        target_hours_ceiling = compute_next_season_reset(
            SeasonRemaining(hours=10), "02:00", now=now_before, buffer_minutes=10
        )
        self.assertEqual(target_hours_ceiling, datetime(2026, 12, 14, 21, 10, 0))

        # Case 3: explicit minutes ("剩余10小时30分钟") -> exact delta + buffer
        target_hours_mins = compute_next_season_reset(
            SeasonRemaining(hours=10, minutes=30), "02:00", now=now_before, buffer_minutes=10
        )
        self.assertEqual(target_hours_mins, datetime(2026, 12, 14, 20, 40, 0))

        # Fallback when OCR fails
        target_fallback = compute_next_season_reset(None, "02:00", now=now_before, fallback_hours=12)
        self.assertEqual(target_fallback, datetime(2026, 12, 14, 22, 0, 0))

    def test_stamina_recovery_delay_bounds(self) -> None:
        self.assertEqual(compute_stamina_recovery_delay_minutes(None), 60)
        self.assertEqual(compute_stamina_recovery_delay_minutes(0), 60)
        self.assertEqual(compute_stamina_recovery_delay_minutes(3), 30)
        self.assertEqual(compute_stamina_recovery_delay_minutes(19), 76)
        self.assertEqual(compute_stamina_recovery_delay_minutes(100), 240)


class AutomatonTowerBiweeklyClosedLoopTests(unittest.TestCase):
    def setUp(self) -> None:
        server.set_lang("global_cn")

    def test_template_defaults_keep_automaton_tower_disabled_and_stage5(self) -> None:
        tpl = json.loads((ROOT / "config" / "template.json").read_text(encoding="utf-8"))
        self.assertIs(tpl["AutomatonTower"]["Scheduler"]["Enable"], False)
        self.assertEqual(tpl["AutomatonTower"]["AutomatonTower"]["TargetStage"], 5)

    def test_global_cn_cropped_assets_match_cleanly_and_separate_lv5_states(self) -> None:
        lv5_unselected = _compose_canvas(
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_CHECK.png",
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_LANDING_CHECK.2.png",
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_ENTER.2.png",
            "assets/global_cn/automaton_tower/stage/TOWER_STAGE_SELECT_CHECK.png",
            "assets/global_cn/automaton_tower/stage/TOWER_STAGE_1.png",
            "assets/global_cn/automaton_tower/stage/TOWER_STAGE_2.png",
            "assets/global_cn/automaton_tower/stage/TOWER_STAGE_3.png",
            "assets/global_cn/automaton_tower/stage/TOWER_STAGE_4.png",
            "assets/global_cn/automaton_tower/stage/TOWER_STAGE_5_UNSELECTED.png",
            "assets/global_cn/automaton_tower/stage/OCR_TOWER_SEASON_REMAINING.png",
        )
        lv5_selected = _compose_canvas(
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_CHECK.png",
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_LANDING_CHECK.2.png",
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_ENTER.2.png",
            "assets/global_cn/automaton_tower/stage/TOWER_STAGE_SELECT_CHECK.png",
            "assets/global_cn/automaton_tower/stage/TOWER_STAGE_5_SELECTED.png",
            "assets/global_cn/automaton_tower/stage/OCR_TOWER_SELECTED_STAGE.png",
            "assets/global_cn/automaton_tower/stage/OCR_TOWER_SEASON_REMAINING.png",
        )
        stage_confirm = _compose_canvas(
            "assets/global_cn/automaton_tower/entry/TOWER_STAGE_CONFIRM.png",
        )

        for btn in (
            AUTOMATON_TOWER_CHECK,
            AUTOMATON_TOWER_LANDING_CHECK,
            AUTOMATON_TOWER_ENTER,
            TOWER_STAGE_SELECT_CHECK,
            TOWER_STAGE_1,
            TOWER_STAGE_2,
            TOWER_STAGE_3,
            TOWER_STAGE_4,
        ):
            self.assertTrue(btn.match_template_color(lv5_unselected, threshold=30), btn.name)

        self.assertTrue(TOWER_STAGE_5_UNSELECTED.match_template_color(lv5_unselected, threshold=20))
        self.assertFalse(TOWER_STAGE_5_SELECTED.match_template_color(lv5_unselected, threshold=20))

        self.assertTrue(TOWER_STAGE_5_SELECTED.match_template_color(lv5_selected, threshold=20))
        self.assertFalse(TOWER_STAGE_5_UNSELECTED.match_template_color(lv5_selected, threshold=20))

        self.assertTrue(TOWER_STAGE_CONFIRM.match_template_color(stage_confirm, threshold=30))
        self.assertFalse(TOWER_STAGE_CONFIRM.match_template(lv5_selected))
        self.assertFalse(TOWER_SEASON_INFO.match_template(lv5_selected))

        # Verify OCR crops for selected stage & remaining days
        from module.ocr.ocr import Ocr

        self.assertIn("第5阶段", Ocr(OCR_TOWER_SELECTED_STAGE, lang="cn").ocr_single_line(lv5_selected))
        self.assertEqual(
            parse_season_remaining(Ocr(OCR_TOWER_SEASON_REMAINING, lang="cn").ocr_single_line(lv5_selected)),
            SeasonRemaining(days=16),
        )

    def test_new_season_selects_lv5_confirms_modal_and_reads_countdown(self) -> None:
        lv5_unselected = _compose_canvas(
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_CHECK.png",
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_LANDING_CHECK.2.png",
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_ENTER.2.png",
            "assets/global_cn/automaton_tower/stage/TOWER_STAGE_SELECT_CHECK.png",
            "assets/global_cn/automaton_tower/stage/TOWER_STAGE_5_UNSELECTED.png",
            "assets/global_cn/automaton_tower/stage/OCR_TOWER_SEASON_REMAINING.png",
        )
        lv5_selected = _compose_canvas(
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_CHECK.png",
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_LANDING_CHECK.2.png",
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_ENTER.2.png",
            "assets/global_cn/automaton_tower/stage/TOWER_STAGE_SELECT_CHECK.png",
            "assets/global_cn/automaton_tower/stage/TOWER_STAGE_5_SELECTED.png",
            "assets/global_cn/automaton_tower/stage/OCR_TOWER_SELECTED_STAGE.png",
            "assets/global_cn/automaton_tower/stage/OCR_TOWER_SEASON_REMAINING.png",
        )
        stage_confirm = _compose_canvas(
            "assets/global_cn/automaton_tower/entry/TOWER_STAGE_CONFIRM.png",
        )
        season_popup = _compose_canvas(
            "assets/global_cn/automaton_tower/entry/TOWER_SEASON_INFO.png",
        )

        frames = [
            capture("custom:popup", 0.5),
            capture("custom:lv5_unselected", 0.5),
            capture("custom:lv5_selected", 0.5),
            capture("custom:confirm", 0.5),
            capture(FLOOR, 0.5),
            capture(PREPARE, 0.5),
        ]
        custom = {
            "custom:popup": season_popup,
            "custom:lv5_unselected": lv5_unselected,
            "custom:lv5_selected": lv5_selected,
            "custom:confirm": stage_confirm,
        }

        with ControlledClock() as clock:
            replay = _CustomTowerReplay(frames, clock, custom)
            replay.task.config.AutomatonTower_TargetStage = 5
            self.assertTrue(replay.task._enter_floor(skip_first_screenshot=True))
            self.assertEqual(replay.task.season_remaining, SeasonRemaining(days=16))
            self.assertEqual(
                replay.actions,
                [
                    (0, "TOWER_SEASON_INFO"),
                    (1, "TOWER_STAGE_5_UNSELECTED"),
                    (2, "TOWER_DIFFICULTY_ENTER"),
                    (3, "TOWER_STAGE_CONFIRM"),
                    (4, "AUTOMATON_TOWER_CHOOSE_TEAM"),
                ],
            )

    def test_adversarial_conflicting_lv5_unselected_never_clicks_enter(self) -> None:
        # Even if OCR falsely returns "第5阶段", an unselected Stage 5 template blocks Enter!
        lv5_unselected = _compose_canvas(
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_CHECK.png",
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_LANDING_CHECK.2.png",
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_ENTER.2.png",
            "assets/global_cn/automaton_tower/stage/TOWER_STAGE_SELECT_CHECK.png",
            "assets/global_cn/automaton_tower/stage/TOWER_STAGE_5_UNSELECTED.png",
            "assets/global_cn/automaton_tower/stage/OCR_TOWER_SELECTED_STAGE.png",
        )
        with ControlledClock() as clock:
            replay = _CustomTowerReplay(
                [capture("custom:bad", 1.1) for _ in range(12)],
                clock,
                {"custom:bad": lv5_unselected},
            )
            replay.task.config.AutomatonTower_TargetStage = 5
            self.assertIsNone(replay.task._detect_selected_stage())
            self.assertFalse(replay.task._enter_floor(skip_first_screenshot=True))
            self.assertEqual(replay.task.exit_reason, "stage_select_failed")
            self.assertEqual(
                [name for _, name in replay.actions].count("TOWER_STAGE_5_UNSELECTED"),
                replay.task.STAGE_SELECT_MAX_ATTEMPTS,
            )
            self.assertNotIn("AUTOMATON_TOWER_ENTER", [name for _, name in replay.actions])

    def test_schedule_next_run_delays_conquered_to_next_season_and_stamina_to_recovery(self) -> None:
        with ControlledClock() as clock:
            replay = TowerReplay([capture(None)], clock)
            task = replay.task
            task.config.Scheduler_ServerUpdate = "18:00"
            task.season_remaining = SeasonRemaining(days=16)

            fixed_now = datetime(2026, 12, 14, 20, 0, 0)
            with patch("tasks.base.season_countdown.datetime") as dt_mod:
                dt_mod.now.return_value = fixed_now
                task._schedule_next_run(success=True, stamina_stop=False)
            task.config.task_delay.assert_called_once_with(target=datetime(2026, 12, 31, 18, 10, 0))

            task.config.task_delay.reset_mock()
            task.stamina_missing = 25
            task._schedule_next_run(success=False, stamina_stop=True)
            task.config.task_delay.assert_called_once_with(minute=100)

            task.config.task_delay.reset_mock()
            task.exit_reason = "not_in_rotation"
            task._schedule_next_run(success=False, stamina_stop=False)
            task.config.task_delay.assert_called_once_with(server_update=True)

    def test_unsupported_language_delays_to_server_update(self) -> None:
        with ControlledClock() as clock:
            replay = TowerReplay([capture(None)], clock)
            task = replay.task
            server.set_lang("global_en")
            try:
                self.assertFalse(task.run())
            finally:
                server.set_lang("global_cn")
            task.config.task_delay.assert_called_once_with(server_update=True)

    def test_origin_88_device_dialog_static_prompt_matches_without_right_level_label(self) -> None:
        # Compose ONLY the static bottom prompt (.2.png) + confirm template (NO top Lv.1/3!).
        prompt_only = _compose_canvas(
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_DEVICE_DIALOG.2.png",
        )
        confirm_ready = _compose_canvas(
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_DEVICE_DIALOG.2.png",
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_DEVICE_CONFIRM.png",
        )
        # Dimmed confirm simulates unselected state (template matches, green color False)
        pending_dialog = prompt_only.copy()
        confirm_arr = np.array(
            Image.open(ROOT / "assets/global_cn/automaton_tower/AUTOMATON_TOWER_DEVICE_CONFIRM.png").convert("RGB")
        )
        mask = np.any(confirm_arr > 0, axis=2)
        pending_dialog[mask] = (confirm_arr[mask].astype(np.float32) * 0.45).astype(np.uint8)

        self.assertTrue(AUTOMATON_TOWER_DEVICE_DIALOG.match_template_color(pending_dialog, threshold=30))
        self.assertTrue(AUTOMATON_TOWER_DEVICE_CONFIRM.match_template(pending_dialog))
        self.assertFalse(AUTOMATON_TOWER_DEVICE_CONFIRM.match_color(pending_dialog, threshold=30))

        frames = [
            capture("custom:pending", 0.5),
            capture("custom:ready", 0.5),
            capture(FLOOR, 0.5),
        ]
        custom = {"custom:pending": pending_dialog, "custom:ready": confirm_ready}
        with ControlledClock() as clock:
            replay = _CustomTowerReplay(frames, clock, custom)
            self.assertTrue(replay.task._is_device_dialog())
            self.assertTrue(replay.task._enter_tower())
            self.assertTrue(replay.task._select_first_device(skip_first_screenshot=True))
            self.assertEqual(
                replay.actions,
                [(0, "AUTOMATON_TOWER_FIRST_DEVICE"), (1, "AUTOMATON_TOWER_DEVICE_CONFIRM")],
            )

    def test_mid_battle_resume_bypasses_ui_goto_and_handles_device_overlay_in_ui_additional(self) -> None:
        battle_hud = _compose_canvas(
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_SPEED_2X.png",
        )
        with ControlledClock() as clock:
            replay = _CustomTowerReplay(
                [capture("custom:battle", 0.5)],
                clock,
                {"custom:battle": battle_hud},
            )
            task = replay.task
            with patch.object(task, "ui_goto", side_effect=AssertionError("must not leave live battle")):
                self.assertTrue(task._is_battle_or_clear_state())
                self.assertTrue(task._enter_tower())

        # P0-1: AutomatonTower.ui_additional MUST NOT recursively re-enter
        # _select_first_device when DEVICE_DIALOG.2 matches without DEVICE_CONFIRM.
        prompt_only = _compose_canvas(
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_DEVICE_DIALOG.2.png",
        )
        with ControlledClock() as clock:
            frames = [capture("custom:dlg", 6.0) for _ in range(10)]
            replay2 = _CustomTowerReplay(frames, clock, {"custom:dlg": prompt_only})
            task2 = replay2.task
            from tasks.automaton_tower.automaton_tower import AutomatonTower

            # Bind real AutomatonTower.ui_additional (NO mock of _select_first_device!)
            del task2.__dict__["ui_additional"]
            self.assertFalse(task2._selecting_device)
            # Runs real _select_first_device -> _ui_additional_without_device -> clean timeout (False), 0 RecursionError.
            self.assertFalse(AutomatonTower.ui_additional(task2))
            self.assertGreaterEqual(replay2.index, 3)
            self.assertFalse(task2._selecting_device)

        # P0-1 (DeviceSelector path): DeviceSelector.run() with prompt_only never recurses into ui_additional.
        with ControlledClock() as clock:
            from module.exception import RequestHumanTakeover
            from tasks.automaton_tower.device_record import DeviceRecord
            from tasks.automaton_tower.device_selection import DeviceSelector
            from tasks.automaton_tower.policy import parse_profile
            from tests.automaton_tower.test_device_profiles import (
                profile_text,
                workspace,
            )

            frames = [capture("custom:dlg", 6.0) for _ in range(10)]
            replay3 = _CustomTowerReplay(frames, clock, {"custom:dlg": prompt_only})
            task3 = replay3.task
            del task3.__dict__["ui_additional"]
            task3.device.save_screenshot = lambda *args, **kwargs: None
            profile = parse_profile(profile_text())
            selector = DeviceSelector(
                task3,
                profile,
                DeviceRecord("test", "global_cn", profile.name, root=workspace()),
            )
            with self.assertRaises(RequestHumanTakeover):
                selector.run(skip_first_screenshot=True)
            self.assertGreaterEqual(replay3.index, 4)
            self.assertFalse(task3._selecting_device)

        # P2-1: _return_to_main() never invokes _select_first_device even when DEVICE_DIALOG is visible.
        with ControlledClock() as clock:
            replay4 = _CustomTowerReplay(
                [capture("custom:dlg", 1.0), capture("custom:dlg", 1.0)],
                clock,
                {"custom:dlg": prompt_only},
            )
            task4 = replay4.task
            del task4.__dict__["ui_additional"]
            task4.is_in_main = lambda interval=0: replay4.index >= 1
            with patch.object(task4, "_select_first_device", side_effect=AssertionError("must not select in cleanup")):
                task4._return_to_main()

    def test_device_overlay_on_clear_screen_selects_and_advances_next_floor_without_timeout(self) -> None:
        # P1-1: Recovering from Origin 8.8 device dialog over Clear/Next-Floor background
        # selects card, confirms, exits _enter_floor immediately on Clear, and clicks NEXT_FLOOR.
        dlg_with_confirm = _compose_canvas(
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_DEVICE_DIALOG.2.png",
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_DEVICE_CONFIRM.png",
        )
        clear_with_next = _compose_canvas(
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_CLEAR.png",
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_NEXT_FLOOR.png",
        )
        prepare_frame = _compose_canvas(
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_PREPARE_CHECK.png",
        )
        with ControlledClock() as clock:
            replay = _CustomTowerReplay(
                [
                    capture("custom:dlg_confirm", 0.5),  # 0: _enter_tower -> _enter_floor -> _select_first_device (select card)
                    capture("custom:dlg_confirm", 1.5),  # 1: confirm device (green match mocked below)
                    capture("custom:clear_next", 0.5),   # 2: device closed -> lands on Clear + NEXT_FLOOR
                    capture("custom:clear_next", 0.5),   # 3: _next_floor clicks NEXT_FLOOR
                    capture("custom:prepare", 0.5),      # 4: reached PREPARE -> loop stops cleanly
                ],
                clock,
                {
                    "custom:dlg_confirm": dlg_with_confirm,
                    "custom:clear_next": clear_with_next,
                    "custom:prepare": prepare_frame,
                },
            )
            task = replay.task
            del task.__dict__["ui_additional"]
            task.config.config_name = "test_tower"
            task.config.Scheduler_ServerUpdate = "18:00"
            task._ensure_app_running = lambda: None
            battle_called_on_prepare = []

            def _record_battle():
                # Must only enter battle AFTER advancing from Clear to Prepare
                self.assertEqual(replay.index, 4)
                self.assertIn("AUTOMATON_TOWER_NEXT_FLOOR", [name for _, name in replay.actions])
                battle_called_on_prepare.append(replay.index)
                return "stamina"

            from tasks.automaton_tower.profile_store import StaminaSettings

            with (
                patch("tasks.automaton_tower.automaton_tower.ProfileStore") as store_cls,
                patch.object(
                    AUTOMATON_TOWER_DEVICE_CONFIRM,
                    "match_color",
                    side_effect=lambda image, threshold=30: replay.index >= 1,
                ),
                patch.object(task, "_run_battle", side_effect=_record_battle),
                patch.object(task, "_cancel_stamina_dialog"),
                patch.object(task, "_return_to_main", return_value=True),
            ):
                store_cls.return_value.stamina.return_value = StaminaSettings()
                store_cls.return_value.active.return_value = None
                store_cls.return_value.debug_enabled.return_value = False
                self.assertTrue(AUTOMATON_TOWER_CLEAR.match_template(clear_with_next))
                self.assertTrue(AUTOMATON_TOWER_NEXT_FLOOR.match_template(clear_with_next))
                task.run()

            self.assertEqual(battle_called_on_prepare, [4])
            action_names = [name for _, name in replay.actions]
            self.assertIn("AUTOMATON_TOWER_FIRST_DEVICE", action_names)
            self.assertIn("AUTOMATON_TOWER_DEVICE_CONFIRM", action_names)
            self.assertIn("AUTOMATON_TOWER_NEXT_FLOOR", action_names)

    def test_is_in_battle_hud_requires_color_and_rejects_dark_non_battle_result_screen(self) -> None:
        # P1-2: Dark blue non-battle screen (e.g. Hall of Trials Result) must NOT match AUTO_COMBAT_EXIST.
        dark_result = _compose_canvas(
            "assets/global_cn/hall_of_trials/HALL_OF_TRIALS_RESULT_CHECK.png",
            "assets/global_cn/hall_of_trials/HALL_OF_TRIALS_RESULT_CONFIRM.png",
        )
        # Fill background with dark navy tone similar to real Result backdrop
        bg_mask = ~np.any(dark_result > 0, axis=2)
        dark_result[bg_mask] = np.array([14, 24, 46], dtype=np.uint8)
        with ControlledClock() as clock:
            replay = _CustomTowerReplay(
                [capture("custom:dark_result", 0.5)],
                clock,
                {"custom:dark_result": dark_result},
            )
            task = replay.task
            self.assertFalse(task._is_in_battle_hud())
            self.assertFalse(task._is_battle_or_clear_state())

    def test_origin_88_live_device_cards_resolve_in_catalog(self) -> None:
        # P1-3: All 3 Origin 8.8 live device cards resolve cleanly in DeviceCatalog.
        from tasks.automaton_tower.policy import DeviceCatalog

        catalog = DeviceCatalog()
        expected = (
            ("伤害量叠加提升1级装置", "stacking_damage_1", 3),
            ("多属性强化装置", "mixed_elements_attack", None),
            ("单一攻击1级强化装置", "single_attack_lv1", 3),
        )
        for raw_name, expected_id, expected_max in expected:
            with self.subTest(raw_name=raw_name):
                device = catalog.resolve(raw_name)
                self.assertEqual(device.id, expected_id)
                self.assertEqual(device.max_level, expected_max)

    def test_scheduler_preserves_17_day_next_run_without_hot_loop(self) -> None:
        from datetime import timedelta
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from module.config.config import AzurLaneConfig, name_to_function
        from module.config.config_updater import ConfigUpdater
        from module.config.deep import deep_set

        template = json.loads((ROOT / "config/template.json").read_text(encoding="utf-8"))
        soon = (datetime.now() + timedelta(hours=1)).replace(microsecond=0)
        for name in list(template.keys()):
            if isinstance(template[name], dict) and "Scheduler" in template[name]:
                deep_set(template, f"{name}.Scheduler.Enable", name == "AutomatonTower")
                if name != "AutomatonTower":
                    deep_set(template, f"{name}.Scheduler.NextRun", str(soon))
        with TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "tower_sched.json"
            cfg_path.write_text(json.dumps(template, ensure_ascii=False, indent=2), encoding="utf-8")
            cfg = AzurLaneConfig("template-tower-sched-offline")

            def _read(*args, **kwargs):
                return ConfigUpdater().config_update(json.loads(cfg_path.read_text(encoding="utf-8")))

            def _write(name, data, **kwargs):
                cfg_path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

            with (
                patch.object(cfg, "read_file", side_effect=_read),
                patch.object(cfg, "write_file", side_effect=_write),
                patch.object(AzurLaneConfig, "is_hoarding_task", False),
            ):
                cfg.load()
                cfg.task = name_to_function("AutomatonTower")
                cfg.bind(cfg.task)
                target = (datetime.now() + timedelta(days=17)).replace(microsecond=0)
                cfg.task_delay(target=target)

                for _ in range(3):
                    cfg.update()
                    nxt = cfg.get_next()
                    self.assertNotIn("AutomatonTower", [t.command for t in cfg.pending_task])
                    self.assertIn("AutomatonTower", [t.command for t in cfg.waiting_task])
                    self.assertNotEqual(nxt.command, "AutomatonTower" if cfg.pending_task else "")
                    self.assertEqual(cfg.cross_get("AutomatonTower.Scheduler.NextRun"), target)

    def test_battle_start_unresponsive_caps_attempts_and_clear_return_exits_cleanly(self) -> None:
        # 1. Unresponsive AUTOMATON_TOWER_BATTLE_START stops at START_MAX_ATTEMPTS without GameTooManyClickError.
        prep = _compose_canvas(
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_PREPARE_CHECK.png",
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_BATTLE_START.png",
        )
        with ControlledClock() as clock:
            frames = [capture("custom:prep", 6.5) for _ in range(10)]
            replay = _CustomTowerReplay(frames, clock, {"custom:prep": prep})
            task = replay.task
            task.stamina_settings = type("S", (), {"enabled": False})()
            with patch.object(task, "_tower_stamina", return_value=100), patch.object(
                task, "_floor_stamina", return_value=None
            ):
                self.assertEqual(task._run_battle(skip_first_screenshot=True), "failed")
            self.assertEqual(task.exit_reason, "battle_start_failed")
            self.assertEqual(
                [n for _, n in replay.actions].count("AUTOMATON_TOWER_BATTLE_START"),
                task.START_MAX_ATTEMPTS,
            )

        # 2. _return_to_main exits milestone Clear screen via AUTOMATON_TOWER_CLEAR_RETURN (no top-left BACK).
        clear_screen = _compose_canvas(
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_CLEAR.png",
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_CLEAR_RETURN.png",
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_NEXT_FLOOR.png",
        )
        self.assertTrue(AUTOMATON_TOWER_CLEAR_RETURN.match_template_color(clear_screen, threshold=30))
        with ControlledClock() as clock:
            replay2 = _CustomTowerReplay(
                [
                    capture("custom:clear", 0.5),
                    capture("custom:clear", 0.5),
                    capture("custom:done", 0.5),
                ],
                clock,
                {"custom:clear": clear_screen, "custom:done": np.zeros((720, 1280, 3), dtype=np.uint8)},
            )
            task2 = replay2.task
            del task2.__dict__["ui_additional"]
            task2.is_in_main = lambda interval=0: replay2.index >= 2
            self.assertTrue(task2._return_to_main())
            self.assertEqual([n for _, n in replay2.actions], ["AUTOMATON_TOWER_CLEAR_RETURN"])

    def test_p2a_device_destinations_include_next_floor_and_settlement_and_p2b_no_dark_stuck_clear(self) -> None:
        from tasks.automaton_tower.device_record import DeviceRecord
        from tasks.automaton_tower.device_selection import DeviceSelector
        from tasks.automaton_tower.policy import parse_profile
        from tests.automaton_tower.test_device_profiles import profile_text, workspace

        # P2-A: _select_first_device & DeviceSelector._destination accept NEXT_FLOOR and settlement states.
        next_only = _compose_canvas("assets/global_cn/automaton_tower/AUTOMATON_TOWER_NEXT_FLOOR.png")
        conquer_only = _compose_canvas("assets/global_cn/automaton_tower/settlement/TOWER_CONQUER.png")
        for label, img in (("next_floor", next_only), ("settlement", conquer_only)):
            with self.subTest(dest=label), ControlledClock() as clock:
                replay = _CustomTowerReplay([capture("custom:dst", 0.5)], clock, {"custom:dst": img})
                task = replay.task
                del task.__dict__["ui_additional"]
                self.assertTrue(task._select_first_device(skip_first_screenshot=True))
                profile = parse_profile(profile_text())
                selector = DeviceSelector(
                    task,
                    profile,
                    DeviceRecord("test", "global_cn", profile.name, root=workspace()),
                )
                self.assertEqual(selector._destination(), "clear")

        # P2-B: _run_battle must NOT call stuck_record_clear on dark non-battle Result screen.
        dark_result = _compose_canvas(
            "assets/global_cn/hall_of_trials/HALL_OF_TRIALS_RESULT_CHECK.png",
            "assets/global_cn/hall_of_trials/HALL_OF_TRIALS_RESULT_CONFIRM.png",
        )
        bg_mask = ~np.any(dark_result > 0, axis=2)
        dark_result[bg_mask] = np.array([14, 24, 46], dtype=np.uint8)
        clear_exit = _compose_canvas("assets/global_cn/automaton_tower/AUTOMATON_TOWER_CLEAR.png")
        with ControlledClock() as clock:
            replay_dark = _CustomTowerReplay(
                [capture("custom:dark", 0.5), capture("custom:clear", 0.5)],
                clock,
                {"custom:dark": dark_result, "custom:clear": clear_exit},
            )
            task_dark = replay_dark.task
            stuck_clears = []
            task_dark.device.stuck_record_clear = lambda: stuck_clears.append(1)
            self.assertEqual(task_dark._run_battle(skip_first_screenshot=True), "clear")
            self.assertEqual(stuck_clears, [])


def _paste_icon_at_slot(
    canvas: np.ndarray,
    asset_rel: str,
    src_area: tuple[int, int, int, int],
    dst_search_area: tuple[int, int, int, int],
) -> None:
    src = np.array(Image.open(ROOT / asset_rel).convert("RGB"))
    sx1, sy1, sx2, sy2 = src_area
    patch = src[sy1:sy2, sx1:sx2]
    h, w = patch.shape[:2]
    dx1, dy1, dx2, dy2 = dst_search_area
    ox = dx1 + max(0, (dx2 - dx1 - w) // 2)
    oy = dy1 + max(0, (dy2 - dy1 - h) // 2)
    canvas[oy : oy + h, ox : ox + w] = patch


def _prep_swap_canvas(
    *,
    dead_slots: tuple[int, ...] = (),
    drawer_open: bool = False,
    hero_add: bool = False,
    swap_slots: tuple[int, ...] = (),
) -> np.ndarray:
    from tasks.automaton_tower.assets.assets_automaton_tower import (
        AUTOMATON_TOWER_DEAD_HERO_ICON,
        AUTOMATON_TOWER_SWAP_TARGET,
    )
    from tasks.automaton_tower.dead_hero_swap import TEAM_SLOTS

    parts = [
        "assets/global_cn/automaton_tower/AUTOMATON_TOWER_PREPARE_CHECK.png",
        "assets/global_cn/automaton_tower/AUTOMATON_TOWER_BATTLE_START.png",
        "assets/global_cn/automaton_tower/AUTOMATON_TOWER_MANAGE_TEAM.png",
    ]
    if drawer_open:
        parts.append("assets/global_cn/automaton_tower/AUTOMATON_TOWER_MANAGE_SEARCH.png")
    if hero_add:
        parts.append("assets/global_cn/automaton_tower/AUTOMATON_TOWER_HERO_ADD.png")
    canvas = _compose_canvas(*parts)

    dead_area = AUTOMATON_TOWER_DEAD_HERO_ICON.buttons[0].area
    swap_area = AUTOMATON_TOWER_SWAP_TARGET.buttons[0].area
    for slot_idx in dead_slots:
        _paste_icon_at_slot(
            canvas,
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_DEAD_HERO_ICON.png",
            dead_area,
            TEAM_SLOTS[slot_idx].dead_search_area,
        )
    for slot_idx in swap_slots:
        _paste_icon_at_slot(
            canvas,
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_SWAP_TARGET.png",
            swap_area,
            TEAM_SLOTS[slot_idx].swap_search_area,
        )
    return canvas


def _dimmed_prepare_with_revive_modal(modal_text: str) -> np.ndarray:
    from PIL import ImageDraw, ImageFont

    bg = (_prep_swap_canvas(dead_slots=(3,), drawer_open=True, hero_add=True).astype(np.float32) * 0.45).astype(
        np.uint8
    )
    pil = Image.fromarray(bg, mode="RGB")
    draw = ImageDraw.Draw(pil)
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont = ImageFont.load_default()
    for candidate in (
        "msyh.ttc",
        "simhei.ttf",
        "simsun.ttc",
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/simhei.ttf",
    ):
        try:
            font = ImageFont.truetype(candidate, size=24)
            break
        except OSError:
            continue
    draw.rectangle((310, 170, 970, 585), fill=(36, 42, 54), outline=(150, 160, 180), width=2)
    draw.text((380, 260), modal_text, fill=(245, 245, 245), font=font)
    for box, fill, label, tx in (
        ((370, 515, 510, 565), (95, 95, 105), "取消", 415),
        ((730, 515, 870, 565), (62, 128, 72), "确认", 775),
    ):
        draw.rectangle(box, fill=fill, outline=(210, 210, 210), width=1)
        draw.text((tx, 526), label, fill=(255, 255, 255), font=font)
    return np.array(pil)


class DeadHeroSwapTests(unittest.TestCase):
    def setUp(self) -> None:
        server.set_lang("global_cn")

    def test_template_defaults_geometry_safety_and_asset_top70(self) -> None:
        from tasks.automaton_tower.dead_hero_swap import (
            SWAP_MODAL_OCR_AREA,
            SWAP_SLOT_PRIORITY,
            TEAM_SLOTS,
            detect_swap_target_areas,
            filter_swap_modal_texts,
            inspect_swap_modal_safety,
            pick_swap_modal_cancel_box,
            swap_slot_click_button,
        )

        # 1. config/template.json defaults: AutoReplaceDeadHero=false, SmartDevicePreset=none, both schedulers false.
        template = json.loads((ROOT / "config/template.json").read_text(encoding="utf-8"))
        self.assertIs(template["AutomatonTower"]["AutomatonTower"]["AutoReplaceDeadHero"], False)
        self.assertEqual(template["AutomatonTower"]["AutomatonTower"]["SmartDevicePreset"], "none")
        self.assertIs(template["AutomatonTower"]["Scheduler"]["Enable"], False)
        self.assertIs(template["HallOfTrials"]["Scheduler"]["Enable"], False)

        # 2. All 4 slot areas are mutually disjoint and swap_click sits >= 100px below dead_search.
        def _overlaps(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
            return not (a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1])

        for i in range(4):
            for j in range(i + 1, 4):
                self.assertFalse(_overlaps(TEAM_SLOTS[i].dead_search_area, TEAM_SLOTS[j].dead_search_area))
                self.assertFalse(_overlaps(TEAM_SLOTS[i].swap_search_area, TEAM_SLOTS[j].swap_search_area))
            dead_cy = (TEAM_SLOTS[i].dead_search_area[1] + TEAM_SLOTS[i].dead_search_area[3]) / 2.0
            swap_cy = (TEAM_SLOTS[i].swap_click_area[1] + TEAM_SLOTS[i].swap_click_area[3]) / 2.0
            self.assertGreaterEqual(swap_cy - dead_cy, 100.0)
        # P1-1: slot 2 (bottom) MUST clear before slot 1 (top) because slot 1's swap target
        # sits close to slot 2's overhead revive icon, and slot 2's search box has >= 11px bottom margin.
        self.assertLess(SWAP_SLOT_PRIORITY.index(2), SWAP_SLOT_PRIORITY.index(1))
        self.assertGreaterEqual(TEAM_SLOTS[2].dead_search_area[3], 295)
        # P1-1: live offset-aware swap target detection tracks shifted icon inside swap_search_area.
        from tasks.automaton_tower.assets.assets_automaton_tower import (
            AUTOMATON_TOWER_SWAP_TARGET,
        )

        shifted = _prep_swap_canvas(dead_slots=(3,), drawer_open=True, hero_add=True)
        base_slot = TEAM_SLOTS[3].swap_search_area
        _paste_icon_at_slot(
            shifted,
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_SWAP_TARGET.png",
            AUTOMATON_TOWER_SWAP_TARGET.area,
            (base_slot[0] + 16, base_slot[1] + 12, base_slot[2] + 16, base_slot[3] + 12),
        )
        detected_areas = detect_swap_target_areas(shifted)
        self.assertIn(3, detected_areas)
        base_btn = swap_slot_click_button(3)
        live_btn = swap_slot_click_button(3, matched_area=detected_areas[3])
        self.assertGreater(live_btn.button[0], base_btn.button[0])
        self.assertGreater(live_btn.button[1], base_btn.button[1])

        # 3. All 5 new cropped UI assets strictly satisfy top70 == 0.
        for fname in (
            "AUTOMATON_TOWER_DEAD_HERO_ICON.png",
            "AUTOMATON_TOWER_MANAGE_TEAM.png",
            "AUTOMATON_TOWER_MANAGE_SEARCH.png",
            "AUTOMATON_TOWER_HERO_ADD.png",
            "AUTOMATON_TOWER_SWAP_TARGET.png",
        ):
            arr = np.array(Image.open(ROOT / "assets/global_cn/automaton_tower" / fname).convert("RGB"))
            self.assertEqual(int(arr[:70].sum()), 0, fname)

        # 4. Modal safety helpers filter out y >= 630 bottom bar and catch revive/Stigma/Skystone terms.
        self.assertEqual(
            filter_swap_modal_texts([((740, 645, 840, 680), "复活"), ((400, 260, 820, 300), "消耗雌蕊圣叶复活")]),
            ["消耗雌蕊圣叶复活"],
        )
        for text in ("消耗雌蕊圣叶复活英雄", "是否花天空石治疗", "前往商店购买恢复道具", "Revive with Stigma"):
            self.assertIsNotNone(inspect_swap_modal_safety([text]), text)
        self.assertIsNone(inspect_swap_modal_safety(["普通提示信息"]))
        self.assertEqual(
            pick_swap_modal_cancel_box(
                [((380, 520, 480, 560), "取消"), ((740, 520, 840, 560), "确认")],
                SWAP_MODAL_OCR_AREA,
            ),
            (380, 520, 480, 560),
        )

    def test_disabled_auto_replace_stops_immediately_with_zero_clicks(self) -> None:
        prep_dead = _prep_swap_canvas(dead_slots=(3,))
        with ControlledClock() as clock:
            replay = _CustomTowerReplay([capture("custom:dead", 0.5)], clock, {"custom:dead": prep_dead})
            task = replay.task
            task.config.AutomatonTower_AutoReplaceDeadHero = False
            self.assertEqual(task._run_battle(skip_first_screenshot=True), "failed")
            self.assertEqual(task.exit_reason, "dead_hero_in_team")
            self.assertEqual(replay.actions, [])

    def test_single_dead_hero_swaps_and_continues_to_battle_start(self) -> None:
        imgs = {
            "c:prep_dead": _prep_swap_canvas(dead_slots=(3,)),
            "c:drawer": _prep_swap_canvas(dead_slots=(3,), drawer_open=True, hero_add=True),
            "c:targets": _prep_swap_canvas(dead_slots=(3,), drawer_open=True, hero_add=True, swap_slots=(0, 1, 2, 3)),
            "c:alive": _prep_swap_canvas(dead_slots=(), drawer_open=True, hero_add=True),
            "c:clear": _compose_canvas("assets/global_cn/automaton_tower/AUTOMATON_TOWER_CLEAR.png"),
        }
        with ControlledClock() as clock:
            replay = _CustomTowerReplay(
                [
                    capture("c:prep_dead", 0.5),
                    capture("c:drawer", 0.5),
                    capture("c:targets", 0.5),
                    capture("c:alive", 0.5),
                    capture("c:clear", 0.5),
                ],
                clock,
                imgs,
            )
            task = replay.task
            task.config.AutomatonTower_AutoReplaceDeadHero = True
            task.stamina_settings = type("S", (), {"enabled": False})()
            with patch.object(task, "_tower_stamina", return_value=100), patch.object(
                task, "_floor_stamina", return_value=None
            ):
                self.assertEqual(task._run_battle(skip_first_screenshot=True), "clear")
            self.assertEqual(
                replay.actions,
                [
                    (0, "AUTOMATON_TOWER_MANAGE_TEAM"),
                    (1, "AUTOMATON_TOWER_HERO_ADD"),
                    (2, "AUTOMATON_TOWER_SWAP_SLOT_3"),
                    (3, "AUTOMATON_TOWER_BATTLE_START"),
                ],
            )

    def test_candidate_failure_scrolls_to_next_candidate_and_succeeds(self) -> None:
        # Candidate 1 swaps in an already-in-team or still-dead hero (slot 3 stays dead),
        # forcing a roster scroll; Candidate 2 succeeds and clears slot 3.
        imgs = {
            "c:drawer": _prep_swap_canvas(dead_slots=(3,), drawer_open=True, hero_add=True),
            "c:targets": _prep_swap_canvas(dead_slots=(3,), drawer_open=True, hero_add=True, swap_slots=(0, 1, 2, 3)),
            "c:alive": _prep_swap_canvas(dead_slots=(), drawer_open=True, hero_add=True),
        }
        with ControlledClock() as clock:
            replay = _CustomTowerReplay(
                [
                    capture("c:drawer", 0.5),   # 0: open -> click HERO_ADD (candidate 1)
                    capture("c:targets", 0.5),  # 1: swap circles visible -> click SWAP_SLOT_3
                    capture("c:drawer", 0.5),   # 2: settled, STILL dead -> scroll roster!
                    capture("c:drawer", 0.5),   # 3: candidate 2 -> click HERO_ADD
                    capture("c:targets", 0.5),  # 4: swap circles visible -> click SWAP_SLOT_3
                    capture("c:alive", 0.5),    # 5: settled, slot 3 alive -> success!
                ],
                clock,
                imgs,
            )
            scrolls: list[int] = []
            replay.drag = lambda p1, p2, **kw: scrolls.append(replay.index)
            self.assertTrue(replay.task._replace_dead_heroes(skip_first_screenshot=True))
            self.assertEqual(scrolls, [2])
            self.assertEqual(
                replay.actions,
                [
                    (0, "AUTOMATON_TOWER_HERO_ADD"),
                    (1, "AUTOMATON_TOWER_SWAP_SLOT_3"),
                    (3, "AUTOMATON_TOWER_HERO_ADD"),
                    (4, "AUTOMATON_TOWER_SWAP_SLOT_3"),
                ],
            )

    def test_multi_dead_heroes_scroll_between_slots_to_avoid_reselecting_same_candidate(self) -> None:
        # P1-1: When slots 1 (top) and 2 (bottom) are both dead, slot 2 MUST be replaced
        # BEFORE slot 1 (clearing slot 2's revive icon before touching slot 1's swap circle),
        # with a mandatory roster scroll between slots and live offset-based click coordinates.
        imgs = {
            "c:dead_1_2": _prep_swap_canvas(dead_slots=(1, 2), drawer_open=True, hero_add=True),
            "c:t_1_2": _prep_swap_canvas(dead_slots=(1, 2), drawer_open=True, hero_add=True, swap_slots=(0, 1, 2, 3)),
            "c:dead_1": _prep_swap_canvas(dead_slots=(1,), drawer_open=True, hero_add=True),
            "c:t_1": _prep_swap_canvas(dead_slots=(1,), drawer_open=True, hero_add=True, swap_slots=(0, 1, 2, 3)),
            "c:alive": _prep_swap_canvas(dead_slots=(), drawer_open=True, hero_add=True),
        }
        with ControlledClock() as clock:
            replay = _CustomTowerReplay(
                [
                    capture("c:dead_1_2", 0.5),  # 0: slot 2 prioritized over slot 1 -> click HERO_ADD
                    capture("c:t_1_2", 0.5),     # 1: click SWAP_SLOT_2 first!
                    capture("c:dead_1", 0.5),    # 2: slot 2 cleared, slot 1 still dead -> MUST scroll!
                    capture("c:dead_1", 0.5),    # 3: next candidate -> click HERO_ADD
                    capture("c:t_1", 0.5),       # 4: click SWAP_SLOT_1 second!
                    capture("c:alive", 0.5),     # 5: all alive -> done!
                ],
                clock,
                imgs,
            )
            scrolls: list[int] = []
            replay.drag = lambda p1, p2, **kw: scrolls.append(replay.index)
            self.assertTrue(replay.task._replace_dead_heroes(skip_first_screenshot=True))
            self.assertEqual(scrolls, [2])
            self.assertEqual(
                replay.actions,
                [
                    (0, "AUTOMATON_TOWER_HERO_ADD"),
                    (1, "AUTOMATON_TOWER_SWAP_SLOT_2"),
                    (3, "AUTOMATON_TOWER_HERO_ADD"),
                    (4, "AUTOMATON_TOWER_SWAP_SLOT_1"),
                ],
            )

    def test_p1_2_occluded_battle_start_collapses_drawer_and_p2_2_scroll_bounce_waits_without_extra_scroll(
        self,
    ) -> None:
        # P1-2: Drawer open with occluded BATTLE_START collapses drawer before returning True.
        drawer_no_start = _compose_canvas(
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_PREPARE_CHECK.png",
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_MANAGE_TEAM.png",
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_MANAGE_SEARCH.png",
        )
        collapsed_ready = _prep_swap_canvas(dead_slots=(), drawer_open=False, hero_add=False)
        with ControlledClock() as clock:
            replay = _CustomTowerReplay(
                [capture("c:occ", 0.5), capture("c:ready", 0.5)],
                clock,
                {"c:occ": drawer_no_start, "c:ready": collapsed_ready},
            )
            self.assertTrue(replay.task._replace_dead_heroes(skip_first_screenshot=True))
            self.assertEqual(replay.actions, [(0, "AUTOMATON_TOWER_MANAGE_TEAM")])

        # P2-2: Scroll bounce frame without HERO_ADD waits briefly (0.3s) for HERO_ADD to reappear
        # instead of burning an extra scroll quota.
        bounce_no_add = _prep_swap_canvas(dead_slots=(3,), drawer_open=True, hero_add=False)
        settled_add = _prep_swap_canvas(dead_slots=(3,), drawer_open=True, hero_add=True)
        targets = _prep_swap_canvas(dead_slots=(3,), drawer_open=True, hero_add=True, swap_slots=(0, 1, 2, 3))
        alive = _prep_swap_canvas(dead_slots=(), drawer_open=True, hero_add=True)
        with ControlledClock() as clock:
            replay_b = _CustomTowerReplay(
                [
                    capture("c:noadd", 0.3),    # 0: missing HERO_ADD -> scroll #1
                    capture("c:noadd", 0.3),    # 1: bounce frame (0.3s < 0.8s) -> wait, NO scroll #2!
                    capture("c:add", 0.3),      # 2: HERO_ADD settled -> click HERO_ADD
                    capture("c:targets", 0.3),  # 3: click SWAP_SLOT_3
                    capture("c:alive", 0.3),    # 4: done!
                ],
                clock,
                {"c:noadd": bounce_no_add, "c:add": settled_add, "c:targets": targets, "c:alive": alive},
            )
            scrolls: list[int] = []
            replay_b.drag = lambda p1, p2, **kw: scrolls.append(replay_b.index)
            self.assertTrue(replay_b.task._replace_dead_heroes(skip_first_screenshot=True))
            self.assertEqual(len(scrolls), 1)

    def test_revive_or_spending_modal_is_cancelled_and_aborted_fail_closed(self) -> None:
        # P0-5: Real synthetic PIL revive modal over dimmed prepare backdrop (NO OCR mock!).
        # Verify closed-loop cancel confirmation AND that _return_to_main NEVER calls handle_popup_confirm
        # even if the first cancel click is swallowed and modal persists into _return_to_main.
        modal_frame = _dimmed_prepare_with_revive_modal("是否消耗雌蕊圣叶复活阵亡英雄？")
        drawer_frame = _prep_swap_canvas(dead_slots=(3,), drawer_open=True, hero_add=True)
        with ControlledClock() as clock:
            replay = _CustomTowerReplay(
                [
                    capture("c:drawer", 0.5),  # 0: drawer open -> click HERO_ADD
                    capture("c:modal", 1.6),   # 1: revive modal pops -> click CANCEL #1
                    capture("c:modal", 1.6),   # 2: click #1 swallowed -> click CANCEL #2
                    capture("c:drawer", 0.5),  # 3: modal confirmed closed -> return False
                ],
                clock,
                {"c:drawer": drawer_frame, "c:modal": modal_frame},
            )
            task = replay.task
            self.assertFalse(task._replace_dead_heroes(skip_first_screenshot=True))
            self.assertEqual(task.exit_reason, "dead_hero_swap_blocked")
            self.assertEqual([n for _, n in replay.actions].count("AUTOMATON_TOWER_SWAP_MODAL_CANCEL"), 2)
            cancel_area = next(
                area for _, name, area in replay.click_areas if name == "AUTOMATON_TOWER_SWAP_MODAL_CANCEL"
            )
            self.assertLess((cancel_area[0] + cancel_area[2]) / 2.0, 580.0)

        # P0-5 part 2: lingering revive modal entering _return_to_main MUST NEVER invoke handle_popup_confirm.
        main_blank = np.zeros((720, 1280, 3), dtype=np.uint8)
        with ControlledClock() as clock:
            replay_ret = _CustomTowerReplay(
                [
                    capture("c:modal", 0.5),
                    capture("c:modal", 0.5),
                    capture("c:drawer", 0.5),
                    capture("c:main", 0.5),
                ],
                clock,
                {"c:modal": modal_frame, "c:drawer": drawer_frame, "c:main": main_blank},
            )
            task_ret = replay_ret.task
            del task_ret.__dict__["ui_additional"]
            task_ret.exit_reason = "dead_hero_swap_blocked"
            task_ret.is_in_main = lambda interval=0: replay_ret.index >= 3
            with patch.object(
                task_ret,
                "handle_popup_confirm",
                side_effect=AssertionError("handle_popup_confirm MUST NOT run after dead_hero_swap_blocked"),
            ):
                self.assertTrue(task_ret._return_to_main())
            self.assertIn("AUTOMATON_TOWER_SWAP_MODAL_CANCEL", [n for _, n in replay_ret.actions])

    def test_exhausted_roster_and_deadline_fail_closed_without_infinite_loop(self) -> None:
        # 1. Roster with no addable candidate hits DEAD_SWAP_MAX_SCROLLS cleanly.
        no_add = _prep_swap_canvas(dead_slots=(3,), drawer_open=True, hero_add=False)
        with ControlledClock() as clock:
            frames = [capture("c:noadd", 1.0) for _ in range(25)]
            replay = _CustomTowerReplay(frames, clock, {"c:noadd": no_add})
            scrolls: list[int] = []
            replay.drag = lambda p1, p2, **kw: scrolls.append(replay.index)
            self.assertFalse(replay.task._replace_dead_heroes(skip_first_screenshot=True))
            self.assertEqual(replay.task.exit_reason, "dead_hero_swap_failed")
            self.assertEqual(len(scrolls), replay.task.DEAD_SWAP_MAX_SCROLLS)

        # 2. Slow unresponsive roster hits immutable DEAD_SWAP_TIMEOUT_SECONDS (45s) cleanly.
        with ControlledClock() as clock:
            frames2 = [capture("c:noadd", 10.0) for _ in range(10)]
            replay2 = _CustomTowerReplay(frames2, clock, {"c:noadd": no_add})
            replay2.drag = lambda p1, p2, **kw: None
            self.assertFalse(replay2.task._replace_dead_heroes(skip_first_screenshot=True))
            self.assertEqual(replay2.task.exit_reason, "dead_hero_swap_failed")


class SmartDeviceAndStaminaExitTests(unittest.TestCase):
    def setUp(self) -> None:
        server.set_lang("global_cn")

    def test_violet_front_scoring_tiers_exclusions_and_unknown_cards(self) -> None:
        from tasks.automaton_tower.smart_device import (
            DeviceCardObservation,
            choose_smart_device,
            score_device_for_preset,
        )

        # 1. Violet exclusive (+150) vs Remnant Violet (MUST NOT match Green Violet -> -120!)
        violet = score_device_for_preset("violet_front", "菲奥雷托强化装置", "专属", "菲奥雷托闪避后反击")
        remnant = score_device_for_preset("violet_front", "残影的菲奥雷托强化装置", "专属", "残影的菲奥雷托闪避提升")
        other_hero = score_device_for_preset("violet_front", "未知开拓者佛里蒂丝强化装置", "专属", "速度提升")
        unknown_hero = score_device_for_preset("violet_front", "海斯特强化装置", "专属", "攻击力提升")
        self.assertGreaterEqual(violet.score, 150)
        self.assertLess(remnant.score, 0)
        self.assertLess(other_hero.score, 0)
        self.assertLess(unknown_hero.score, 0)

        # 2. Front counter > Single attack extra dmg > Generic damage stack
        front_counter = score_device_for_preset(
            "violet_front", "前排英雄反击强化装置", "All 共用", "前排英雄受击时有几率反击"
        )
        single_extra = score_device_for_preset(
            "violet_front",
            "单一攻击1级强化装置",
            "All 共用",
            "我军人员发动单一攻击时，根据自身攻击力等比对全体敌人造成额外伤害。",
            rarity="高级装置",
            level_text="Lv.1/3",
        )
        dmg_stack = score_device_for_preset(
            "violet_front",
            "伤害量叠加提升1级装置",
            "All 共用",
            "回合开始时，伤害量提升13%/26%/40%，最多可叠加5次。",
            rarity="一般装置",
            level_text="Lv.1/3",
        )
        multi_elem = score_device_for_preset(
            "violet_front",
            "多属性强化装置",
            "All 共用",
            "战斗开始时，我军人员属性越多样，攻击力分别提升30%、50%、100%。",
            rarity="高级装置",
        )
        self.assertGreater(front_counter.score, single_extra.score)
        self.assertGreater(single_extra.score, multi_elem.score)
        self.assertGreater(multi_elem.score, dmg_stack.score)

        # 3. Exact Origin 8.8 3-card offer chooses slot 2 (单一攻击1级强化装置)
        offer = [
            DeviceCardObservation(
                slot=0,
                title="伤害量叠加提升1级装置",
                rarity="一般装置",
                tag="All 共用",
                desc="回合开始时，伤害量提升13%/26%/40%，最多可叠加5次。",
                level_text="Lv.1/3",
            ),
            DeviceCardObservation(
                slot=1,
                title="多属性强化装置",
                rarity="高级装置",
                tag="All 共用",
                desc="战斗开始时，我军人员属性越多样，攻击力分别提升30%、50%、100%。",
            ),
            DeviceCardObservation(
                slot=2,
                title="单一攻击1级强化装置",
                rarity="高级装置",
                tag="All 共用",
                desc="我军人员发动单一攻击时，根据自身攻击力等比对全体敌人造成额外伤害。",
                level_text="Lv.1/3",
            ),
        ]
        best_slot, scored = choose_smart_device("violet_front", offer)
        self.assertEqual(best_slot, 2)
        self.assertGreater(scored[2][1].score, scored[1][1].score)
        self.assertGreater(scored[2][1].score, scored[0][1].score)

        # 4. Incompatible class/element/back-row/pure-effectiveness penalties
        warrior = score_device_for_preset("violet_front", "战士攻击力强化装置", "战士", "战士攻击力提升50%")
        fire = score_device_for_preset("violet_front", "(火焰)暴击强化装置", "火焰", "火焰属性英雄暴击率提升")
        back_only = score_device_for_preset("violet_front", "后排英雄强化装置", "All 共用", "后排英雄防御提升")
        pure_eff = score_device_for_preset("violet_front", "命中提升装置", "All 共用", "效果命中提升40%")
        self.assertLess(warrior.score, 0)
        self.assertLess(fire.score, 0)
        self.assertLess(back_only.score, 0)
        self.assertLess(pure_eff.score, 0)

        # 5. Uncataloged brand-new device scores cleanly with zero exception
        brand_new = score_device_for_preset(
            "violet_front",
            "新赛季神秘闪避反击装置",
            "盗贼 自然",
            "回避后发动基本技能追加攻击并附带特殊钉",
            rarity="传说",
        )
        self.assertGreater(brand_new.score, 250)

        # 6. All-empty OCR gracefully falls back to slot 0 without raising
        empty_cards = [DeviceCardObservation(slot=i, title="", rarity="", tag="", desc="") for i in range(3)]
        fallback_slot, _ = choose_smart_device("violet_front", empty_cards)
        self.assertEqual(fallback_slot, 0)

    def test_smart_device_selector_halo_verification_fallback_and_profile_priority(self) -> None:
        from tasks.automaton_tower.assets.assets_automaton_tower_device import (
            DEVICE_LEFT_SELECTED,
            DEVICE_RIGHT_SELECTED,
        )
        from tasks.automaton_tower.smart_device import DeviceCardObservation

        dlg = _compose_canvas(
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_DEVICE_DIALOG.2.png",
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_DEVICE_CONFIRM.png",
        )
        clear = _compose_canvas("assets/global_cn/automaton_tower/AUTOMATON_TOWER_CLEAR.png")

        # 1. Picks slot 2, checks blue halo before confirming, never raises RequestHumanTakeover.
        offer = [
            DeviceCardObservation(0, "战士攻击力强化装置", "一般装置", "战士", "战士攻击力提升"),
            DeviceCardObservation(1, "伤害量叠加提升1级装置", "一般装置", "All 共用", "伤害量提升"),
            DeviceCardObservation(2, "单一攻击1级强化装置", "高级装置", "All 共用", "单一攻击对全体造成额外伤害"),
        ]
        with ControlledClock() as clock:
            replay = _CustomTowerReplay(
                [capture("c:d0", 0.5), capture("c:d1", 0.5), capture("c:clr", 0.5)],
                clock,
                {"c:d0": dlg, "c:d1": dlg, "c:clr": clear},
            )
            task = replay.task
            del task.__dict__["ui_additional"]
            task.device_policy = None
            task.config.AutomatonTower_SmartDevicePreset = "violet_front"
            with (
                patch("tasks.automaton_tower.smart_device.read_device_cards", return_value=offer),
                patch(
                    "tasks.automaton_tower.smart_device.DeviceReader.selected_slot",
                    side_effect=lambda img: 2 if replay.index >= 1 else None,
                ),
                patch.object(
                    AUTOMATON_TOWER_DEVICE_CONFIRM,
                    "match_color",
                    side_effect=lambda img, threshold=30: replay.index >= 1,
                ),
            ):
                self.assertTrue(task._select_first_device(skip_first_screenshot=True))
            self.assertEqual(
                replay.actions,
                [(0, DEVICE_RIGHT_SELECTED.name), (1, AUTOMATON_TOWER_DEVICE_CONFIRM.name)],
            )

        # 2. All-empty OCR retries briefly on fade-in frames before falling back to slot 0 safely.
        empty_offer = [DeviceCardObservation(i, "", "", "", "") for i in range(3)]
        with ControlledClock() as clock:
            replay_empty = _CustomTowerReplay(
                [
                    capture("c:d0", 0.3),  # 0: empty retry #1
                    capture("c:d0", 0.3),  # 1: empty retry #2
                    capture("c:d0", 0.5),  # 2: exhausted retries -> fallback slot 0 -> click LEFT
                    capture("c:d1", 0.5),  # 3: slot 0 selected -> click CONFIRM
                    capture("c:clr", 0.5), # 4: clear -> return True
                ],
                clock,
                {"c:d0": dlg, "c:d1": dlg, "c:clr": clear},
            )
            task_empty = replay_empty.task
            del task_empty.__dict__["ui_additional"]
            task_empty.device_policy = None
            task_empty.config.AutomatonTower_SmartDevicePreset = "violet_front"
            with (
                patch("tasks.automaton_tower.smart_device.read_device_cards", return_value=empty_offer),
                patch(
                    "tasks.automaton_tower.smart_device.DeviceReader.selected_slot",
                    side_effect=lambda img: 0 if replay_empty.index >= 3 else None,
                ),
                patch.object(
                    AUTOMATON_TOWER_DEVICE_CONFIRM,
                    "match_color",
                    side_effect=lambda img, threshold=30: replay_empty.index >= 3,
                ),
            ):
                self.assertTrue(task_empty._select_first_device(skip_first_screenshot=True))
            self.assertEqual(
                replay_empty.actions,
                [(2, DEVICE_LEFT_SELECTED.name), (3, AUTOMATON_TOWER_DEVICE_CONFIRM.name)],
            )

        # 3. Custom YAML device_policy keeps priority over SmartDevicePreset.
        with ControlledClock() as clock:
            replay_pri = _CustomTowerReplay([capture("c:d0", 0.5)], clock, {"c:d0": dlg})
            task_pri = replay_pri.task
            task_pri.device_policy = object()
            task_pri.device_record = object()
            task_pri.config.AutomatonTower_SmartDevicePreset = "violet_front"
            with (
                patch("tasks.automaton_tower.device_selection.DeviceSelector") as custom_sel,
                patch(
                    "tasks.automaton_tower.smart_device.SmartDeviceSelector",
                    side_effect=AssertionError("custom profile must take priority"),
                ),
            ):
                custom_sel.return_value.run.return_value = True
                self.assertTrue(task_pri._select_first_device(skip_first_screenshot=True))
                custom_sel.assert_called_once()

    def test_stamina_stop_cancels_dialog_then_returns_to_main_without_back_spam(self) -> None:
        from tasks.base.assets.assets_base_page import BACK
        from tasks.knights.assets.assets_knights_world_boss_entry_resources import (
            WORLD_BOSS_NO_STAMINA as STAMINA_DIALOG,
        )
        from tasks.knights.assets.assets_knights_world_boss_entry_resources import (
            WORLD_BOSS_STAMINA_CANCEL as STAMINA_CANCEL,
        )

        # Build a dimmed prepare screen overlaid with the exact stamina dialog + Cancel button.
        dimmed_prep = (
            _compose_canvas(
                "assets/global_cn/automaton_tower/AUTOMATON_TOWER_PREPARE_CHECK.png",
                BACK.buttons[0].file,
            ).astype(np.float32)
            * 0.45
        ).astype(np.uint8)
        for rel in (STAMINA_DIALOG.buttons[0].file, STAMINA_CANCEL.buttons[0].file):
            arr = np.array(Image.open(ROOT / rel).convert("RGB"))
            mask = np.any(arr > 0, axis=2)
            dimmed_prep[mask] = arr[mask]

        bright_prep = _compose_canvas(
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_PREPARE_CHECK.png",
            BACK.buttons[0].file,
        )
        main_blank = np.zeros((720, 1280, 3), dtype=np.uint8)

        # Verify STAMINA_CANCEL stays strictly left of the Purchase button (x >= 680).
        self.assertLess(STAMINA_CANCEL.button[2], 640)
        self.assertTrue(STAMINA_DIALOG.match_template_color(dimmed_prep, threshold=30))
        self.assertTrue(STAMINA_CANCEL.match_template_color(dimmed_prep, threshold=30))

        # Scenario: stamina popup appears right as _return_to_main runs -> MUST click ONLY STAMINA_CANCEL first,
        # NEVER click BACK against the dimmed popup, then click BACK once on bright prepare -> main.
        with ControlledClock() as clock:
            replay = _CustomTowerReplay(
                [
                    capture("c:stam", 0.5),  # 0: initial frame
                    capture("c:stam", 0.5),  # 1: _return_to_main sees stamina dialog -> clicks STAMINA_CANCEL
                    capture("c:prep", 0.5),  # 2: dialog closed -> exits _cancel_stamina_dialog
                    capture("c:prep", 0.5),  # 3: _return_to_main sees bright BACK -> clicks BACK
                    capture("c:main", 0.5),  # 4: arrived at main!
                ],
                clock,
                {"c:stam": dimmed_prep, "c:prep": bright_prep, "c:main": main_blank},
            )
            task = replay.task
            del task.__dict__["ui_additional"]
            task.is_in_main = lambda interval=0: replay.index >= 4
            self.assertTrue(task._return_to_main())
            self.assertEqual(replay.actions, [(1, STAMINA_CANCEL.name), (3, BACK.name)])

        # P0-4: _next_floor() MUST detect stamina dialog BEFORE _is_prepare_page() and return "stamina"
        # directly (never cancel + 5s wait + re-click NEXT_FLOOR infinite loop!), and _cancel_stamina_dialog()
        # exits immediately on CLEAR without waiting 5s.
        clear_with_next = _compose_canvas(
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_CLEAR.png",
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_NEXT_FLOOR.png",
        )
        with ControlledClock() as clock:
            replay_nf = _CustomTowerReplay(
                [capture("c:clr", 0.5), capture("c:stam", 0.5)],
                clock,
                {"c:clr": clear_with_next, "c:stam": dimmed_prep},
            )
            task_nf = replay_nf.task
            self.assertEqual(task_nf._next_floor(), "stamina")
            self.assertEqual(replay_nf.actions, [])

        with ControlledClock() as clock:
            replay_cancel_clr = _CustomTowerReplay(
                [capture("c:stam", 0.5), capture("c:clr", 0.5)],
                clock,
                {"c:stam": dimmed_prep, "c:clr": clear_with_next},
            )
            replay_cancel_clr.task._cancel_stamina_dialog()
            self.assertEqual(replay_cancel_clr.actions, [(0, STAMINA_CANCEL.name)])
            self.assertEqual(replay_cancel_clr.index, 1)

    def test_real_in_repo_fixtures_selected_slot_without_mock_and_scoring_matrix(self) -> None:
        from tasks.automaton_tower.device_selection import DeviceReader
        from tasks.automaton_tower.smart_device import (
            choose_smart_device,
            read_device_cards,
            score_device_for_preset,
        )

        fdir = ROOT / "tests/fixtures/automaton_tower/global_cn"
        reader = DeviceReader("cn")

        # P0-1: All 6 real selected fixtures + unselected fixtures (NO mock of selected_slot!).
        for fname, expected in (
            ("2026-11-15_00-21-36-380571.png", 1),
            ("2026-11-15_14-43-21-857733.png", 0),
            ("2026-11-15_18-05-42-922214.png", 1),
            ("2026-11-15_18-05-46-907553.png", 0),
            ("2026-11-15_18-05-52-680786.png", 2),
            ("2026-11-15_18-18-48-486917.png", 0),
            ("2026-11-15_00-21-33-720501.png", None),
            ("2026-11-15_18-10-02-444204.png", None),
        ):
            with self.subTest(fixture=fname):
                arr = np.array(Image.open(fdir / fname).convert("RGB"))
                self.assertEqual(reader.selected_slot(arr), expected)

        # P1-1 + P2-1 adversarial selected_slot checks: dual-bright slots, dual real-image
        # composite, solid uniform canvas, and green/purple non-cyan colors MUST all return None.
        from tasks.automaton_tower.device_selection import SELECT_BUTTONS

        def _paint_arcs(colors: dict[int, tuple[int, int, int]]) -> np.ndarray:
            canvas = np.zeros((720, 1280, 3), dtype=np.uint8)
            for idx, rgb in colors.items():
                x1, y1, x2, y2 = SELECT_BUTTONS[idx].area
                canvas[y1:y2, x1:x2] = rgb
            return canvas

        for label, bad_img in (
            ("dual_01_cyan", _paint_arcs({0: (78, 126, 149), 1: (78, 126, 149)})),
            ("dual_12_cyan", _paint_arcs({1: (78, 126, 149), 2: (78, 126, 149)})),
            ("solid_106_135_155", np.full((720, 1280, 3), (106, 135, 155), dtype=np.uint8)),
            ("bright_green", _paint_arcs({1: (10, 220, 140)})),
            ("emerald_green", _paint_arcs({1: (30, 180, 136)})),
            ("purple", _paint_arcs({1: (150, 118, 200)})),
            ("lavender", _paint_arcs({1: (180, 140, 230)})),
        ):
            with self.subTest(adversarial_selected_slot=label):
                self.assertIsNone(reader.selected_slot(bad_img))

        # Dual real-image composite: slot 0 from 18-05-46 (slot 0 selected) + slot 1 from 00-21-36 (slot 1 selected).
        img_180546 = np.array(Image.open(fdir / "2026-11-15_18-05-46-907553.png").convert("RGB"))
        img_002136_src = np.array(Image.open(fdir / "2026-11-15_00-21-36-380571.png").convert("RGB"))
        dual_real = img_180546.copy()
        x1, y1, x2, y2 = SELECT_BUTTONS[1].area
        dual_real[y1:y2, x1:x2] = img_002136_src[y1:y2, x1:x2]
        self.assertIsNone(reader.selected_slot(dual_real))

        # P2-2: 45%-dimmed AUTOMATON_TOWER_MANAGE_TEAM triggers _is_dimmed_prepare_backdrop(),
        # while bright AUTOMATON_TOWER_MANAGE_TEAM does NOT.
        manage_bright = _compose_canvas("assets/global_cn/automaton_tower/AUTOMATON_TOWER_MANAGE_TEAM.png")
        manage_dim45 = (manage_bright.astype(np.float32) * 0.45).astype(np.uint8)
        with ControlledClock() as clock:
            replay_dim = _CustomTowerReplay(
                [capture("m:bright", 0.5), capture("m:dim45", 0.5)],
                clock,
                {"m:bright": manage_bright, "m:dim45": manage_dim45},
            )
            self.assertFalse(replay_dim.task._is_dimmed_prepare_backdrop())
            replay_dim.task.device.screenshot()
            self.assertTrue(replay_dim.task._is_dimmed_prepare_backdrop())

        # P0-1 + P0-3 live replay on 00-21-36 WITHOUT mocking selected_slot: confirms slot 1 immediately!
        img_002136 = np.array(Image.open(fdir / "2026-11-15_00-21-36-380571.png").convert("RGB"))
        clear = _compose_canvas("assets/global_cn/automaton_tower/AUTOMATON_TOWER_CLEAR.png")
        with ControlledClock() as clock:
            replay_real = _CustomTowerReplay(
                [capture("real:002136", 0.5), capture("real:clr", 0.5)],
                clock,
                {"real:002136": img_002136, "real:clr": clear},
            )
            t_real = replay_real.task
            del t_real.__dict__["ui_additional"]
            t_real.device_policy = None
            t_real.config.AutomatonTower_SmartDevicePreset = "violet_front"
            self.assertTrue(t_real._select_first_device(skip_first_screenshot=True))
            self.assertEqual(replay_real.actions, [(0, AUTOMATON_TOWER_DEVICE_CONFIRM.name)])

        # P0-2 / P0-3 / P1-3 real fixture OCR scoring assertions
        # 1) 18-05-42: front counter > element advantage > other hero exclusive (<0)
        b_0542, s_0542 = choose_smart_device(
            "violet_front", read_device_cards(np.array(Image.open(fdir / "2026-11-15_18-05-42-922214.png").convert("RGB")))
        )
        self.assertEqual(b_0542, 0)
        self.assertLess(s_0542[1][1].score, 0)

        # 2) 18-10-02: single attack Lv.2 > crit rate > back-row hero (no double-dip on 暴击伤害提升!)
        b_1002, s_1002 = choose_smart_device(
            "violet_front", read_device_cards(np.array(Image.open(fdir / "2026-11-15_18-10-02-444204.png").convert("RGB")))
        )
        self.assertEqual(b_1002, 2)
        self.assertGreater(s_1002[0][1].score, s_1002[1][1].score)

        # 3) 18-11-36: earth crit (+125) > light/dark & fire crit (both hard-excluded < 0)
        b_1136, s_1136 = choose_smart_device(
            "violet_front", read_device_cards(np.array(Image.open(fdir / "2026-11-15_18-11-36-127159.png").convert("RGB")))
        )
        self.assertEqual(b_1136, 1)
        self.assertLess(s_1136[0][1].score, 0)
        self.assertLess(s_1136[2][1].score, 0)

        # 4) 18-18-38: thief basic repeat > soul weaver action (NOT falsely -120!) > warrior attack (< 0)
        b_1838, s_1838 = choose_smart_device(
            "violet_front", read_device_cards(np.array(Image.open(fdir / "2026-11-15_18-18-38-564782.png").convert("RGB")))
        )
        self.assertEqual(b_1838, 0)
        self.assertGreater(s_1838[2][1].score, 0)
        self.assertLess(s_1838[1][1].score, 0)

        # P0-2 adversarial hard-exclude PoCs: MUST NEVER surpass 0 even with rich carry keywords!
        for title, tag, desc in (
            ("残影的菲奥雷托强化装置", "英雄", "残影的菲奥雷托闪避后反击并提升暴击伤害与单一攻击"),
            ("（火焰）单一攻击暴击强化装置", "火焰", "火焰英雄单一攻击造成全体额外伤害且暴击率提升"),
            ("赛瑞丝专属装置", "英雄", "赛瑞丝基本技能连射并附加特殊钉"),
            ("（战士）攻击强化装置", "战士", "战士英雄伤害量、暴击率提升40%"),
        ):
            with self.subTest(hard_excl=title):
                self.assertLess(score_device_for_preset("violet_front", title, tag, desc, rarity="传说").score, 0)

        # P2-3: "对后排敌人造成伤害" is NOT back_row_only, and Lv.Max / 英雄装置 get tie-breakers.
        enemy_back = score_device_for_preset("violet_front", "追击装置", "All 共用", "对后排敌人造成额外伤害", rarity="英雄装置", level_text="Lv.Max")
        self.assertGreaterEqual(enemy_back.score, 8)
        self.assertNotIn("exclude:back_row(-50)", enemy_back.reasons)


if __name__ == "__main__":
    unittest.main()

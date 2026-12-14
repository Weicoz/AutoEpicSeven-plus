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
                    (2, "AUTOMATON_TOWER_ENTER"),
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
            ("伤害量叠加提升1级装置", "damage_stack_lv1", 3),
            ("多属性强化装置", "multi_element", None),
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

            def _write(name, data):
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


if __name__ == "__main__":
    unittest.main()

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
    AUTOMATON_TOWER_DEVICE_CONFIRM,
    AUTOMATON_TOWER_DEVICE_DIALOG,
    AUTOMATON_TOWER_ENTER,
    AUTOMATON_TOWER_LANDING_CHECK,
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

        # AutomatonTower.ui_additional resolves device dialog if it pops during navigation
        prompt_only = _compose_canvas(
            "assets/global_cn/automaton_tower/AUTOMATON_TOWER_DEVICE_DIALOG.2.png",
        )
        with ControlledClock() as clock:
            replay2 = _CustomTowerReplay(
                [capture("custom:dlg", 0.5)],
                clock,
                {"custom:dlg": prompt_only},
            )
            task2 = replay2.task
            from tasks.automaton_tower.automaton_tower import AutomatonTower

            with patch.object(task2, "_select_first_device", return_value=True) as sel:
                self.assertTrue(AutomatonTower.ui_additional(task2))
                sel.assert_called_once_with(skip_first_screenshot=True)


if __name__ == "__main__":
    unittest.main()

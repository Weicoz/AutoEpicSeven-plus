"""Offline unit tests for fail-closed Epic Pass free reward claiming."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta
from unittest.mock import Mock, patch

import numpy as np

from tasks.activity.epic_pass import (
    EPIC_PASS_TITLE,
    MISSION_TAB_AREA,
    REWARD_TAB_AREA,
    EpicPass,
    contains_forbidden_spend_text,
    is_epic_pass_checked_today,
    is_forbidden_area,
    mark_epic_pass_checked_today,
)
from tasks.base.assets.assets_base_popup import POPUP_CANCEL


class _FakeConfig:
    def __init__(self, package="com.stove.epic7.google", update="02:00"):
        self.Emulator_PackageName = package
        self.Scheduler_ServerUpdate = update
        self.LimitedActivity_Scheduler_ServerUpdate = update
        self.LimitedActivity_GetEpicPassFreeReward = True
        self._store: dict[str, object] = {}

    def cross_get(self, path: str, default=None):
        return self._store.get(path, default)

    def cross_set(self, path: str, value):
        self._store[path] = value


class _FakeDevice:
    def __init__(self):
        self.image = np.zeros((720, 1280, 3), dtype=np.uint8)
        self.clicks: list[tuple[str, tuple[int, int, int, int]]] = []
        self.screenshots = 0

    def click(self, button):
        name = getattr(button, "name", str(button))
        area = getattr(button, "area", (0, 0, 0, 0))
        self.clicks.append((name, area))

    def screenshot(self):
        self.screenshots += 1


class EpicPassTests(unittest.TestCase):
    def _make_pass(self):
        config = _FakeConfig()
        device = _FakeDevice()
        task = EpicPass(config=config, device=device, task="LimitedActivity")
        task._return_to_lobby = Mock()
        return task, config, device

    def test_forbidden_coordinates_and_spend_keywords(self):
        # Hard-blocked PR-0 capture boxes.
        self.assertEqual(is_forbidden_area((784, 166, 906, 196)), "buy_season_rank")
        self.assertEqual(is_forbidden_area((1027, 567, 1173, 589)), "upgrade_epic_pass")
        self.assertEqual(is_forbidden_area((450, 485, 520, 520)), "premium_reward_row")
        # Free reward row must remain clickable.
        self.assertIsNone(is_forbidden_area((500, 330, 560, 370)))

        for bad in ("天空石900", "购买赛季Rank", "升级史诗通行券", "超值奖励", "解锁1800", "付费"):
            with self.subTest(text=bad):
                self.assertTrue(contains_forbidden_spend_text(bad))
        for good in ("免费奖励", "领取", "任务", "全部领取"):
            with self.subTest(text=good):
                self.assertFalse(contains_forbidden_spend_text(good))

    def test_normal_claim_checks_missions_then_free_rewards_and_returns(self):
        task, config, device = self._make_pass()
        now = datetime.now().replace(microsecond=0)

        def fake_ocr_lines(area, name):
            if name == "EpicPassLobbyEntry":
                return [(EPIC_PASS_TITLE, (13, 412, 104, 442))]
            if name == "EpicPassMission":
                # Emit one claimable mission on first pass, none afterwards.
                clicked = [c for c in device.clicks if c[0] == "EpicPassMissionClaim"]
                return [] if clicked else [("领取", (900, 260, 980, 300))]
            if name == "EpicPassFreeReward":
                clicked = [c for c in device.clicks if c[0] == "EpicPassFreeRewardClaim"]
                return [] if clicked else [("领取", (520, 330, 580, 370))]
            return []

        def fake_single(area, name):
            if name == "EpicPassTitle":
                return EPIC_PASS_TITLE if any(c[0] == "EpicPassEntry" for c in device.clicks) else ""
            return ""

        with (
            patch.object(task, "_ocr_lines", side_effect=fake_ocr_lines),
            patch.object(task, "_ocr_single_line", side_effect=fake_single),
            patch.object(task, "_handle_popup_fail_closed", return_value="none"),
        ):
            self.assertTrue(task.run_claim(now=now))

        names = [c[0] for c in device.clicks]
        self.assertEqual(
            names,
            [
                "EpicPassEntry",
                "EpicPassMissionTab",
                "EpicPassMissionClaim",
                "EpicPassRewardTab",
                "EpicPassFreeRewardClaim",
            ],
        )
        self.assertEqual(device.clicks[1][1], MISSION_TAB_AREA)
        self.assertEqual(device.clicks[3][1], REWARD_TAB_AREA)
        task._return_to_lobby.assert_called_once()
        self.assertTrue(is_epic_pass_checked_today(config, now=now))

    def test_missing_lobby_entry_skips_without_marking_checked(self):
        task, config, device = self._make_pass()
        now = datetime.now().replace(microsecond=0)

        with (
            patch.object(task, "_ocr_lines", return_value=[]),
            patch.object(task, "_ocr_single_line", return_value=""),
        ):
            self.assertTrue(task.run_claim(now=now))

        self.assertEqual(device.clicks, [])
        task._return_to_lobby.assert_not_called()
        self.assertFalse(is_epic_pass_checked_today(config, now=now))

    def test_safe_click_blocks_forbidden_zones_and_premium_row(self):
        task, _, device = self._make_pass()
        self.assertFalse(task._safe_click_area((784, 166, 906, 196), "RankBtn", surrounding_text="购买赛季Rank"))
        self.assertFalse(task._safe_click_area((1027, 567, 1173, 589), "UpgradeBtn", surrounding_text="升级史诗通行券"))
        self.assertFalse(task._safe_click_area((500, 485, 580, 520), "PremiumRow", surrounding_text="领取"))
        self.assertFalse(task._safe_click_area((500, 330, 580, 370), "SpendText", surrounding_text="花费900天空石解锁"))
        self.assertEqual(device.clicks, [])

    def test_spend_popup_clicks_only_cancel_and_aborts_fail_closed(self):
        task, config, device = self._make_pass()
        now = datetime.now().replace(microsecond=0)

        with (
            patch.object(task, "_is_on_epic_pass", return_value=True),
            patch.object(task, "_ocr_single_line", return_value="是否花费900天空石升级史诗通行券"),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=True),
        ):
            self.assertFalse(task.run_claim(now=now))

        # First click switches to Mission tab, then spend popup cancels and aborts.
        self.assertEqual([c[0] for c in device.clicks], ["EpicPassMissionTab", "POPUP_CANCEL"])
        task._return_to_lobby.assert_called_once()
        self.assertFalse(is_epic_pass_checked_today(config, now=now))

    def test_daily_idempotency_skips_same_day_and_reruns_after_reset(self):
        task, config, device = self._make_pass()
        now = datetime.now().replace(microsecond=0)
        mark_epic_pass_checked_today(config, now=now)
        self.assertTrue(is_epic_pass_checked_today(config, now=now))

        # Same day: skipped without OCR or clicks.
        with patch.object(task, "_ocr_lines") as ocr_lines:
            self.assertTrue(task.run_claim(now=now))
            ocr_lines.assert_not_called()
        self.assertEqual(device.clicks, [])

        # Before last reset (yesterday): must re-scan.
        yesterday = now - timedelta(days=2)
        mark_epic_pass_checked_today(config, now=yesterday)
        self.assertFalse(is_epic_pass_checked_today(config, now=now))


if __name__ == "__main__":
    unittest.main()

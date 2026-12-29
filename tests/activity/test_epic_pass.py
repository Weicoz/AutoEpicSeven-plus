"""Offline unit tests for fail-closed Epic Pass free reward claiming."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

import numpy as np

from module.config import server
from tasks.activity.epic_pass import (
    BACK_FALLBACK_BUTTON,
    EPIC_PASS_TITLE,
    MISSION_TAB_AREA,
    POPUP_TEXT_AREA,
    REWARD_TAB_AREA,
    EpicPass,
    contains_forbidden_spend_text,
    is_epic_pass_checked_today,
    is_epic_pass_language_supported,
    is_forbidden_area,
    mark_epic_pass_checked_today,
)
from tasks.base.assets.assets_base_page import BACK
from tasks.base.assets.assets_base_popup import POPUP_CANCEL, TOUCH_TO_CLOSE


class _FakeConfig:
    def __init__(self, package="com.stove.epic7.google", update="02:00", game_lang="cn"):
        self.Emulator_PackageName = package
        self.Emulator_GameLanguage = game_lang
        self.Scheduler_ServerUpdate = update
        self.LimitedActivity_Scheduler_ServerUpdate = update
        self.LimitedActivity_GetEpicPassFreeReward = True
        self._store: dict[str, object] = {}

    def cross_get(self, path: str, default=None):
        return self._store.get(path, default)

    def cross_set(self, path: str, value):
        self._store[path] = value


class _FakeDevice:
    def __init__(self, *, image_is_none: bool = False):
        self.image = None if image_is_none else np.zeros((720, 1280, 3), dtype=np.uint8)
        self.clicks: list[tuple[str, tuple[int, int, int, int]]] = []
        self.screenshots = 0
        self.on_screenshot = None

    def click(self, button):
        name = getattr(button, "name", str(button))
        area = getattr(button, "area", (0, 0, 0, 0))
        self.clicks.append((name, area))

    def screenshot(self):
        self.screenshots += 1
        if self.image is None:
            self.image = np.zeros((720, 1280, 3), dtype=np.uint8)
        if self.on_screenshot is not None:
            self.on_screenshot(self)


class EpicPassTests(unittest.TestCase):
    def _make_pass(self, *, package="com.stove.epic7.google", game_lang="cn", image_is_none=False):
        config = _FakeConfig(package=package, game_lang=game_lang)
        device = _FakeDevice(image_is_none=image_is_none)
        task = EpicPass(config=config, device=device, task="LimitedActivity")
        return task, config, device

    def test_forbidden_coordinates_and_spend_keywords(self):
        self.assertEqual(is_forbidden_area((784, 166, 906, 196)), "buy_season_rank")
        self.assertEqual(is_forbidden_area((1027, 567, 1173, 589)), "upgrade_epic_pass")
        self.assertEqual(is_forbidden_area((450, 485, 520, 520)), "premium_reward_row")
        self.assertIsNone(is_forbidden_area((500, 330, 560, 370)))

        for bad in ("天空石900", "购买赛季Rank", "升级史诗通行券", "超值奖励", "解锁1800", "付费"):
            with self.subTest(text=bad):
                self.assertTrue(contains_forbidden_spend_text(bad))
        for good in ("免费奖励", "领取", "任务", "全部领取"):
            with self.subTest(text=good):
                self.assertFalse(contains_forbidden_spend_text(good))

    def test_normal_claim_checks_missions_then_free_rewards_and_returns_safely(self):
        task, config, device = self._make_pass()
        now = datetime.now().replace(microsecond=0)
        page_state = {"page": "main"}

        orig_click = device.click

        def tracked_click(button):
            orig_click(button)
            name = getattr(button, "name", str(button))
            if name == "EpicPassEntry":
                page_state["page"] = "epic_pass"
            elif name in (BACK.name, BACK_FALLBACK_BUTTON.name):
                page_state["page"] = "main"

        device.click = tracked_click

        def fake_ocr_lines(area, name):
            if name == "EpicPassLobbyEntry":
                return [(EPIC_PASS_TITLE, (13, 412, 104, 442))]
            if name == "EpicPassMission":
                clicked = [c for c in device.clicks if c[0] == "EpicPassMissionClaim"]
                return [] if clicked else [("领取", (900, 260, 980, 300))]
            if name == "EpicPassFreeReward":
                clicked = [c for c in device.clicks if c[0] == "EpicPassFreeRewardClaim"]
                return [] if clicked else [("领取", (520, 330, 580, 370))]
            return []

        def fake_single(area, name):
            if name == "EpicPassTitle":
                return EPIC_PASS_TITLE if page_state["page"] == "epic_pass" else ""
            return ""

        with (
            patch.object(server, "lang", "global_cn"),
            patch.object(task, "is_in_main", side_effect=lambda interval=0: page_state["page"] == "main"),
            patch.object(task, "_ocr_lines", side_effect=fake_ocr_lines),
            patch.object(task, "_ocr_single_line", side_effect=fake_single),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(BACK, "match_template_color", return_value=True),
            patch.object(task, "ui_goto") as ui_goto_mock,
            patch.object(task, "handle_popup_confirm") as confirm_mock,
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
                BACK.name,
            ],
        )
        self.assertEqual(device.clicks[1][1], MISSION_TAB_AREA)
        self.assertEqual(device.clicks[3][1], REWARD_TAB_AREA)
        ui_goto_mock.assert_not_called()
        confirm_mock.assert_not_called()
        self.assertEqual(page_state["page"], "main")
        self.assertTrue(is_epic_pass_checked_today(config, now=now))

    def test_return_to_lobby_closes_cancel_popup_then_clicks_back_never_ui_goto_or_confirm(self):
        task, _, device = self._make_pass()
        # Frame 0: POPUP_CANCEL visible; after 1st click still visible (swallowed),
        # after 2nd click gone; then BACK click returns to main.
        state = {"cancel_hits_left": 2, "in_main": False}

        orig_click = device.click

        def tracked_click(button):
            orig_click(button)
            name = getattr(button, "name", str(button))
            if name == POPUP_CANCEL.name and state["cancel_hits_left"] > 0:
                state["cancel_hits_left"] -= 1
            elif name in (BACK.name, BACK_FALLBACK_BUTTON.name):
                state["in_main"] = True

        device.click = tracked_click

        with (
            patch.object(POPUP_CANCEL, "match_template_color", side_effect=lambda img: state["cancel_hits_left"] > 0),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(BACK, "match_template_color", return_value=False),
            patch.object(task, "is_in_main", side_effect=lambda interval=0: state["in_main"]),
            patch.object(task, "_ocr_lines", return_value=[("未知弹窗", (400, 200, 600, 240))]),
            patch.object(task, "ui_goto") as ui_goto_mock,
            patch.object(task, "handle_popup_confirm") as confirm_mock,
        ):
            self.assertTrue(task._return_to_lobby())

        self.assertEqual(
            [c[0] for c in device.clicks],
            [POPUP_CANCEL.name, POPUP_CANCEL.name, BACK_FALLBACK_BUTTON.name],
        )
        ui_goto_mock.assert_not_called()
        confirm_mock.assert_not_called()

    def test_safe_click_area_blocks_live_nearby_spend_ocr_even_with_safe_surrounding_text(self):
        task, _, device = self._make_pass()

        for spend_line in ("900天空石", "升级史诗通行券"):
            with (
                self.subTest(spend_line=spend_line),
                patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
                patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
                patch.object(
                    task,
                    "_ocr_lines",
                    side_effect=lambda area, name, text=spend_line: [] if name == "EpicPassPopup" else [(text, area)],
                ),
            ):
                self.assertFalse(
                    task._safe_click_area((500, 330, 580, 370), "EpicPassFreeRewardClaim", surrounding_text="领取")
                )
        self.assertEqual(device.clicks, [])

    def test_safe_click_blocks_forbidden_zones_and_premium_row(self):
        task, _, device = self._make_pass()
        with (
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(task, "_ocr_lines", return_value=[]),
        ):
            self.assertFalse(task._safe_click_area((784, 166, 906, 196), "RankBtn", surrounding_text="购买赛季Rank"))
            self.assertFalse(task._safe_click_area((1027, 567, 1173, 589), "UpgradeBtn", surrounding_text="升级史诗通行券"))
            self.assertFalse(task._safe_click_area((500, 485, 580, 520), "PremiumRow", surrounding_text="领取"))
            self.assertFalse(task._safe_click_area((500, 330, 580, 370), "SpendText", surrounding_text="花费900天空石解锁"))
        self.assertEqual(device.clicks, [])

    def test_handle_popup_fail_closed_uses_multiline_ocr_retries_swallowed_cancel_and_blocks_unknown_popup(self):
        task, _, device = self._make_pass()
        seen_areas = []
        state = {"cancel_hits_left": 2}

        orig_click = device.click

        def tracked_click(button):
            orig_click(button)
            if getattr(button, "name", "") == POPUP_CANCEL.name and state["cancel_hits_left"] > 0:
                state["cancel_hits_left"] -= 1

        device.click = tracked_click

        def fake_ocr_lines(area, name):
            seen_areas.append((area, name))
            # Unrelated / unknown text without spend keywords must still fail closed.
            return [("普通提示", (420, 220, 580, 260)), ("确认操作", (420, 280, 580, 320))]

        with (
            patch.object(task, "_ocr_lines", side_effect=fake_ocr_lines),
            patch.object(task, "_ocr_single_line") as single_mock,
            patch.object(POPUP_CANCEL, "match_template_color", side_effect=lambda img: state["cancel_hits_left"] > 0),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
        ):
            self.assertEqual(task._handle_popup_fail_closed(), "spend_blocked")

        single_mock.assert_not_called()
        self.assertIn((POPUP_TEXT_AREA, "EpicPassPopup"), seen_areas)
        self.assertEqual([c[0] for c in device.clicks], [POPUP_CANCEL.name, POPUP_CANCEL.name])

    def test_spend_popup_clicks_only_cancel_and_aborts_fail_closed_then_returns(self):
        task, config, device = self._make_pass()
        now = datetime.now().replace(microsecond=0)
        state = {"cancel_visible": True, "in_main": False}

        orig_click = device.click

        def tracked_click(button):
            orig_click(button)
            name = getattr(button, "name", str(button))
            if name == POPUP_CANCEL.name:
                state["cancel_visible"] = False
            elif name in (BACK.name, BACK_FALLBACK_BUTTON.name):
                state["in_main"] = True

        device.click = tracked_click

        with (
            patch.object(server, "lang", "global_cn"),
            patch.object(task, "_is_on_epic_pass", return_value=True),
            patch.object(task, "is_in_main", side_effect=lambda interval=0: state["in_main"]),
            patch.object(task, "_ocr_lines", return_value=[("是否花费900天空石升级史诗通行券", POPUP_TEXT_AREA)]),
            patch.object(POPUP_CANCEL, "match_template_color", side_effect=lambda img: state["cancel_visible"]),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(BACK, "match_template_color", return_value=True),
            patch.object(task, "ui_goto") as ui_goto_mock,
            patch.object(task, "handle_popup_confirm") as confirm_mock,
        ):
            self.assertFalse(task.run_claim(now=now))

        # Popup blocks before Mission tab click, cancels via POPUP_CANCEL, then returns via BACK.
        self.assertEqual([c[0] for c in device.clicks], [POPUP_CANCEL.name, BACK.name])
        ui_goto_mock.assert_not_called()
        confirm_mock.assert_not_called()
        self.assertFalse(is_epic_pass_checked_today(config, now=now))

    def test_run_claim_screenshots_when_image_is_none_and_returns_to_lobby_from_other_page(self):
        task, config, device = self._make_pass(image_is_none=True)
        now = datetime.now().replace(microsecond=0)
        state = {"in_main": False}

        orig_click = device.click

        def tracked_click(button):
            orig_click(button)
            if getattr(button, "name", "") in (BACK.name, BACK_FALLBACK_BUTTON.name):
                state["in_main"] = True

        device.click = tracked_click

        with (
            patch.object(server, "lang", "global_cn"),
            patch.object(task, "_ocr_single_line", return_value=""),
            patch.object(task, "_ocr_lines", return_value=[]),
            patch.object(task, "is_in_main", side_effect=lambda interval=0: state["in_main"]),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(BACK, "match_template_color", return_value=True),
        ):
            # After returning to lobby, entry is missing -> safely returns True without marking checked.
            self.assertTrue(task.run_claim(now=now))

        self.assertGreaterEqual(device.screenshots, 2)
        self.assertEqual([c[0] for c in device.clicks], [BACK.name])
        self.assertFalse(is_epic_pass_checked_today(config, now=now))

    def test_run_claim_returns_false_if_cannot_reach_lobby_from_other_page(self):
        task, config, _device = self._make_pass(image_is_none=True)
        now = datetime.now().replace(microsecond=0)

        with (
            patch.object(server, "lang", "global_cn"),
            patch.object(task, "_ocr_single_line", return_value=""),
            patch.object(task, "_ocr_lines", return_value=[]),
            patch.object(task, "is_in_main", return_value=False),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(BACK, "match_template_color", return_value=True),
        ):
            self.assertFalse(task.run_claim(now=now))
        self.assertFalse(is_epic_pass_checked_today(config, now=now))

    def test_missing_lobby_entry_skips_without_marking_checked(self):
        task, config, device = self._make_pass()
        now = datetime.now().replace(microsecond=0)

        with (
            patch.object(server, "lang", "global_cn"),
            patch.object(task, "is_in_main", return_value=True),
            patch.object(task, "_ocr_lines", return_value=[]),
            patch.object(task, "_ocr_single_line", return_value=""),
        ):
            self.assertTrue(task.run_claim(now=now))

        self.assertEqual(device.clicks, [])
        self.assertFalse(is_epic_pass_checked_today(config, now=now))

    def test_non_simplified_chinese_language_skips_safely(self):
        now = datetime.now().replace(microsecond=0)
        for server_lang, game_lang, package in (
            ("global_en", "en", "com.stove.epic7.google"),
            ("global_en", "cn", "com.stove.epic7.google"),
            ("global_cn", "en", "com.stove.epic7.google"),
            ("cn", "cn", "com.zlongame.cn.epicseven"),
        ):
            with self.subTest(server_lang=server_lang, game_lang=game_lang, package=package):
                task, config, device = self._make_pass(package=package, game_lang=game_lang)
                with (
                    patch.object(server, "lang", server_lang),
                    patch.object(task, "_ocr_lines") as ocr_lines,
                    patch.object(task, "_ocr_single_line") as ocr_single,
                ):
                    self.assertFalse(is_epic_pass_language_supported(config))
                    self.assertTrue(task.run_claim(now=now))
                    ocr_lines.assert_not_called()
                    ocr_single.assert_not_called()
                self.assertEqual(device.clicks, [])
                self.assertFalse(is_epic_pass_checked_today(config, now=now))

    def test_daily_idempotency_skips_same_day_and_reruns_after_reset(self):
        task, config, device = self._make_pass()
        now = datetime.now().replace(microsecond=0)
        mark_epic_pass_checked_today(config, now=now)
        self.assertTrue(is_epic_pass_checked_today(config, now=now))

        with (
            patch.object(server, "lang", "global_cn"),
            patch.object(task, "_ocr_lines") as ocr_lines,
        ):
            self.assertTrue(task.run_claim(now=now))
            ocr_lines.assert_not_called()
        self.assertEqual(device.clicks, [])

        yesterday = now - timedelta(days=2)
        mark_epic_pass_checked_today(config, now=yesterday)
        self.assertFalse(is_epic_pass_checked_today(config, now=now))

    def test_limited_activity_entry_without_other_events_runs_epic_pass_safely_when_image_none(self):
        from tasks.activity.limited_activity import LimitedActivityEntry

        config = _FakeConfig()
        device = _FakeDevice(image_is_none=True)
        entry = LimitedActivityEntry(config=config, device=device)

        with (
            patch.object(server, "lang", "global_cn"),
            patch("tasks.activity.entry.active_activities", return_value=[]),
            patch("tasks.activity.entry.delay_next_activity_check") as delay_mock,
            patch.object(EpicPass, "is_in_main", return_value=True),
            patch.object(EpicPass, "_ocr_single_line", return_value=""),
            patch.object(EpicPass, "_ocr_lines", return_value=[]),
        ):
            self.assertTrue(entry.run())

        self.assertGreaterEqual(device.screenshots, 1)
        delay_mock.assert_called_once()

    def test_handle_popup_fail_closed_skips_ocr_when_no_popup_marker(self):
        task, _, _ = self._make_pass()
        with (
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(task, "_ocr_joined_text") as ocr_mock,
        ):
            self.assertEqual(task._handle_popup_fail_closed(), "none")
        ocr_mock.assert_not_called()

    def test_enter_epic_pass_retries_after_swallowed_first_click_and_shifts_click_upward(self):
        task, _, device = self._make_pass()
        task.LOBBY_ENTRY_RETRY_INTERVAL_SECONDS = 0
        task.LOBBY_ENTRY_TIMEOUT_SECONDS = 2
        state = {"page": "main", "entry_clicks": 0}

        orig_click = device.click

        def tracked_click(button):
            orig_click(button)
            if getattr(button, "name", "") == "EpicPassEntry":
                state["entry_clicks"] += 1
                # First click swallowed (e.g. MAATOUCH INIT); 2nd click enters Epic Pass.
                if state["entry_clicks"] >= 2:
                    state["page"] = "epic_pass"

        device.click = tracked_click

        def fake_ocr_lines(area, name):
            if name == "EpicPassLobbyEntry":
                return [(EPIC_PASS_TITLE, (13, 412, 104, 442))]
            return []

        def fake_single(area, name):
            if name == "EpicPassTitle":
                return EPIC_PASS_TITLE if state["page"] == "epic_pass" else ""
            return ""

        with (
            patch.object(task, "is_in_main", side_effect=lambda interval=0: state["page"] == "main"),
            patch.object(task, "_ocr_lines", side_effect=fake_ocr_lines),
            patch.object(task, "_ocr_single_line", side_effect=fake_single),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
        ):
            self.assertEqual(task._enter_epic_pass_from_lobby(), "entered")

        entry_clicks = [c for c in device.clicks if c[0] == "EpicPassEntry"]
        self.assertEqual(len(entry_clicks), 2)
        # Shifted upward by 16px from (13, 412, 104, 442) -> (13, 396, 104, 426).
        self.assertEqual(entry_clicks[0][1], (13, 396, 104, 426))
        self.assertEqual(entry_clicks[1][1], (13, 396, 104, 426))

    def test_enter_epic_pass_stops_at_max_retries_and_fails_safely(self):
        task, _, device = self._make_pass()
        task.LOBBY_ENTRY_RETRY_INTERVAL_SECONDS = 0
        task.LOBBY_ENTRY_TIMEOUT_SECONDS = 0.05
        task.LOBBY_ENTRY_POST_CLICK_CONFIRM_SECONDS = 0.02

        def fake_ocr_lines(area, name):
            if name == "EpicPassLobbyEntry":
                return [(EPIC_PASS_TITLE, (13, 412, 104, 442))]
            return []

        with (
            patch.object(task, "is_in_main", return_value=True),
            patch.object(task, "_ocr_lines", side_effect=fake_ocr_lines),
            patch.object(task, "_ocr_single_line", return_value=""),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
        ):
            self.assertEqual(task._enter_epic_pass_from_lobby(), "failed")

        entry_clicks = [c for c in device.clicks if c[0] == "EpicPassEntry"]
        self.assertEqual(len(entry_clicks), task.MAX_LOBBY_ENTRY_CLICKS)

    def test_enter_epic_pass_timeout_is_18s_and_preserves_3s_post_click_confirm_window(self):
        self.assertEqual(EpicPass.LOBBY_ENTRY_TIMEOUT_SECONDS, 18)
        self.assertGreaterEqual(EpicPass.LOBBY_ENTRY_POST_CLICK_CONFIRM_SECONDS, 3)

        task, _, device = self._make_pass()
        clock = {"now": 100.0}
        state = {"page": "main", "clicks": 0, "polls_after_last_click": 0}

        orig_click = device.click

        def tracked_click(button):
            orig_click(button)
            if getattr(button, "name", "") == "EpicPassEntry":
                state["clicks"] += 1

        def on_screenshot(_dev):
            if state["clicks"] == 1:
                # Jump near timeout (t=117.84s) right before final retry click.
                clock["now"] = 117.84
            elif state["clicks"] == 2:
                # Retry #2 occurs at t=117.84s; advance past 18s total timeout (t=118.5s)
                # but still inside the 3s post-click confirm window -> page finishes loading!
                state["polls_after_last_click"] += 1
                clock["now"] = 118.5
                if state["polls_after_last_click"] >= 2:
                    state["page"] = "epic_pass"

        device.click = tracked_click
        device.on_screenshot = on_screenshot

        def fake_ocr_lines(area, name):
            if name == "EpicPassLobbyEntry":
                return [(EPIC_PASS_TITLE, (13, 412, 104, 442))]
            return []

        def fake_single(area, name):
            if name == "EpicPassTitle":
                return EPIC_PASS_TITLE if state["page"] == "epic_pass" else ""
            return ""

        with (
            patch("module.base.timer.time", side_effect=lambda: clock["now"]),
            patch.object(task, "is_in_main", side_effect=lambda interval=0: state["page"] == "main"),
            patch.object(task, "_ocr_lines", side_effect=fake_ocr_lines),
            patch.object(task, "_ocr_single_line", side_effect=fake_single),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
        ):
            self.assertEqual(task._enter_epic_pass_from_lobby(), "entered")

        self.assertEqual(len([c for c in device.clicks if c[0] == "EpicPassEntry"]), 2)

    def test_tab_scoped_forbidden_zones_allow_mission_claim_at_y500_to_650_while_blocking_reward_row(self):
        # Daily mission claim button at x=800..860, y=500..650:
        mission_claim_box = (805, 535, 855, 575)
        self.assertEqual(is_forbidden_area(mission_claim_box, tab="reward"), "premium_reward_row")
        self.assertIsNone(is_forbidden_area(mission_claim_box, tab="mission"))

        # Global forbidden zones still apply on the Missions tab!
        self.assertEqual(is_forbidden_area((780, 165, 910, 200), tab="mission"), "buy_season_rank")
        self.assertEqual(is_forbidden_area((970, 550, 1230, 620), tab="mission"), "upgrade_epic_pass")

        # Live mission claim at y=535..575 succeeds when nearby OCR has no spend keywords,
        # and is STILL blocked when nearby OCR shows a spend keyword.
        task, _, device = self._make_pass()
        with (
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(task, "_ocr_lines", return_value=[("每日任务 领取", mission_claim_box)]),
        ):
            self.assertTrue(
                task._safe_click_area(
                    mission_claim_box,
                    "EpicPassMissionClaim",
                    surrounding_text="领取",
                    tab="mission",
                )
            )
        self.assertEqual(len(device.clicks), 1)

        task2, _, device2 = self._make_pass()
        with (
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(task2, "_ocr_lines", return_value=[("900天空石 升级", mission_claim_box)]),
        ):
            self.assertFalse(
                task2._safe_click_area(
                    mission_claim_box,
                    "EpicPassMissionClaim",
                    surrounding_text="领取",
                    tab="mission",
                )
            )
        self.assertEqual(device2.clicks, [])

    def test_reward_tab_waits_for_mission_markers_to_clear_before_scanning_free_row(self):
        task, _, device = self._make_pass()
        sleeps: list[float] = []
        device.sleep = lambda sec: sleeps.append(sec)

        # Frame 1 still shows residual mission-tab markers ("前往" / "【每周】");
        # Frame 2 shows Rewards tab cleanly.
        checks = {"count": 0}

        def fake_ocr_lines(area, name):
            if name == "EpicPassRewardTabCheck":
                checks["count"] += 1
                if checks["count"] == 1:
                    return [("【每周】挑战", (300, 220, 480, 250)), ("前往", (810, 520, 860, 555))]
                return [("免费奖励", (340, 310, 420, 340))]
            return []

        with (
            patch.object(task, "_ocr_lines", side_effect=fake_ocr_lines),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
        ):
            self.assertTrue(task._wait_for_reward_tab_ready())

        self.assertEqual(checks["count"], 2)
        self.assertGreaterEqual(len(sleeps), 2)
        self.assertGreaterEqual(sleeps[0], 0.8)
        self.assertLessEqual(sleeps[0], 1.2)

    def test_return_to_lobby_throttles_back_clicks_to_1_5s_preventing_double_tap_on_avatar(self):
        self.assertEqual(EpicPass.RETURN_TO_LOBBY_BACK_INTERVAL_SECONDS, 1.5)
        task, _, device = self._make_pass()
        clock = {"now": 200.0}
        state = {"in_main": False, "frames": 0}

        def on_screenshot(_dev):
            state["frames"] += 1
            # Simulate real-device 0.29s screenshot cadence:
            # frame 1: t=200.29s (still transitioning, must NOT double-click BACK!)
            # frame 2: t=200.58s (lobby now visible -> exit with only 1 BACK click!)
            if state["frames"] == 1:
                clock["now"] = 200.29
            elif state["frames"] >= 2:
                clock["now"] = 200.58
                state["in_main"] = True

        device.on_screenshot = on_screenshot

        with (
            patch("module.base.timer.time", side_effect=lambda: clock["now"]),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(BACK, "match_template_color", return_value=True),
            patch.object(task, "is_in_main", side_effect=lambda interval=0: state["in_main"]),
        ):
            self.assertTrue(task._return_to_lobby())

        # Only 1 BACK click issued; 0.29s frame was throttled so avatar at (37, 26) is never tapped.
        self.assertEqual([c[0] for c in device.clicks], [BACK.name])

        # And when staying off-main past 1.5s, a second BACK click IS allowed.
        task2, _, device2 = self._make_pass()
        clock2 = {"now": 300.0}
        state2 = {"in_main": False, "frames": 0}

        def on_screenshot2(_dev):
            state2["frames"] += 1
            if state2["frames"] == 1:
                clock2["now"] = 300.29
            elif state2["frames"] == 2:
                clock2["now"] = 301.60
            elif state2["frames"] >= 3:
                state2["in_main"] = True

        device2.on_screenshot = on_screenshot2
        with (
            patch("module.base.timer.time", side_effect=lambda: clock2["now"]),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(BACK, "match_template_color", return_value=True),
            patch.object(task2, "is_in_main", side_effect=lambda interval=0: state2["in_main"]),
        ):
            self.assertTrue(task2._return_to_lobby())

        self.assertEqual([c[0] for c in device2.clicks], [BACK.name, BACK.name])


if __name__ == "__main__":
    unittest.main()

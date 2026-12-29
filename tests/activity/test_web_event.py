"""Offline unit tests for PR-6 generic Web Event zero-spend energy claimer."""

from __future__ import annotations

import ast
import json
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import numpy as np

from module.config.config_updater import ConfigUpdater
from module.exception import RequestHumanTakeover
from tasks.activity.common_activity import CommonActivityBatch
from tasks.activity.limited_activity import LimitedActivityEntry
from tasks.activity.web_event import (
    DEFAULT_CONTENT_ROI,
    MAX_CLICKS_PER_RUN,
    MAX_SCROLLS_PER_TAB,
    MAX_TABS_PER_RUN,
    WebEventEnergy,
    classify_web_event_sidebar_tabs,
    find_safe_web_event_claim_buttons,
    is_web_event_checked_today,
    mark_web_event_checked_today,
)
from tasks.base.assets.assets_base_page import BACK, MAIN_GOTO_COMMON_ACTIVITY
from tasks.base.assets.assets_base_popup import (
    POPUP_CANCEL,
    POPUP_CONFIRM,
    TOUCH_TO_CLOSE,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
REAL_07_ACTIVITY_JSON = Path(
    "C:/Users/weico/AppData/Roaming/orca/chat-scratch/"
    "edc0d942022754f902d578c7f0cb4146/pr0_captures/07_activity.json"
)

# Exact snapshot of 07_activity.json OCR entries so CI works even without local scratch dir.
FIXTURE_07_ACTIVITY_OCR = [
    {"text": "活动", "cx": 94, "cy": 34, "bbox": [65, 16, 123, 52]},
    {"text": "①剩余1天21小时45分", "cx": 1137, "cy": 42, "bbox": [1024, 29, 1251, 56]},
    {"text": "助继承者重启冒险", "cx": 116, "cy": 105, "bbox": [24, 92, 208, 119]},
    {"text": "灰焖的默示", "cx": 63, "cy": 190, "bbox": [16, 179, 111, 201]},
    {"text": "倪尔", "cx": 49, "cy": 250, "bbox": [24, 235, 75, 265]},
    {"text": "赛姬的启示", "cx": 82, "cy": 321, "bbox": [24, 308, 141, 335]},
    {"text": "特别活动", "cx": 55, "cy": 405, "bbox": [17, 393, 93, 417]},
    {"text": "共度温暖冬日", "cx": 94, "cy": 465, "bbox": [25, 452, 163, 479]},
    {"text": "倪尔的礼物兑换所", "cx": 116, "cy": 537, "bbox": [25, 524, 207, 551]},
    {"text": "史诗之路", "cx": 71, "cy": 610, "bbox": [24, 596, 119, 624]},
    {"text": "前往礼物兑换所", "cx": 1110, "cy": 641, "bbox": [1040, 628, 1180, 655]},
    {"text": "完成记录", "cx": 70, "cy": 681, "bbox": [21, 664, 120, 699]},
]


class _FakeConfig:
    def __init__(
        self,
        *,
        package: str = "com.stove.epic7.google",
        update: str = "18:00",
        game_lang: str = "cn",
        get_web_event_energy: bool = True,
    ):
        self.Emulator_PackageName = package
        self.Emulator_GameLanguage = game_lang
        self.Scheduler_ServerUpdate = update
        self.LimitedActivity_Scheduler_ServerUpdate = update
        self.LimitedActivity_GetWebEventEnergy = get_web_event_energy
        self.LimitedActivity_GetEpicPassFreeReward = False
        self._store: dict[str, object] = {}
        self.delayed_tasks: list[str] = []

    def bind(self, task: str):
        self._bound = task

    def cross_get(self, path: str, default=None):
        return self._store.get(path, default)

    def cross_set(self, path: str, value):
        self._store[path] = value

    def task_delay(self, **kwargs):
        self.delayed_tasks.append(str(kwargs.get("task", "")))


class _FakeDevice:
    def __init__(self, *, package: str = "com.stove.epic7.google"):
        self.package = package
        self.current_package = package
        self.image = np.zeros((720, 1280, 3), dtype=np.uint8)
        self.clicks: list[tuple[str, tuple[int, int, int, int]]] = []
        self.swipes: list[tuple[tuple[int, int], tuple[int, int]]] = []
        self.adb_commands: list[list[str]] = []
        self.screenshots = 0
        self.on_click = None
        self.on_adb_shell = None

    def click(self, button):
        name = getattr(button, "name", str(button))
        area = getattr(button, "area", (0, 0, 0, 0))
        self.clicks.append((name, area))
        if self.on_click is not None:
            self.on_click(name, area)

    def swipe(self, start, end, duration=(0.3, 0.4)):
        self.swipes.append((tuple(start), tuple(end)))

    def screenshot(self):
        self.screenshots += 1
        return self.image

    def sleep(self, seconds: float):
        pass

    def app_current(self) -> str:
        return self.current_package

    def adb_shell(self, cmd, **kwargs):
        self.adb_commands.append(list(cmd))
        if self.on_adb_shell is not None:
            self.on_adb_shell(cmd)
        return ""


class WebEventPureLayerTests(unittest.TestCase):
    def test_07_activity_fixture_excludes_managed_and_blacklisted_tabs(self):
        ocr_rows = list(FIXTURE_07_ACTIVITY_OCR)
        if REAL_07_ACTIVITY_JSON.exists():
            data = json.loads(REAL_07_ACTIVITY_JSON.read_text(encoding="utf-8"))
            ocr_rows = data["ocr"]
        ocr_rows = list(ocr_rows) + [
            {"text": "公告", "cx": 60, "cy": 700, "bbox": [24, 690, 96, 712]},
        ]
        tabs = classify_web_event_sidebar_tabs(ocr_rows)
        self.assertEqual(tabs, [])

    def test_new_web_event_tab_below_special_event_selected_and_capped(self):
        rows = list(FIXTURE_07_ACTIVITY_OCR) + [
            {"text": "春日行动力补给", "cx": 100, "cy": 430, "bbox": [24, 420, 176, 444]},
            {"text": "网页商店特惠", "cx": 100, "cy": 485, "bbox": [24, 475, 176, 498]},
            {"text": "问卷调查", "cx": 100, "cy": 505, "bbox": [24, 499, 176, 520]},
            {"text": "星辰签到领体力", "cx": 100, "cy": 570, "bbox": [24, 560, 180, 585]},
            {"text": "周末探险活动", "cx": 100, "cy": 635, "bbox": [24, 626, 176, 650]},
            {"text": "第四个活动被截断", "cx": 100, "cy": 702, "bbox": [24, 695, 190, 715]},
        ]
        tabs = classify_web_event_sidebar_tabs(rows)
        self.assertEqual(len(tabs), MAX_TABS_PER_RUN)
        self.assertEqual(
            [t.text for t in tabs],
            ["春日行动力补给", "星辰签到领体力", "周末探险活动"],
        )

    def test_claim_buttons_blacklist_same_row_states_and_roi(self):
        ocr_results = [
            # Valid safe buttons inside content ROI
            ("每日行动力50点", (360, 200, 600, 232)),
            ("领取", (1020, 200, 1140, 232)),
            ("签到", (1020, 290, 1140, 322)),
            # Rejected: already claimed / in progress
            ("已领取", (1020, 360, 1140, 392)),
            ("进行中", (1020, 410, 1140, 442)),
            ("claimed", (1020, 455, 1140, 480)),
            # Rejected: outside content ROI (left sidebar / top bar)
            ("领取", (80, 200, 160, 232)),
            ("领取", (600, 18, 680, 50)),
            # Rejected: same-row blacklist context (|dy| <= 48px)
            ("前往充值领取额外奖励", (360, 510, 680, 540)),
            ("领取", (1020, 515, 1140, 545)),
            ("购买天空石礼包", (360, 575, 620, 600)),
            ("领取奖励", (1020, 580, 1140, 608)),
            ("STOVE 公告与外部浏览器跳转", (360, 635, 720, 660)),
            ("获取", (1020, 638, 1140, 665)),
            ("前往礼物兑换所", (360, 680, 620, 700)),
            ("claim", (1020, 682, 1140, 702)),
        ]
        buttons = find_safe_web_event_claim_buttons(
            ocr_results, content_roi=DEFAULT_CONTENT_ROI
        )
        self.assertEqual([b.text for b in buttons], ["领取", "签到"])

    def test_web_event_module_forbids_confirm_ui_goto_and_ui_additional(self):
        source = (REPO_ROOT / "tasks/activity/web_event.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        called_names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Attribute):
                    called_names.add(node.func.attr)
                elif isinstance(node.func, ast.Name):
                    called_names.add(node.func.id)
        for forbidden in ("handle_popup_confirm", "ui_goto", "ui_additional"):
            self.assertNotIn(forbidden, called_names)


class WebEventStateMachineTests(unittest.TestCase):
    def _make_worker(self, *, update: str = "18:00", enabled: bool = True):
        config = _FakeConfig(update=update, get_web_event_energy=enabled)
        device = _FakeDevice(package=config.Emulator_PackageName)
        worker = WebEventEnergy(config=config, device=device, task="LimitedActivity")
        return worker, config, device

    def test_multi_claim_buttons_early_exit_and_writes_daily_receipt(self):
        worker, config, device = self._make_worker()
        now = datetime(2026, 12, 29, 19, 30, 0)
        state = {"claimed": 0, "in_main": False, "reward_popup": False}

        def on_click(name, area):
            if name == "WebEventClaimButton":
                state["claimed"] += 1
                state["reward_popup"] = True
            elif name == "WebEventRewardAck":
                state["reward_popup"] = False
            elif name == BACK.name:
                state["in_main"] = True

        device.on_click = on_click

        sidebar_rows = [
            ("特别活动", (17, 393, 93, 417)),
            ("春日行动力补给", (24, 452, 180, 479)),
        ]

        def fake_ocr_area(area, name):
            if name == "WebEventWebViewPopupCheck":
                if state["reward_popup"]:
                    return [
                        ("奖励已发放至邮箱", (480, 300, 760, 336)),
                        ("确认", (580, 440, 680, 480)),
                    ]
                return []
            # Content area: 2 claim buttons that flip to 已领取 sequentially
            rows = [("每日行动力补给", (360, 200, 560, 232))]
            rows.append(
                ("已领取" if state["claimed"] >= 1 else "领取", (1020, 200, 1140, 232))
            )
            rows.append(
                ("已领取" if state["claimed"] >= 2 else "领取体力", (1020, 320, 1140, 352))
            )
            return rows

        with (
            patch.object(worker, "ui_page_appear", return_value=True),
            patch.object(worker, "is_in_main", side_effect=lambda interval=0: state["in_main"]),
            patch.object(worker, "_ocr_sidebar_rows", return_value=sidebar_rows),
            patch.object(worker, "_ocr_area_items", side_effect=fake_ocr_area),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(BACK, "match_template_color", return_value=True),
            patch.object(worker, "handle_popup_confirm") as confirm_mock,
        ):
            self.assertTrue(worker.run_claim(already_on_activity_page=True, now=now))

        self.assertEqual(state["claimed"], 2)
        self.assertTrue(state["in_main"])
        # Static content causes early exit after 1 scroll check (<= MAX_SCROLLS_PER_TAB).
        self.assertEqual(len(device.swipes), 1)
        self.assertTrue(is_web_event_checked_today(config, now=now))
        confirm_mock.assert_not_called()

    def test_spend_popup_cancels_via_popup_cancel_only_without_receipt(self):
        worker, config, device = self._make_worker()
        now = datetime(2026, 12, 29, 19, 30, 0)
        state = {"popup_cancel": False, "in_main": False}

        def on_click(name, area):
            if name == "WebEventClaimButton":
                state["popup_cancel"] = True
            elif name == POPUP_CANCEL.name:
                state["popup_cancel"] = False
            elif name == BACK.name:
                state["in_main"] = True

        device.on_click = on_click
        sidebar_rows = [
            ("特别活动", (17, 393, 93, 417)),
            ("春日行动力补给", (24, 452, 180, 479)),
        ]

        def fake_ocr_area(area, name):
            if name.startswith("WebEventPopup"):
                return [("购买天空石礼包", (460, 260, 760, 300))] if state["popup_cancel"] else []
            return [("领取", (1020, 200, 1140, 232))]

        with (
            patch.object(worker, "ui_page_appear", return_value=True),
            patch.object(worker, "is_in_main", side_effect=lambda interval=0: state["in_main"]),
            patch.object(worker, "_ocr_sidebar_rows", return_value=sidebar_rows),
            patch.object(worker, "_ocr_area_items", side_effect=fake_ocr_area),
            patch.object(
                POPUP_CANCEL,
                "match_template_color",
                side_effect=lambda img: state["popup_cancel"],
            ),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(BACK, "match_template_color", return_value=True),
            patch.object(worker, "handle_popup_confirm") as confirm_mock,
        ):
            self.assertFalse(worker.run_claim(already_on_activity_page=True, now=now))

        click_names = [name for name, _ in device.clicks]
        self.assertIn(POPUP_CANCEL.name, click_names)
        self.assertNotIn(POPUP_CONFIRM.name, click_names)
        self.assertFalse(is_web_event_checked_today(config, now=now))
        confirm_mock.assert_not_called()

    def test_undismissable_popup_confirm_raises_human_takeover(self):
        worker, config, device = self._make_worker()
        now = datetime(2026, 12, 29, 19, 30, 0)
        state = {"popup_confirm": False}

        def on_click(name, area):
            if name == "WebEventClaimButton":
                state["popup_confirm"] = True

        device.on_click = on_click
        sidebar_rows = [
            ("特别活动", (17, 393, 93, 417)),
            ("春日行动力补给", (24, 452, 180, 479)),
        ]

        def fake_ocr_area(area, name):
            if name.startswith("WebEventPopup"):
                return [("是否消耗100天空石购买", (450, 280, 820, 320))]
            return [("领取", (1020, 200, 1140, 232))]

        with (
            patch.object(worker, "ui_page_appear", return_value=True),
            patch.object(worker, "_ocr_sidebar_rows", return_value=sidebar_rows),
            patch.object(worker, "_ocr_area_items", side_effect=fake_ocr_area),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(
                POPUP_CONFIRM,
                "match_template_color",
                side_effect=lambda img: state["popup_confirm"],
            ),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(worker, "handle_popup_confirm") as confirm_mock,
            self.assertRaises(RequestHumanTakeover),
        ):
            worker.run_claim(already_on_activity_page=True, now=now)

        click_names = [name for name, _ in device.clicks]
        self.assertNotIn(POPUP_CONFIRM.name, click_names)
        self.assertFalse(is_web_event_checked_today(config, now=now))
        confirm_mock.assert_not_called()

    def test_external_chrome_escape_recovers_and_aborts_without_receipt(self):
        worker, config, device = self._make_worker()
        now = datetime(2026, 12, 29, 19, 30, 0)
        state = {"in_main": False}

        def on_click(name, area):
            if name == "WebEventClaimButton":
                device.current_package = "com.android.chrome"
            elif name == BACK.name:
                state["in_main"] = True

        def on_adb(cmd):
            if cmd == ["input", "keyevent", "4"]:
                device.current_package = config.Emulator_PackageName

        device.on_click = on_click
        device.on_adb_shell = on_adb
        sidebar_rows = [
            ("特别活动", (17, 393, 93, 417)),
            ("春日行动力补给", (24, 452, 180, 479)),
        ]

        with (
            patch.object(worker, "ui_page_appear", return_value=True),
            patch.object(worker, "is_in_main", side_effect=lambda interval=0: state["in_main"]),
            patch.object(worker, "_ocr_sidebar_rows", return_value=sidebar_rows),
            patch.object(
                worker,
                "_ocr_area_items",
                return_value=[("领取", (1020, 200, 1140, 232))],
            ),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(BACK, "match_template_color", return_value=True),
        ):
            self.assertFalse(worker.run_claim(already_on_activity_page=True, now=now))

        self.assertEqual(device.adb_commands, [["input", "keyevent", "4"]])
        self.assertFalse(is_web_event_checked_today(config, now=now))

    def test_external_chrome_escape_unrecoverable_raises_human_takeover(self):
        worker, config, device = self._make_worker()
        now = datetime(2026, 12, 29, 19, 30, 0)

        def on_click(name, area):
            if name == "WebEventClaimButton":
                device.current_package = "com.android.chrome"

        device.on_click = on_click
        sidebar_rows = [
            ("特别活动", (17, 393, 93, 417)),
            ("春日行动力补给", (24, 452, 180, 479)),
        ]

        with (
            patch.object(worker, "ui_page_appear", return_value=True),
            patch.object(worker, "_ocr_sidebar_rows", return_value=sidebar_rows),
            patch.object(
                worker,
                "_ocr_area_items",
                return_value=[("领取", (1020, 200, 1140, 232))],
            ),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            self.assertRaises(RequestHumanTakeover),
        ):
            worker.run_claim(already_on_activity_page=True, now=now)

        self.assertEqual(len(device.adb_commands), 2)
        self.assertFalse(is_web_event_checked_today(config, now=now))

    def test_click_limit_and_scroll_limit_caps(self):
        # 1) Click limit (MAX_CLICKS_PER_RUN = 8)
        worker, _config, device = self._make_worker()
        now = datetime(2026, 12, 29, 19, 30, 0)
        state = {"idx": 0, "in_main": False}

        def on_click(name, area):
            if name == "WebEventClaimButton":
                state["idx"] += 1
            elif name == BACK.name:
                state["in_main"] = True

        device.on_click = on_click
        sidebar_rows = [
            ("特别活动", (17, 393, 93, 417)),
            ("春日行动力补给", (24, 452, 180, 479)),
        ]

        def endless_buttons(area, name):
            if name == "WebEventWebViewPopupCheck":
                return []
            # Shift Y each time so stuck-button guard doesn't stop before click limit.
            y = 140 + (state["idx"] % 10) * 40
            return [("领取", (1020, y, 1140, y + 30))]

        with (
            patch.object(worker, "ui_page_appear", return_value=True),
            patch.object(worker, "is_in_main", side_effect=lambda interval=0: state["in_main"]),
            patch.object(worker, "_ocr_sidebar_rows", return_value=sidebar_rows),
            patch.object(worker, "_ocr_area_items", side_effect=endless_buttons),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(BACK, "match_template_color", return_value=True),
        ):
            self.assertTrue(worker.run_claim(already_on_activity_page=True, now=now))

        claim_clicks = [c for c in device.clicks if c[0] == "WebEventClaimButton"]
        self.assertEqual(len(claim_clicks), MAX_CLICKS_PER_RUN)

        # 2) Scroll limit (MAX_SCROLLS_PER_TAB = 2)
        worker2, _, device2 = self._make_worker()
        scroll_state = {"screen": 0, "in_main": False}
        orig_swipe = device2.swipe

        def tracked_swipe(start, end, duration=(0.3, 0.4)):
            orig_swipe(start, end, duration=duration)
            scroll_state["screen"] += 1

        device2.swipe = tracked_swipe
        device2.on_click = lambda name, area: scroll_state.__setitem__("in_main", True) if name == BACK.name else None

        def changing_screens(area, name):
            if name == "WebEventWebViewPopupCheck":
                return []
            return [(f"已领取第{scroll_state['screen']}屏", (400, 200, 650, 232))]

        with (
            patch.object(worker2, "ui_page_appear", return_value=True),
            patch.object(worker2, "is_in_main", side_effect=lambda interval=0: scroll_state["in_main"]),
            patch.object(worker2, "_ocr_sidebar_rows", return_value=sidebar_rows),
            patch.object(worker2, "_ocr_area_items", side_effect=changing_screens),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(BACK, "match_template_color", return_value=True),
        ):
            self.assertTrue(worker2.run_claim(already_on_activity_page=True, now=now))

        self.assertEqual(len(device2.swipes), MAX_SCROLLS_PER_TAB)

    def test_daily_idempotency_skip_fast_and_resets_across_18_00_cst(self):
        worker, config, device = self._make_worker(update="18:00")
        before_reset = datetime(2026, 12, 29, 17, 30, 0)
        same_day_later = datetime(2026, 12, 29, 17, 55, 0)
        after_reset = datetime(2026, 12, 29, 18, 5, 0)

        mark_web_event_checked_today(config, now=before_reset)
        self.assertTrue(is_web_event_checked_today(config, now=same_day_later))

        t0 = time.perf_counter()
        self.assertTrue(worker.run_claim(already_on_activity_page=False, now=same_day_later))
        elapsed = time.perf_counter() - t0
        self.assertLessEqual(elapsed, 0.2)
        self.assertEqual(device.clicks, [])
        self.assertEqual(device.screenshots, 0)

        # Across 18:00 CST Global reset -> eligible to run again.
        self.assertFalse(is_web_event_checked_today(config, now=after_reset))

    def test_default_disabled_zero_regression_and_entry_integration(self):
        # 1) Config schema defaults GetWebEventEnergy to False
        fresh = ConfigUpdater().config_update({})
        self.assertIs(fresh["LimitedActivity"]["LimitedActivity"]["GetWebEventEnergy"], False)

        # 2) Disabled -> LimitedActivityEntry skips when calendar has no active events
        config_off = _FakeConfig(get_web_event_energy=False)
        entry_off = LimitedActivityEntry(config=config_off, device=_FakeDevice())
        with (
            patch("tasks.activity.entry.active_activities", return_value=[]),
            patch("tasks.activity.entry.delay_next_activity_check") as delay_mock,
            patch.object(WebEventEnergy, "run_claim") as web_run_mock,
        ):
            self.assertTrue(entry_off.run())
        web_run_mock.assert_not_called()
        delay_mock.assert_called_once()

        # 3) Enabled with empty calendar -> runs WebEventEnergy(already_on_activity_page=False)
        config_on = _FakeConfig(get_web_event_energy=True)
        entry_on = LimitedActivityEntry(config=config_on, device=_FakeDevice())
        with (
            patch("tasks.activity.entry.active_activities", return_value=[]),
            patch("tasks.activity.entry.delay_next_activity_check") as delay_mock2,
            patch.object(WebEventEnergy, "run_claim", return_value=True) as web_run_mock2,
        ):
            self.assertTrue(entry_on.run())
        web_run_mock2.assert_called_once_with(already_on_activity_page=False)
        delay_mock2.assert_called_once()

        # 4) Enabled + CommonActivityBatch entered page -> reuses already_on_activity_page=True
        fake_event = type("Evt", (), {"mode": "epic_path", "event_id": "epic_path_1", "end": "2027-01-01"})()
        config_reuse = _FakeConfig(get_web_event_energy=True)
        config_reuse.LimitedActivity_GetEpicPathDailyReward = True
        device_reuse = _FakeDevice()
        entry_reuse = LimitedActivityEntry(config=config_reuse, device=device_reuse)

        def fake_batch_run(self_batch, activities):
            self_batch.entered_activity_page = True
            return True

        with (
            patch("tasks.activity.entry.active_activities", return_value=[fake_event]),
            patch("tasks.activity.entry.is_page_deferred", return_value=False),
            patch("tasks.activity.entry.is_activity_checked_in_window", return_value=False),
            patch("tasks.activity.entry.delay_next_activity_check"),
            patch.object(CommonActivityBatch, "run", fake_batch_run),
            patch.object(CommonActivityBatch, "ui_goto") as batch_goto_mock,
            patch.object(WebEventEnergy, "run_claim", return_value=True) as web_run_mock3,
        ):
            self.assertTrue(entry_reuse.run())

        web_run_mock3.assert_called_once_with(already_on_activity_page=True)
        batch_goto_mock.assert_not_called()

    def test_enter_common_activity_page_from_main_without_ui_goto(self):
        worker, config, device = self._make_worker()
        now = datetime(2026, 12, 29, 19, 30, 0)
        state = {"page": "main"}

        def on_click(name, area):
            if name == MAIN_GOTO_COMMON_ACTIVITY.name:
                state["page"] = "activity"
            elif name == BACK.name:
                state["page"] = "main"

        device.on_click = on_click
        with (
            patch.object(worker, "is_in_main", side_effect=lambda interval=0: state["page"] == "main"),
            patch.object(
                worker,
                "ui_page_appear",
                side_effect=lambda page: state["page"] == "activity",
            ),
            patch.object(MAIN_GOTO_COMMON_ACTIVITY, "match_template_color", return_value=True),
            patch.object(BACK, "match_template_color", return_value=True),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(worker, "_ocr_sidebar_rows", return_value=[("特别活动", (17, 393, 93, 417))]),
            patch.object(worker, "ui_goto") as goto_mock,
            patch.object(worker, "handle_popup_confirm") as confirm_mock,
        ):
            self.assertTrue(worker.run_claim(already_on_activity_page=False, now=now))

        self.assertEqual(state["page"], "main")
        self.assertTrue(is_web_event_checked_today(config, now=now))
        goto_mock.assert_not_called()
        confirm_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()

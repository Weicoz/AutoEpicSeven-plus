"""Offline unit tests for PR-6 generic Web Event zero-spend energy claimer."""

from __future__ import annotations

import ast
import json
import time
import unittest
from datetime import datetime, timedelta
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
    _last_reset_time,
    classify_web_event_sidebar_tabs,
    contains_forbidden_web_event_text,
    find_safe_web_event_claim_buttons,
    has_special_event_sidebar_header,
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
        self.LimitedActivity_GetEpicPathDailyReward = False
        self._store: dict[str, object] = {}
        self.delayed_tasks: list[str] = []
        self.delay_calls: list[dict[str, object]] = []

    def bind(self, task: str):
        self._bound = task

    def cross_get(self, path: str, default=None):
        return self._store.get(path, default)

    def cross_set(self, path: str, value):
        self._store[path] = value

    def task_delay(self, **kwargs):
        self.delayed_tasks.append(str(kwargs.get("task", "")))
        self.delay_calls.append(dict(kwargs))


class _FakeDevice:
    def __init__(self, *, package: str = "com.stove.epic7.google", running: bool = True):
        self.package = package
        self.current_package = package
        self.running = running
        self.image = np.zeros((720, 1280, 3), dtype=np.uint8)
        self.clicks: list[tuple[str, tuple[int, int, int, int]]] = []
        self.swipes: list[tuple[tuple[int, int], tuple[int, int]]] = []
        self.adb_commands: list[list[str]] = []
        self.screenshots = 0
        self.on_click = None
        self.on_adb_shell = None

    def app_is_running(self) -> bool:
        return self.running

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

    def test_07_activity_without_special_header_fails_closed_a6f(self):
        # P1-3 / A6f: removing '特别活动' header must NOT fall back to side-story tabs.
        rows = [
            row
            for row in FIXTURE_07_ACTIVITY_OCR
            if row["text"] != "特别活动"
        ]
        self.assertFalse(has_special_event_sidebar_header(rows))
        self.assertEqual(classify_web_event_sidebar_tabs(rows), [])

        # Managed dedicated-worker activities below '特别活动' are also excluded.
        managed_rows = [
            {"text": "特别活动", "bbox": [17, 393, 93, 417]},
            {"text": "铁匠阿蒂娜养成记", "bbox": [24, 430, 190, 456]},
            {"text": "史诗通行券", "bbox": [24, 470, 160, 496]},
            {"text": "阿莲西雅事件手册", "bbox": [24, 510, 190, 536]},
            {"text": "胡奇商店", "bbox": [24, 550, 140, 576]},
        ]
        self.assertTrue(has_special_event_sidebar_header(managed_rows))
        self.assertEqual(classify_web_event_sidebar_tabs(managed_rows), [])

    def test_claim_buttons_e7_energy_task_allowed_and_blacklist_vertical_card_blocked_p1_2(self):
        # P1-2 / A6a, A6b, A6c, A6d:
        # - Real E7 daily energy spend task (with '商店消费除外') must be allowed.
        # - Same-row '礼物兑换所' / '支付 ¥68 特惠' / '68元' / currency / social links blocked.
        # - Vertical card (dy=65px above button) with '购买天空石礼包' must be blocked.
        ocr_results = [
            # A6d: Real 07_activity.json daily stamina task -> MUST BE ALLOWED
            ("-消耗折合200点的行动力/光谱核心", (345, 437, 660, 460)),
            ("（商店消费除外）（200/200）", (360, 460, 609, 483)),
            ("领取", (1020, 444, 1140, 476)),
            # A6a: Same-row '礼物兑换所' (no '前往') -> BLOCKED
            ("礼物兑换所", (360, 530, 560, 558)),
            ("领取", (1020, 532, 1140, 562)),
            # A6b: Same-row '支付 ¥68 特惠' -> BLOCKED
            ("支付 ¥68 特惠", (360, 610, 580, 638)),
            ("领取", (1020, 612, 1140, 642)),
            # A6c: Vertical card header 65px above button -> BLOCKED
            ("购买天空石礼包", (960, 200, 1180, 230)),
            ("领取", (1020, 265, 1140, 295)),
            # Independent safe button far horizontally from vertical card -> ALLOWED
            ("每日报到领体力", (360, 265, 560, 295)),
            ("签到", (600, 265, 700, 295)),
        ]
        buttons = find_safe_web_event_claim_buttons(
            ocr_results, content_roi=DEFAULT_CONTENT_ROI
        )
        self.assertEqual(
            [(b.text, b.box) for b in buttons],
            [
                ("签到", (600, 265, 700, 295)),
                ("领取", (1020, 444, 1140, 476)),
            ],
        )

        # Direct blacklist assertions for newly covered terms & safe energy exemption
        self.assertFalse(
            contains_forbidden_web_event_text(
                "-消耗折合200点的行动力/光谱核心（商店消费除外）（200/200）"
            )
        )
        for dangerous in (
            "礼物兑换所",
            "前往礼物兑换所",
            "支付 ¥68 特惠",
            "限时折扣 68元",
            "消耗100天空石",
            "花费50000金币",
            "神秘书签礼包",
            "diamond pack bundle",
            "spend 100 skystone",
            "https://page.onstove.com/epicseven",
            "join discord community",
            "line.me/ti/p/abc",
        ):
            self.assertTrue(
                contains_forbidden_web_event_text(dangerous),
                msg=f"Expected blacklist hit for {dangerous!r}",
            )
        # Non-price character '元' (e.g. '次元') must not false-positive.
        self.assertFalse(contains_forbidden_web_event_text("次元行动力补给"))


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

    def test_return_to_lobby_failure_raises_human_takeover_without_receipt_a2a(self):
        # P0-1 / A2a: _return_to_lobby() returning False MUST raise RequestHumanTakeover
        # and MUST NOT write today's completion receipt or call _return_to_lobby() twice.
        worker, config, _device = self._make_worker()
        now = datetime(2026, 12, 29, 19, 30, 0)

        with (
            patch.object(worker, "ui_page_appear", return_value=True),
            patch.object(worker, "_ocr_sidebar_rows", return_value=[("特别活动", (17, 393, 93, 417))]),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(worker, "_return_to_lobby", return_value=False) as return_mock,
            self.assertRaises(RequestHumanTakeover),
        ):
            worker.run_claim(already_on_activity_page=True, now=now)

        return_mock.assert_called_once()
        self.assertFalse(is_web_event_checked_today(config, now=now))

    def test_reused_page_first_frame_block_returns_to_lobby_or_raises_a2b(self):
        # P0-1 / A2b: already_on_activity_page=True blocked on first frame must still
        # call _return_to_lobby(), and raise RequestHumanTakeover if lobby return fails.
        worker, config, _device = self._make_worker()
        now = datetime(2026, 12, 29, 19, 30, 0)

        with (
            patch.object(worker, "_guard_popups", return_value="blocked"),
            patch.object(worker, "_return_to_lobby", return_value=True) as return_ok,
        ):
            self.assertFalse(worker.run_claim(already_on_activity_page=True, now=now))
        return_ok.assert_called_once()
        self.assertFalse(is_web_event_checked_today(config, now=now))

        worker2, config2, _device2 = self._make_worker()
        with (
            patch.object(worker2, "_guard_popups", return_value="blocked"),
            patch.object(worker2, "_return_to_lobby", return_value=False) as return_fail,
            self.assertRaises(RequestHumanTakeover),
        ):
            worker2.run_claim(already_on_activity_page=True, now=now)
        return_fail.assert_called_once()
        self.assertFalse(is_web_event_checked_today(config2, now=now))

    def test_webview_spend_popup_without_cancel_button_raises_human_takeover_a1(self):
        # P0-2 / A1: WebView spend confirmation popup without OCR cancel label MUST raise.
        worker, _config, device = self._make_worker()
        popup_ocr = [
            ("是否消耗100天空石购买超值礼包", (400, 260, 860, 310)),
            ("确认购买", (580, 440, 720, 480)),
        ]
        with (
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(worker, "_ocr_area_items", return_value=popup_ocr),
            self.assertRaises(RequestHumanTakeover),
        ):
            worker._guard_popups(check_webview_popup=True)

        self.assertEqual(device.clicks, [])

    def test_dismiss_popup_external_back_still_verifies_popup_vanished_a3(self):
        # P0-2 / A3: external escape + BACK recovery during cancel MUST NOT skip
        # re-screenshotting and verifying popup disappearance.
        worker, config, device = self._make_worker()
        ocr_verify_calls = 0

        def on_click(name, area):
            if name == POPUP_CANCEL.name:
                device.current_package = "com.android.chrome"

        def on_adb(cmd):
            if cmd == ["input", "keyevent", "4"]:
                device.current_package = config.Emulator_PackageName

        def fake_ocr(area, name):
            nonlocal ocr_verify_calls
            if name == "WebEventPopupVerify":
                ocr_verify_calls += 1
            return [("购买天空石礼包", (460, 260, 760, 300))]

        device.on_click = on_click
        device.on_adb_shell = on_adb
        with (
            patch.object(POPUP_CANCEL, "match_template_color", return_value=True),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=True),
            patch.object(worker, "_ocr_area_items", side_effect=fake_ocr),
            self.assertRaises(RequestHumanTakeover),
        ):
            worker._dismiss_forbidden_popup_or_raise(reason="popup_cancel_visible")

        self.assertEqual(ocr_verify_calls, worker.POPUP_CANCEL_MAX_CLICKS)
        self.assertNotIn(POPUP_CONFIRM.name, [name for name, _ in device.clicks])

    def test_spend_popup_with_reward_phrase_and_return_never_clicks_confirm_a4(self):
        # P0-3 / A4: POPUP_CONFIRM with '支付 ¥68 立即获得奖励' + '返回'/'确认' must NEVER click POPUP_CONFIRM.
        worker, _config, device = self._make_worker()
        state = {"open": True}

        def on_click(name, area):
            if name == "WebEventPopupCancelOcr":
                state["open"] = False

        def fake_ocr(area, name):
            if not state["open"]:
                return []
            return [
                ("支付 ¥68 立即获得奖励", (420, 260, 820, 310)),
                ("返回", (430, 440, 540, 480)),
                ("确认", (700, 440, 810, 480)),
            ]

        device.on_click = on_click
        with (
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(
                POPUP_CONFIRM,
                "match_template_color",
                side_effect=lambda img: state["open"],
            ),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(worker, "_ocr_area_items", side_effect=fake_ocr),
        ):
            result = worker._guard_popups(check_webview_popup=True, expect_reward_ack=True)

        self.assertEqual(result, "blocked")
        click_names = [name for name, _ in device.clicks]
        self.assertNotIn(POPUP_CONFIRM.name, click_names)
        self.assertIn("WebEventPopupCancelOcr", click_names)

    def test_body_text_mailbox_notice_does_not_loop_reward_ack_a6g(self):
        # P0-3 / A6g: body text containing '活动奖励发放至邮箱' + '确认' without a claim click
        # must NEVER trigger WebEventRewardAck or loop endlessly.
        worker, config, device = self._make_worker()
        now = datetime(2026, 12, 29, 19, 30, 0)
        state = {"in_main": False}
        device.on_click = (
            lambda name, area: state.__setitem__("in_main", True)
            if name == BACK.name
            else None
        )
        sidebar_rows = [
            ("特别活动", (17, 393, 93, 417)),
            ("春日行动力补给", (24, 452, 180, 479)),
        ]
        body_rows = [
            ("活动奖励发放至邮箱，请在7日内查收", (380, 260, 860, 300)),
            ("确认", (580, 440, 680, 480)),
        ]

        with (
            patch.object(worker, "ui_page_appear", return_value=True),
            patch.object(worker, "is_in_main", side_effect=lambda interval=0: state["in_main"]),
            patch.object(worker, "_ocr_sidebar_rows", return_value=sidebar_rows),
            patch.object(worker, "_ocr_area_items", return_value=body_rows),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(BACK, "match_template_color", return_value=True),
        ):
            self.assertTrue(worker.run_claim(already_on_activity_page=True, now=now))

        ack_clicks = [c for c in device.clicks if c[0] == "WebEventRewardAck"]
        self.assertEqual(ack_clicks, [])
        self.assertTrue(is_web_event_checked_today(config, now=now))

    def test_app_current_oserror_and_missing_fail_closed_p1_1(self):
        # P1-1 / A5a: OSError from app_current() must be caught and bounded-BACK -> RequestHumanTakeover.
        worker, _config, device = self._make_worker()
        with (
            patch.object(device, "app_current", side_effect=OSError("Couldn't get focused app")),
            self.assertRaises(RequestHumanTakeover),
        ):
            worker._check_foreground_package()
        self.assertEqual(len(device.adb_commands), worker.EXTERNAL_BACK_MAX_ATTEMPTS)

        # Transient OSError recovered after 1 BACK -> returns False (abort without receipt).
        worker2, config2, device2 = self._make_worker()
        calls = {"n": 0}

        def flaky_app_current():
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("Couldn't get focused app")
            return config2.Emulator_PackageName

        with patch.object(device2, "app_current", side_effect=flaky_app_current):
            self.assertFalse(worker2._check_foreground_package())
        self.assertEqual(device2.adb_commands, [["input", "keyevent", "4"]])

        # P1-1 / A5b: Missing/non-callable app_current MUST NOT fail-open (raises RequestHumanTakeover).
        worker3, _config3, device3 = self._make_worker()
        device3.app_current = None  # type: ignore[assignment]
        with self.assertRaises(RequestHumanTakeover):
            worker3._check_foreground_package()

    def test_sidebar_missing_special_header_scrolls_bounded_then_aborts_p1_3(self):
        # P1-3: if '特别活动' header is absent even after bounded sidebar scrolls,
        # abort fail-closed without clicking side-story tabs or writing receipt.
        worker, config, device = self._make_worker()
        now = datetime(2026, 12, 29, 19, 30, 0)
        state = {"in_main": False}
        device.on_click = (
            lambda name, area: state.__setitem__("in_main", True)
            if name == BACK.name
            else None
        )
        rows_without_header = [
            row for row in FIXTURE_07_ACTIVITY_OCR if row["text"] != "特别活动"
        ]

        with (
            patch.object(worker, "ui_page_appear", return_value=True),
            patch.object(worker, "is_in_main", side_effect=lambda interval=0: state["in_main"]),
            patch.object(worker, "_ocr_sidebar_rows", return_value=rows_without_header),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(BACK, "match_template_color", return_value=True),
        ):
            self.assertFalse(worker.run_claim(already_on_activity_page=True, now=now))

        tab_clicks = [c for c in device.clicks if c[0] == "WebEventTab"]
        self.assertEqual(tab_clicks, [])
        self.assertEqual(
            len(device.swipes),
            worker.MAX_SIDEBAR_HEADER_SCROLL_UP + worker.MAX_SIDEBAR_HEADER_SCROLL_DOWN,
        )
        self.assertTrue(state["in_main"])
        self.assertFalse(is_web_event_checked_today(config, now=now))

    def test_empty_calendar_starts_game_via_login_when_not_running_p1_3(self):
        # P1-3: already_on_activity_page=False launches game via Login.app_start() if not running.
        worker, config, device = self._make_worker()
        now = datetime(2026, 12, 29, 19, 30, 0)
        device.running = False
        device.current_package = "com.android.launcher3"
        state = {"page": "desktop", "app_started": False}

        def fake_app_start(self_login):
            state["app_started"] = True
            device.running = True
            device.current_package = config.Emulator_PackageName
            state["page"] = "main"

        def on_click(name, area):
            if name == MAIN_GOTO_COMMON_ACTIVITY.name:
                state["page"] = "activity"
            elif name == BACK.name:
                state["page"] = "main"

        device.on_click = on_click
        with (
            patch("tasks.login.login.Login.app_start", fake_app_start),
            patch.object(worker, "is_in_main", side_effect=lambda interval=0: state["page"] == "main"),
            patch.object(worker, "ui_page_appear", side_effect=lambda page: state["page"] == "activity"),
            patch.object(MAIN_GOTO_COMMON_ACTIVITY, "match_template_color", return_value=True),
            patch.object(BACK, "match_template_color", return_value=True),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(worker, "_ocr_sidebar_rows", return_value=[("特别活动", (17, 393, 93, 417))]),
        ):
            self.assertTrue(worker.run_claim(already_on_activity_page=False, now=now))

        self.assertTrue(state["app_started"])
        self.assertEqual(state["page"], "main")
        self.assertTrue(is_web_event_checked_today(config, now=now))

    def test_entry_failure_delays_task_and_reset_time_aligns_offset_p2_2(self):
        # P2-2 (1): LimitedActivityEntry calls config.task_delay(success=False) when run_claim fails.
        config_fail = _FakeConfig(get_web_event_energy=True)
        entry_fail = LimitedActivityEntry(config=config_fail, device=_FakeDevice())
        with (
            patch("tasks.activity.entry.active_activities", return_value=[]),
            patch.object(WebEventEnergy, "run_claim", return_value=False),
        ):
            self.assertFalse(entry_fail.run())
        self.assertIn({"success": False}, config_fail.delay_calls)

        # P2-2 (2): _last_reset_time applies server_time_offset() and matches exact boundary
        # semantics identically for explicit `now` and `now is None`.
        cfg = _FakeConfig(update="18:00")
        fixed_now = datetime(2026, 12, 29, 18, 0, 0)
        with patch("tasks.activity.web_event.server_time_offset", return_value=timedelta(hours=1)):
            # Trigger 18:00 + 1h offset = 19:00 local; at 18:00 local, last reset was yesterday 19:00.
            self.assertEqual(
                _last_reset_time(cfg, now=fixed_now),
                datetime(2026, 12, 28, 19, 0, 0),
            )
        with patch("tasks.activity.web_event.server_time_offset", return_value=timedelta(0)):
            # At exact 18:00:00 reset instant, get_server_last_update semantics yield yesterday 18:00.
            self.assertEqual(
                _last_reset_time(cfg, now=fixed_now),
                datetime(2026, 12, 28, 18, 0, 0),
            )
            # 1 second past 18:00:00 -> today 18:00.
            self.assertEqual(
                _last_reset_time(cfg, now=datetime(2026, 12, 29, 18, 0, 1)),
                datetime(2026, 12, 29, 18, 0, 0),
            )

    def test_normal_page_with_goto_and_exchange_claims_energy_without_false_positive_b1(self):
        # R2-P1-1 / B1: normal WebView page containing an unfinished task '前往' button,
        # an inline '兑换' button, and a completed E7 energy task '领取' button MUST NOT
        # trigger RequestHumanTakeover; '前往'/'兑换' are skipped and '领取' is claimed.
        worker, config, device = self._make_worker()
        now = datetime(2026, 12, 29, 19, 30, 0)
        state = {"claimed": False, "in_main": False}

        def on_click(name, area):
            if name == "WebEventClaimButton":
                state["claimed"] = True
            elif name == BACK.name:
                state["in_main"] = True

        device.on_click = on_click
        sidebar_rows = [
            ("特别活动", (17, 393, 93, 417)),
            ("春日行动力补给", (24, 452, 180, 479)),
        ]

        def fake_ocr(area, name):
            rows = [
                ("在骑士团签到1次(0/1)", (348, 336, 557, 363)),
                ("前往", (850, 336, 950, 363)),
                ("积分兑换", (348, 520, 500, 548)),
                ("兑换", (850, 520, 950, 548)),
                ("-消耗折合200点的行动力/光谱核心", (345, 437, 660, 460)),
                ("（商店消费除外）（200/200）", (360, 460, 609, 483)),
                (
                    "已领取" if state["claimed"] else "领取",
                    (850, 444, 950, 476),
                ),
            ]
            return rows

        with (
            patch.object(worker, "ui_page_appear", return_value=True),
            patch.object(worker, "is_in_main", side_effect=lambda interval=0: state["in_main"]),
            patch.object(worker, "_ocr_sidebar_rows", return_value=sidebar_rows),
            patch.object(worker, "_ocr_area_items", side_effect=fake_ocr),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(BACK, "match_template_color", return_value=True),
        ):
            self.assertTrue(worker.run_claim(already_on_activity_page=True, now=now))

        self.assertTrue(state["claimed"])
        self.assertTrue(state["in_main"])
        claim_clicks = [c for c in device.clicks if c[0] == "WebEventClaimButton"]
        self.assertEqual(claim_clicks, [("WebEventClaimButton", (850, 444, 950, 476))])
        self.assertTrue(is_web_event_checked_today(config, now=now))

    def test_strong_modal_spend_prompt_with_disguised_claim_button_blocked_b2(self):
        # R2-P1-1 & R2-P2-1 / B2: strong modal spend prompt with dy=175px (>150px) and
        # allowlisted '领取' button MUST be intercepted by Rule A (no cancel -> takeover).
        worker, _config, device = self._make_worker()
        popup_ocr = [
            ("是否消耗100天空石购买超值礼包", (400, 260, 860, 310)),
            ("领取", (580, 440, 720, 480)),
        ]
        with (
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(worker, "_ocr_area_items", return_value=popup_ocr),
            self.assertRaises(RequestHumanTakeover),
        ):
            worker._guard_popups(check_webview_popup=True)
        self.assertEqual(device.clicks, [])

    def test_suffixed_spend_action_buttons_blocked_b3(self):
        # R2-P2-1 / B3: '购买礼包' and '支付¥68' buttons MUST be matched by
        # FORBIDDEN_POPUP_ACTION_RE and blocked both in strong modal and paired-button modal.
        worker, _config, device = self._make_worker()
        self.assertTrue(
            worker._has_forbidden_popup_action_button([("购买礼包", (580, 440, 720, 480))])
        )
        self.assertTrue(
            worker._has_forbidden_popup_action_button([("立即购买礼包", (580, 440, 760, 480))])
        )
        self.assertTrue(
            worker._has_forbidden_popup_action_button([("支付¥68", (580, 440, 720, 480))])
        )
        self.assertTrue(
            worker._has_forbidden_popup_action_button([("解锁特权", (580, 440, 720, 480))])
        )

        # Case 1: strong modal + '购买礼包' without cancel -> RequestHumanTakeover
        popup_ocr_no_cancel = [
            ("是否消耗100天空石购买超值礼包", (400, 260, 860, 310)),
            ("购买礼包", (580, 440, 720, 480)),
        ]
        with (
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(worker, "_ocr_area_items", return_value=popup_ocr_no_cancel),
            self.assertRaises(RequestHumanTakeover),
        ):
            worker._guard_popups(check_webview_popup=True)
        self.assertEqual(device.clicks, [])

        # Case 2: paired cancel + '购买礼包' modal (no '是否' wording) -> cancel clicked & blocked
        worker2, _config2, device2 = self._make_worker()
        state = {"open": True}
        device2.on_click = (
            lambda name, area: state.__setitem__("open", False)
            if name == "WebEventPopupCancelOcr"
            else None
        )

        def fake_paired_ocr(area, name):
            if not state["open"]:
                # Underlying normal page still has a benign '前往' button -> must NOT fail verify.
                return [("在骑士团签到1次(0/1)", (348, 336, 557, 363)), ("前往", (850, 336, 950, 363))]
            return [
                ("限时特惠天空石礼包", (420, 260, 820, 310)),
                ("取消", (420, 440, 520, 480)),
                ("购买礼包", (600, 440, 740, 480)),
            ]

        with (
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(worker2, "_ocr_area_items", side_effect=fake_paired_ocr),
        ):
            self.assertEqual(worker2._guard_popups(check_webview_popup=True), "blocked")
        self.assertEqual([name for name, _ in device2.clicks], ["WebEventPopupCancelOcr"])

    def test_tall_spend_card_header_200px_above_get_button_blocked_b4(self):
        # R2-P2-1 / B4: tall card (dy=200px <= 220px, strict horizontal overlap) with
        # '¥68 特惠礼包' header above '获取' button MUST be rejected by find_safe_web_event_claim_buttons.
        ocr_results = [
            ("¥68 特惠礼包", (960, 240, 1180, 280)),
            ("获取", (1020, 440, 1140, 480)),
            # Unrelated safe card in another column -> MUST remain allowed
            ("每日免费补给", (360, 240, 560, 280)),
            ("获取", (400, 440, 520, 480)),
        ]
        buttons = find_safe_web_event_claim_buttons(
            ocr_results, content_roi=DEFAULT_CONTENT_ROI
        )
        self.assertEqual([(b.text, b.box) for b in buttons], [("获取", (400, 440, 520, 480))])


if __name__ == "__main__":
    unittest.main()

"""Offline unit tests for PR-7 Alchemist's Steeple (weekly charms + monthly allowlisted gems)."""

from __future__ import annotations

import ast
import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import numpy as np
from PIL import Image

from module.base.utils.utils import area_offset
from module.config.config_updater import ConfigUpdater
from module.exception import RequestHumanTakeover
from module.logger import logger
from tasks.base.assets.assets_base_main_page import POPUP_OVERLAY, WHITE_STAR
from tasks.base.assets.assets_base_page import BACK, SANCTUARY_CHECK
from tasks.base.assets.assets_base_popup import (
    POPUP_CANCEL,
    POPUP_CONFIRM,
    TOUCH_TO_CLOSE,
)
from tasks.base.page import page_sanctuary
from tasks.sanctuary.alchemist_tower import (
    CORE_BADGE_OFFSET_XY,
    CORE_BADGE_TEMPLATE_DIR,
    FORBIDDEN_EXTRACT_ZONE,
    MONTHLY_GEM_SET_KEYWORDS,
    MONTHLY_GEM_SET_OPTIONS,
    MONTHLY_GEM_STAT_OPTIONS,
    POPUP_CONFIRM_BUTTON_SAFE_AREA,
    POPUP_TEXT_AREA,
    RETURN_SANCTUARY_BACK_INTERVAL_SECONDS,
    TAB1_CARDS_AREA,
    TAB2_QUOTA_BUTTON_AREA,
    TAB_GEM_BUTTON,
    AlchemistTower,
    DEFAULT_DEMAND_PLAN_PATH,
    DEFAULT_PROTECTED_CORE_SETS,
    _filter_popup_overlay_items,
    _valid_box4,
    build_monthly_gem_confirm_rules,
    build_weekly_charm_confirm_rules,
    contains_forbidden_alchemist_spend_text,
    find_alchemist_popup_confirm_button_in_items,
    find_monthly_gem_stat_button,
    get_gem_set_click_spec,
    has_enough_material,
    identify_core_cell_badge,
    is_in_forbidden_extract_zone,
    is_monthly_gem_checked_today,
    is_monthly_gem_done_this_month,
    is_tab1_core_select_page,
    is_tab2_gem_page,
    is_weekly_charm_done_this_week,
    load_alchemist_demand_plan,
    mark_monthly_gem_checked,
    mark_monthly_gem_done,
    mark_weekly_charm_done,
    parse_equipment_core_counter,
    parse_monthly_gem_material_counter,
    parse_monthly_gem_set_quota,
    parse_protected_core_sets,
    parse_tab1_core_needed_counter,
    parse_tab1_core_stock_cells,
    parse_tab1_craft_times_button,
    parse_weekly_charm_cards,
    select_safe_core_cell,
    should_run_alchemist_tower,
    verify_alchemist_craft_confirm_popup,
    verify_selected_gem_set_name,
    verify_selected_gem_title,
)
from tasks.sanctuary.assets.assets_sanctuary import (
    ALCHEMISTS_TOWER,
    ALCHEMISTS_TOWER_CHECK,
)
from tasks.sanctuary.sanctuary import Sanctuary

REPO_ROOT = Path(__file__).resolve().parents[2]

# Desensitized inline snapshot of Tab 1 alchemist screen OCR entries.
FIXTURE_06B_ALCHEMIST_OCR = [
    {"text": "炼金术师之塔", "cx": 144, "cy": 35, "bbox": [67, 19, 221, 51]},
    {"text": "514,996,858", "cx": 779, "cy": 32, "bbox": [717, 21, 841, 44]},
    {"text": "23,557", "cx": 918, "cy": 34, "bbox": [881, 20, 955, 48]},
    {"text": "强化石", "cx": 946, "cy": 102, "bbox": [900, 81, 994, 123]},
    {
        "text": "可使用装备根源炼制装备强化石与饰品强化",
        "cx": 1075,
        "cy": 165,
        "bbox": [903, 155, 1247, 176],
    },
    {"text": "上级装备强化石", "cx": 350, "cy": 398, "bbox": [285, 385, 415, 412]},
    {"text": "上级饰品强化石", "cx": 638, "cy": 397, "bbox": [573, 382, 704, 412]},
    {"text": "4/4", "cx": 282, "cy": 468, "bbox": [264, 455, 301, 481]},
    {"text": "炼制", "cx": 384, "cy": 466, "bbox": [360, 452, 408, 481]},
    {"text": "4/4", "cx": 573, "cy": 468, "bbox": [555, 455, 591, 481]},
    {"text": "炼制", "cx": 674, "cy": 466, "bbox": [649, 452, 699, 481]},
    {"text": "请选择要炼制的强化石。", "cx": 492, "cy": 612, "bbox": [396, 597, 588, 627]},
]

FIXTURE_TAB2_STAT_ROWS = [
    ("攻击力", (935, 368, 1025, 398)),
    ("防御力", (935, 412, 1025, 442)),
    ("生命值", (935, 456, 1025, 486)),
    ("攻击力（%）", (935, 500, 1065, 530)),
    ("防御力（%）", (935, 544, 1065, 574)),
    ("生命值（%）", (935, 588, 1065, 618)),
    ("速度", (1120, 368, 1185, 398)),
    ("暴击率", (1120, 412, 1205, 442)),
    ("暴击伤害", (1120, 456, 1225, 486)),
    ("效果命中", (1120, 500, 1225, 530)),
    ("效果抗性", (1120, 544, 1225, 574)),
    ("随机能力值", (1120, 588, 1240, 618)),
]


class _FakeConfig:
    def __init__(
        self,
        *,
        update: str = "18:00",
        weekly_enable: bool = False,
        core_floor: int = 0,
        monthly_enable: bool = False,
        gem_set: str = "Speed",
        gem_stat: str = "Speed",
        powder_floor: int = 0,
        demand_plan_path: str = "",
        protected_core_sets: str = "",
        monthly_gem_mode: str = "fixed",
    ):
        self.Emulator_PackageName = "com.stove.epic7.google"
        self.Emulator_GameLanguage = "cn"
        self.Scheduler_ServerUpdate = update
        self.AlchemistTower_DemandPlanPath = demand_plan_path
        self.AlchemistTower_WeeklyCharmEnable = weekly_enable
        self.AlchemistTower_EquipmentCoreFloor = core_floor
        self.AlchemistTower_ProtectedCoreSets = protected_core_sets
        self.AlchemistTower_MonthlyGemEnable = monthly_enable
        self.AlchemistTower_MonthlyGemSelectionMode = monthly_gem_mode
        self.AlchemistTower_MonthlyGemSet = gem_set
        self.AlchemistTower_MonthlyGemStat = gem_stat
        self.AlchemistTower_GemPowderFloor = powder_floor
        self.AlchemistTowerRuntime_WeeklyCharmLastDone = ""
        self.AlchemistTowerRuntime_MonthlyGemLastDone = ""
        self.AlchemistTowerRuntime_MonthlyGemLastChecked = ""
        self._store: dict[str, object] = {
            "SanctuaryDaily.Scheduler.ServerUpdate": update,
            "SanctuaryDaily.AlchemistTower.DemandPlanPath": demand_plan_path,
            "SanctuaryDaily.AlchemistTower.WeeklyCharmEnable": weekly_enable,
            "SanctuaryDaily.AlchemistTower.EquipmentCoreFloor": core_floor,
            "SanctuaryDaily.AlchemistTower.ProtectedCoreSets": protected_core_sets,
            "SanctuaryDaily.AlchemistTower.MonthlyGemEnable": monthly_enable,
            "SanctuaryDaily.AlchemistTower.MonthlyGemSelectionMode": monthly_gem_mode,
            "SanctuaryDaily.AlchemistTower.MonthlyGemSet": gem_set,
            "SanctuaryDaily.AlchemistTower.MonthlyGemStat": gem_stat,
            "SanctuaryDaily.AlchemistTower.GemPowderFloor": powder_floor,
        }

    def cross_get(self, path: str, default=None):
        return self._store.get(path, default)

    def cross_set(self, path: str, value):
        self._store[path] = value
        if path.endswith("WeeklyCharmLastDone"):
            self.AlchemistTowerRuntime_WeeklyCharmLastDone = value
        elif path.endswith("MonthlyGemLastDone"):
            self.AlchemistTowerRuntime_MonthlyGemLastDone = value
        elif path.endswith("MonthlyGemLastChecked"):
            self.AlchemistTowerRuntime_MonthlyGemLastChecked = value


class _FakeDevice:
    def __init__(self):
        self.image = np.zeros((720, 1280, 3), dtype=np.uint8)
        self.clicks: list[tuple[str, tuple[int, int, int, int]]] = []
        self.swipes: list[tuple[tuple[int, int], tuple[int, int]]] = []
        self.screenshots = 0
        self.on_click = None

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


class AlchemistTowerPureLayerTests(unittest.TestCase):
    def test_06b_alchemist_fixture_parses_both_weekly_charm_cards_and_buttons(self):
        ocr_rows = list(FIXTURE_06B_ALCHEMIST_OCR)

        cards = parse_weekly_charm_cards(ocr_rows)
        eq = cards["equipment_charm"]
        acc = cards["accessory_charm"]

        self.assertEqual(eq.status, "craftable")
        self.assertEqual((eq.remain, eq.total), (4, 4))
        self.assertEqual(eq.craft_button_area, (360, 452, 408, 481))

        self.assertEqual(acc.status, "craftable")
        self.assertEqual((acc.remain, acc.total), (4, 4))
        self.assertEqual(acc.craft_button_area, (649, 452, 699, 481))

        # 0/4 -> done; missing/corrupted -> unknown (fail-closed)
        done_rows = [
            ("上级装备强化石", (285, 385, 415, 412)),
            ("0/4", (264, 455, 301, 481)),
            ("上级饰品强化石", (573, 382, 704, 412)),
            ("0/4", (555, 455, 591, 481)),
        ]
        done_cards = parse_weekly_charm_cards(done_rows)
        self.assertEqual(done_cards["equipment_charm"].status, "done")
        self.assertEqual(done_cards["accessory_charm"].status, "done")

        unknown_cards = parse_weekly_charm_cards([("上级装备强化石", (285, 385, 415, 412))])
        self.assertEqual(unknown_cards["equipment_charm"].status, "unknown")
        self.assertEqual(unknown_cards["accessory_charm"].status, "unknown")

    def test_material_counters_ignore_top_bar_stamina_and_enforce_floor(self):
        tab2_ocr = [
            ("331/360", (590, 22, 675, 48)),  # Top stamina bar MUST be ignored
            ("所需材料", (295, 485, 390, 515)),
            ("181/84", (590, 485, 660, 515)),
        ]
        self.assertEqual(parse_monthly_gem_material_counter(tab2_ocr), (181, 84))
        self.assertTrue(has_enough_material(181, 84, floor=0))
        self.assertTrue(has_enough_material(181, 84, floor=97))
        self.assertFalse(has_enough_material(181, 84, floor=98))
        self.assertFalse(has_enough_material(None, 84, floor=0))
        self.assertFalse(has_enough_material(181, None, floor=0))

        # Top stamina alone MUST NOT be mistaken for powder or equipment core
        self.assertIsNone(parse_monthly_gem_material_counter([("331/360", (590, 22, 675, 48))]))
        self.assertIsNone(parse_equipment_core_counter([("331/360", (590, 22, 675, 48))]))

        core_ocr = [
            ("装备根源", (380, 420, 480, 450)),
            ("1,240/120", (540, 420, 660, 450)),
        ]
        self.assertEqual(parse_equipment_core_counter(core_ocr), (1240, 120))

    def test_monthly_gem_quota_ignores_static_banner_and_parses_live_quota(self):
        # Static top banner alone must return None (fail-closed)
        static_only = [
            ("可萃取转换石炼制新转换石。各套装每月可炼制2次。", (170, 92, 520, 130)),
            ("所需材料", (295, 485, 390, 515)),
            ("181/84", (590, 485, 660, 515)),
        ]
        self.assertIsNone(parse_monthly_gem_set_quota(static_only))

        # Live quota 2/2, 1/2, 0/2
        self.assertEqual(
            parse_monthly_gem_set_quota(
                static_only + [("本月可炼制 2/2", (380, 390, 560, 420))]
            ),
            (2, 2),
        )
        self.assertEqual(
            parse_monthly_gem_set_quota(
                static_only + [("本月剩余次数", (360, 390, 490, 420)), ("1/2", (510, 390, 560, 420))]
            ),
            (1, 2),
        )
        self.assertEqual(
            parse_monthly_gem_set_quota(
                static_only + [("本月可炼制 0/2", (380, 390, 560, 420))]
            ),
            (0, 2),
        )

    def test_stat_button_distinguishes_flat_vs_percent_and_rejects_random(self):
        self.assertNotIn("Random", MONTHLY_GEM_STAT_OPTIONS)
        self.assertIsNone(find_monthly_gem_stat_button(FIXTURE_TAB2_STAT_ROWS, "Random"))

        atk_flat = find_monthly_gem_stat_button(FIXTURE_TAB2_STAT_ROWS, "AttackFlat")
        atk_pct = find_monthly_gem_stat_button(FIXTURE_TAB2_STAT_ROWS, "AttackPercent")
        self.assertIsNotNone(atk_flat)
        self.assertIsNotNone(atk_pct)
        assert atk_flat is not None and atk_pct is not None
        self.assertEqual(atk_flat[0], "攻击力")
        self.assertEqual(atk_pct[0], "攻击力（%）")
        self.assertNotEqual(atk_flat[1], atk_pct[1])

        def_flat = find_monthly_gem_stat_button(FIXTURE_TAB2_STAT_ROWS, "DefenseFlat")
        def_pct = find_monthly_gem_stat_button(FIXTURE_TAB2_STAT_ROWS, "DefensePercent")
        assert def_flat is not None and def_pct is not None
        self.assertEqual(def_flat[0], "防御力")
        self.assertEqual(def_pct[0], "防御力（%）")

        hp_flat = find_monthly_gem_stat_button(FIXTURE_TAB2_STAT_ROWS, "HealthFlat")
        hp_pct = find_monthly_gem_stat_button(FIXTURE_TAB2_STAT_ROWS, "HealthPercent")
        assert hp_flat is not None and hp_pct is not None
        self.assertEqual(hp_flat[0], "生命值")
        self.assertEqual(hp_pct[0], "生命值（%）")

        crit_rate = find_monthly_gem_stat_button(FIXTURE_TAB2_STAT_ROWS, "CritRate")
        crit_dmg = find_monthly_gem_stat_button(FIXTURE_TAB2_STAT_ROWS, "CritDamage")
        speed = find_monthly_gem_stat_button(FIXTURE_TAB2_STAT_ROWS, "Speed")
        assert crit_rate is not None and crit_dmg is not None and speed is not None
        self.assertEqual(crit_rate[0], "暴击率")
        self.assertEqual(crit_dmg[0], "暴击伤害")
        self.assertEqual(speed[0], "速度")

    def test_forbidden_extract_zone_and_spend_keywords_and_confirm_validator(self):
        # Live text bbox (704, 105, 793, 120) and prompt zone (650, 128, 845, 185) are BOTH blocked
        self.assertTrue(is_in_forbidden_extract_zone((704, 105, 793, 120)))
        self.assertTrue(is_in_forbidden_extract_zone((650, 128, 845, 185)))
        self.assertTrue(is_in_forbidden_extract_zone(FORBIDDEN_EXTRACT_ZONE))
        self.assertFalse(is_in_forbidden_extract_zone((942, 646, 1222, 694)))  # Craft button

        for forbidden in (
            "萃取转换石",
            "确认萃取",
            "分解装备",
            "出售",
            "消耗100天空石",
            "钻石购买",
            "生命之叶",
            "魔罗戈拉",
            "知识罐",
            "充值礼包",
            "extract conversion gem",
            "spend skystone",
            "molagora",
        ):
            self.assertTrue(
                contains_forbidden_alchemist_spend_text(forbidden),
                msg=f"Expected forbidden hit for {forbidden!r}",
            )

        # Valid craft confirmation passes
        ok, reason = verify_alchemist_craft_confirm_popup(
            ["确定炼制 上级装备强化石？", "消耗 装备根源 x80", "金币 50,000"],
            ("上级装备强化石",),
            max_gold_cost=100_000,
        )
        self.assertTrue(ok, msg=reason)

        # Weekly charm AND-of-OR + cross-kind rejection
        eq_groups, eq_forbid = build_weekly_charm_confirm_rules("equipment_charm")
        acc_groups, acc_forbid = build_weekly_charm_confirm_rules("accessory_charm")
        self.assertEqual(
            verify_alchemist_craft_confirm_popup(
                ["确定炼制 上级装备强化石？", "消耗 装备根源 x80"],
                required_keyword_groups=eq_groups,
                forbidden_extra_keywords=eq_forbid,
            ),
            (True, "ok"),
        )
        self.assertEqual(
            verify_alchemist_craft_confirm_popup(
                ["确定炼制 上级饰品强化石？", "消耗 装备根源 x80"],
                required_keyword_groups=acc_groups,
                forbidden_extra_keywords=acc_forbid,
            ),
            (True, "ok"),
        )
        # Reject wrong charm kind and non-craft prompt
        self.assertFalse(
            verify_alchemist_craft_confirm_popup(
                ["确定炼制 上级饰品强化石？"],
                required_keyword_groups=eq_groups,
                forbidden_extra_keywords=eq_forbid,
            )[0]
        )
        self.assertFalse(
            verify_alchemist_craft_confirm_popup(
                ["确定炼制 上级装备强化石？"],
                required_keyword_groups=acc_groups,
                forbidden_extra_keywords=acc_forbid,
            )[0]
        )
        self.assertFalse(
            verify_alchemist_craft_confirm_popup(
                ["上级装备强化石背包已满，是否前往清理？"],
                required_keyword_groups=eq_groups,
                forbidden_extra_keywords=eq_forbid,
            )[0]
        )

        # Monthly gem AND-of-OR rules: C3a / C3b / C3c MUST be rejected
        speed_groups, speed_forbid = build_monthly_gem_confirm_rules("Speed")
        counter_groups, counter_forbid = build_monthly_gem_confirm_rules("Counter")

        # Positive monthly gem popups (including stat names overlapping other set names)
        self.assertEqual(
            verify_alchemist_craft_confirm_popup(
                ["确定炼制 速度套装 速度 上级装备转换石？"],
                required_keyword_groups=speed_groups,
                forbidden_extra_keywords=speed_forbid,
            ),
            (True, "ok"),
        )
        self.assertEqual(
            verify_alchemist_craft_confirm_popup(
                ["确定炼制 速度套装 攻击力(%) 上级装备转换石？"],
                required_keyword_groups=speed_groups,
                forbidden_extra_keywords=speed_forbid,
            ),
            (True, "ok"),
        )
        self.assertEqual(
            verify_alchemist_craft_confirm_popup(
                ["确定炼制 反击套装 速度 上级装备转换石？"],
                required_keyword_groups=counter_groups,
                forbidden_extra_keywords=counter_forbid,
            ),
            (True, "ok"),
        )

        # C3a: Wrong set (Counter) with generic '转换石' or Speed stat MUST be rejected for Speed
        ok_c3a, reason_c3a = verify_alchemist_craft_confirm_popup(
            ["确定炼制 反击套装 上级装备转换石？"],
            required_keyword_groups=speed_groups,
            forbidden_extra_keywords=speed_forbid,
        )
        self.assertFalse(ok_c3a, msg=f"C3a must reject wrong set, got {reason_c3a}")
        ok_c3a_stat, reason_c3a_stat = verify_alchemist_craft_confirm_popup(
            ["确定炼制 反击套装 速度 上级装备转换石？"],
            required_keyword_groups=speed_groups,
            forbidden_extra_keywords=speed_forbid,
        )
        self.assertFalse(ok_c3a_stat, msg=f"C3a stat spoof must reject, got {reason_c3a_stat}")

        # C3b: Random stat MUST be rejected even if set keyword matches
        ok_c3b, reason_c3b = verify_alchemist_craft_confirm_popup(
            ["确定炼制 生命套装 随机能力值 转换石？"],
            required_keyword_groups=speed_groups,
            forbidden_extra_keywords=speed_forbid,
        )
        self.assertFalse(ok_c3b, msg=f"C3b must reject random stat, got {reason_c3b}")
        self.assertEqual(reason_c3b, "forbidden_popup_keyword")
        ok_c3b_same_set, reason_c3b_same_set = verify_alchemist_craft_confirm_popup(
            ["确定炼制 速度套装 随机能力值 转换石？"],
            required_keyword_groups=speed_groups,
            forbidden_extra_keywords=speed_forbid,
        )
        self.assertFalse(ok_c3b_same_set)
        self.assertEqual(reason_c3b_same_set, "forbidden_popup_keyword")

        # C3c: Non-craft popup mentioning generic '转换石' MUST be rejected
        ok_c3c, reason_c3c = verify_alchemist_craft_confirm_popup(
            ["转换石背包已满，是否前往清理？"],
            required_keyword_groups=speed_groups,
            forbidden_extra_keywords=speed_forbid,
        )
        self.assertFalse(ok_c3c, msg=f"C3c must reject non-craft prompt, got {reason_c3c}")
        self.assertEqual(reason_c3c, "product_mismatch")

        # Forbidden currency/extract/equipment consume/product mismatch rejected
        for bad_texts, expected_kws, err_tag in [
            (["确认萃取 速度转换石？"], ("速度", "转换石"), "forbidden_spend_detected"),
            (["消耗 50 天空石 炼制 上级装备强化石"], ("上级装备强化石",), "forbidden_spend_detected"),
            (["消耗 1 魔罗戈拉 炼制 上级装备强化石"], ("上级装备强化石",), "forbidden_spend_detected"),
            (["消耗 10 知识罐 炼制 上级装备强化石"], ("上级装备强化石",), "forbidden_spend_detected"),
            (["消耗已选装备以炼制 上级装备强化石"], ("上级装备强化石",), "equipment_consume_detected"),
            (["确定炼制 反击套装转换石？"], ("速度",), "product_mismatch"),
            ([], ("上级装备强化石",), "empty_popup_ocr"),
        ]:
            ok_bad, bad_reason = verify_alchemist_craft_confirm_popup(bad_texts, expected_kws)
            self.assertFalse(ok_bad, msg=f"Should reject {bad_texts!r}")
            self.assertEqual(bad_reason, err_tag)

    def test_selected_gem_set_verification_requires_center_panel_match(self):
        # Right-hand stat label '速度' alone MUST NOT verify set='Speed'
        self.assertFalse(verify_selected_gem_set_name(FIXTURE_TAB2_STAT_ROWS, "Speed"))
        # Center panel with '速度套装 上级装备转换石' verifies Speed and rejects Counter
        center_speed = FIXTURE_TAB2_STAT_ROWS + [
            ("速度套装 上级装备转换石", (360, 395, 620, 425)),
        ]
        self.assertTrue(verify_selected_gem_set_name(center_speed, "Speed"))
        self.assertFalse(verify_selected_gem_set_name(center_speed, "Counter"))

        # C10: Bare '反击' + '速度 上级装备转换石' MUST reject Speed and match Counter
        c10_ocr = [
            ("反击", (420, 360, 480, 390)),
            ("速度 上级装备转换石", (360, 395, 620, 425)),
        ]
        self.assertFalse(verify_selected_gem_set_name(c10_ocr, "Speed"))
        self.assertTrue(verify_selected_gem_set_name(c10_ocr, "Counter"))
        # Stat-prefixed gem name alone without set label MUST NOT spoof Speed
        self.assertFalse(
            verify_selected_gem_set_name([("速度 上级装备转换石", (360, 395, 620, 425))], "Speed")
        )

        # C11: Bare '反击' + '攻击力(%) 上级装备转换石' MUST reject Attack and match Counter
        c11_ocr = [
            ("反击", (420, 360, 480, 390)),
            ("攻击力(%) 上级装备转换石", (360, 395, 620, 425)),
        ]
        self.assertFalse(verify_selected_gem_set_name(c11_ocr, "Attack"))
        self.assertTrue(verify_selected_gem_set_name(c11_ocr, "Counter"))

        # Stat-only lines for overlapping set names MUST NOT spoof target sets
        for stat_text, set_key in (
            ("攻击力(%) 上级装备转换石", "Attack"),
            ("防御力（%） 上级装备转换石", "Defense"),
            ("生命值(%) 上级装备转换石", "Health"),
            ("暴击率 上级装备转换石", "Critical"),
            ("暴击伤害 上级装备转换石", "Critical"),
            ("效果命中 上级装备转换石", "Hit"),
            ("效果抗性 上级装备转换石", "Resist"),
            ("Attack% Greater Conversion Gem", "Attack"),
        ):
            self.assertFalse(
                verify_selected_gem_set_name([(stat_text, (360, 395, 620, 425))], set_key),
                msg=f"{stat_text!r} must not spoof set {set_key!r}",
            )

    def test_alchemist_tower_module_forbids_confirm_ui_goto_and_ui_additional_ast(self):
        source = (REPO_ROOT / "tasks/sanctuary/alchemist_tower.py").read_text(encoding="utf-8")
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

    def test_r1_p1_1_exhaustive_176_set_stat_combinations_title_and_confirm_popup(self):
        stat_live_labels: dict[str, str] = {
            "Speed": "速度",
            "AttackPercent": "攻击力(%)",
            "HealthPercent": "生命值(%)",
            "DefensePercent": "防御力(%)",
            "CritRate": "暴击率",
            "CritDamage": "暴击伤害",
            "Effectiveness": "效果命中",
            "EffectResistance": "效果抗性",
            "AttackFlat": "攻击力",
            "HealthFlat": "生命值",
            "DefenseFlat": "防御力",
        }
        self.assertEqual(len(MONTHLY_GEM_SET_OPTIONS), 16)
        self.assertEqual(len(MONTHLY_GEM_STAT_OPTIONS), 11)
        self.assertEqual(set(stat_live_labels.keys()), set(MONTHLY_GEM_STAT_OPTIONS))

        passed_title = 0
        passed_popup = 0
        for set_idx, set_key in enumerate(MONTHLY_GEM_SET_OPTIONS):
            set_cn = MONTHLY_GEM_SET_KEYWORDS[set_key][0]
            wrong_set = MONTHLY_GEM_SET_OPTIONS[(set_idx + 1) % len(MONTHLY_GEM_SET_OPTIONS)]
            req_groups, forb_kws = build_monthly_gem_confirm_rules(set_key)
            wrong_req, wrong_forb = build_monthly_gem_confirm_rules(wrong_set)

            for stat_idx, stat_key in enumerate(MONTHLY_GEM_STAT_OPTIONS):
                stat_cn = stat_live_labels[stat_key]
                wrong_stat = MONTHLY_GEM_STAT_OPTIONS[
                    (stat_idx + 1) % len(MONTHLY_GEM_STAT_OPTIONS)
                ]
                title = f"上级{stat_cn}转换石【{set_cn}套装】"
                popup = f"确定炼制 {title}？"

                # 1) Valid title & valid confirm popup MUST pass for all 176 combos
                self.assertTrue(
                    verify_selected_gem_title([(title, (370, 402, 594, 424))], set_key, stat_key),
                    msg=f"Title failed for ({set_key}, {stat_key}): {title!r}",
                )
                passed_title += 1

                ok_pop, pop_reason = verify_alchemist_craft_confirm_popup(
                    [popup],
                    required_keyword_groups=req_groups,
                    forbidden_extra_keywords=forb_kws,
                )
                self.assertTrue(
                    ok_pop,
                    msg=f"Confirm popup failed for ({set_key}, {stat_key}): {popup!r} ({pop_reason})",
                )
                passed_popup += 1

                # 2) Wrong set & wrong stat MUST be rejected
                self.assertFalse(
                    verify_selected_gem_title([(title, (370, 402, 594, 424))], wrong_set, stat_key),
                    msg=f"Wrong set {wrong_set!r} should reject {title!r}",
                )
                self.assertFalse(
                    verify_selected_gem_title([(title, (370, 402, 594, 424))], set_key, wrong_stat),
                    msg=f"Wrong stat {wrong_stat!r} should reject {title!r}",
                )
                ok_wrong_set, wrong_set_reason = verify_alchemist_craft_confirm_popup(
                    [popup],
                    required_keyword_groups=wrong_req,
                    forbidden_extra_keywords=wrong_forb,
                )
                self.assertFalse(
                    ok_wrong_set,
                    msg=f"Popup for {wrong_set!r} should reject {popup!r}",
                )
                self.assertEqual(wrong_set_reason, "forbidden_popup_keyword")

        self.assertEqual(passed_title, 176)
        self.assertEqual(passed_popup, 176)

        # Dedicated regressions: Counter + Speed and Immunity + Speed
        for set_key, title in (
            ("Counter", "上级速度转换石【反击套装】"),
            ("Immunity", "上级速度转换石【免疫套装】"),
        ):
            self.assertTrue(
                verify_selected_gem_title([(title, (370, 402, 594, 424))], set_key, "Speed")
            )
            self.assertFalse(
                verify_selected_gem_title([(title, (370, 402, 594, 424))], "Speed", "Speed")
            )
            req, forb = build_monthly_gem_confirm_rules(set_key)
            self.assertEqual(
                verify_alchemist_craft_confirm_popup(
                    [f"确定炼制 {title}？"],
                    required_keyword_groups=req,
                    forbidden_extra_keywords=forb,
                ),
                (True, "ok"),
            )

        # Generic unselected title, missing set bracket, Random, and forbidden spend MUST still fail
        self.assertFalse(
            verify_selected_gem_title([("上级装备转换石", (416, 402, 548, 424))], "Counter", "Speed")
        )
        self.assertFalse(
            verify_selected_gem_title([("上级速度转换石", (416, 402, 548, 424))], "Speed", "Speed")
        )
        self.assertFalse(
            verify_selected_gem_title(
                [("上级随机转换石【反击套装】", (370, 402, 594, 424))], "Counter", "Speed"
            )
        )
        counter_req, counter_forb = build_monthly_gem_confirm_rules("Counter")
        for bad_popup, expected_reason in (
            ("确定炼制 上级装备转换石？", "product_mismatch"),
            ("确定炼制 上级随机转换石【反击套装】？", "forbidden_popup_keyword"),
            ("确认萃取 上级速度转换石【反击套装】？", "forbidden_spend_detected"),
            ("消耗 100 天空石 确定炼制 上级速度转换石【反击套装】？", "forbidden_spend_detected"),
        ):
            ok_bad, bad_reason = verify_alchemist_craft_confirm_popup(
                [bad_popup],
                required_keyword_groups=counter_req,
                forbidden_extra_keywords=counter_forb,
            )
            self.assertFalse(ok_bad, msg=f"Should reject {bad_popup!r}")
            self.assertEqual(bad_reason, expected_reason)

    def test_r1_p2_pure_guards_garbled_top_banner_counter_grid_and_overlay_filter(self):
        # P2-2: Garbled top banner "客套装每月可炼制2次。" (cy < 155) MUST be ignored
        self.assertIsNone(
            parse_monthly_gem_set_quota(
                [
                    ("客套装每月可炼制2次。", (132, 84, 365, 142)),
                    ("所需材料", (295, 485, 390, 515)),
                    ("181/84", (590, 485, 660, 515)),
                ]
            )
        )

        # P2-4: Counter maps to Row 1 Col 4 (x center 1170, y center 256), outside extract zone
        counter_spec = get_gem_set_click_spec("Counter")
        self.assertIsNotNone(counter_spec)
        assert counter_spec is not None
        scroll_steps, counter_area = counter_spec
        self.assertEqual(scroll_steps, 0)
        self.assertEqual((counter_area[0] + counter_area[2]) // 2, 1170)
        self.assertEqual((counter_area[1] + counter_area[3]) // 2, 256)
        self.assertFalse(is_in_forbidden_extract_zone(counter_area))

        # P2-6: parse_tab1_craft_times_button enforces TAB1_CORE_CRAFT_BUTTON_AREA bounds
        self.assertIsNone(
            parse_tab1_craft_times_button([("炼制4次", (400, 300, 500, 340))])
        )
        self.assertEqual(
            parse_tab1_craft_times_button([("炼制4次", (1110, 655, 1185, 685))]),
            (4, (1110, 655, 1185, 685)),
        )

        # P1-2: _filter_popup_overlay_items strips static top bar (y2 <= 155) but keeps y >= 160
        mixed_items = [
            ("萃取装备", (709, 100, 788, 123)),
            ("使用萃取装备获得的装备根源，可获得强化石。", (179, 93, 531, 116)),
            ("萃取转换石", (701, 100, 797, 123)),
            ("可获得强化石。", (410, 93, 531, 116)),
            ("消耗 100 天空石", (360, 170, 700, 200)),
            ("确认萃取 速度转换石？", (620, 170, 860, 198)),
        ]
        filtered = _filter_popup_overlay_items(mixed_items)
        self.assertEqual(
            [t for t, _ in filtered],
            ["消耗 100 天空石", "确认萃取 速度转换石？"],
        )


class AlchemistTowerStateMachineTests(unittest.TestCase):
    def _make_worker(self, **cfg_kwargs):
        config = _FakeConfig(**cfg_kwargs)
        device = _FakeDevice()
        worker = AlchemistTower(config=config, device=device, task="SanctuaryDaily")
        return worker, config, device

    def test_weekly_charms_full_flow_4_to_0_idempotency_and_monday_reset(self):
        worker, config, device = self._make_worker(weekly_enable=True, core_floor=100, update="18:00")
        # Tuesday 2026-12-29 19:30 CST (after Monday 2026-12-28 18:00 reset)
        tuesday = datetime(2026, 12, 29, 19, 30, 0)
        same_week_sunday = datetime(2027, 1, 3, 20, 0, 0)
        next_monday_before_reset = datetime(2027, 1, 4, 17, 55, 0)
        next_monday_after_reset = datetime(2027, 1, 4, 18, 5, 0)

        state: dict[str, Any] = {
            "page": "sanctuary",
            "subpage": "tab1_cards",
            "eq_rem": 4,
            "acc_rem": 4,
            "pending_kind": None,
            "core_selected": False,
            "popup_open": False,
            "reward_open": False,
        }

        def on_click(name, area):
            self.assertFalse(is_in_forbidden_extract_zone(area))
            if name == ALCHEMISTS_TOWER.name:
                state["page"] = "tower"
                state["subpage"] = "tab1_cards"
            elif name == BACK.name or name == "AlchemistBackFallback":
                if state["subpage"] == "core_select":
                    state["subpage"] = "tab1_cards"
                    state["core_selected"] = False
                else:
                    state["page"] = "sanctuary"
            elif name == "AlchemistWeeklyCraft_equipment_charm":
                state["pending_kind"] = "equipment_charm"
                state["subpage"] = "core_select"
                state["core_selected"] = False
            elif name == "AlchemistWeeklyCraft_accessory_charm":
                state["pending_kind"] = "accessory_charm"
                state["subpage"] = "core_select"
                state["core_selected"] = False
            elif name.startswith("AlchemistCoreCell_"):
                state["core_selected"] = True
            elif name.startswith("AlchemistTab1CoreCraft_"):
                state["popup_open"] = True
            elif name == POPUP_CONFIRM.name:
                state["popup_open"] = False
                state["reward_open"] = True
                if state["pending_kind"] == "equipment_charm":
                    state["eq_rem"] = 0
                elif state["pending_kind"] == "accessory_charm":
                    state["acc_rem"] = 0
                state["subpage"] = "tab1_cards"
                state["core_selected"] = False
            elif name == TOUCH_TO_CLOSE.name:
                state["reward_open"] = False

        device.on_click = on_click

        def fake_ocr(area, name):
            if name == "AlchemistTab1Cards":
                if state["subpage"] != "tab1_cards":
                    return []
                return [
                    ("上级装备强化石", (285, 385, 415, 412)),
                    (f"{state['eq_rem']}/4", (264, 455, 301, 481)),
                    ("炼制", (360, 452, 408, 481)),
                    ("上级饰品强化石", (573, 382, 704, 412)),
                    (f"{state['acc_rem']}/4", (555, 455, 591, 481)),
                    ("炼制", (649, 452, 699, 481)),
                ]
            if name in ("AlchemistTab1CorePage", "AlchemistTab1CoreSelected"):
                if state["subpage"] != "core_select":
                    return []
                needed_cur = 400 if state["core_selected"] else 0
                times = 4 if state["core_selected"] else 0
                return [
                    ("持有材料", (900, 82, 976, 106)),
                    ("登记最大数量", (1140, 82, 1256, 106)),
                    ("所需材料", (302, 484, 378, 516)),
                    (f"{needed_cur}/400", (606, 484, 660, 516)),
                    ("每次需要100个根源材料", (400, 670, 578, 692)),
                    ("3,264", (905, 250, 965, 275)),
                    ("2,915", (1000, 250, 1060, 275)),
                    (f"炼制{times}次", (1110, 655, 1185, 685)),
                ]
            if name.startswith("AlchemistConfirmFrame"):
                label = (
                    "上级装备强化石"
                    if state["pending_kind"] == "equipment_charm"
                    else "上级饰品强化石"
                )
                return [(f"确定炼制 {label}？", (380, 260, 780, 300))]
            return []

        with (
            patch("tasks.sanctuary.alchemist_tower.server_time_offset", return_value=timedelta(0)),
            patch.object(
                SANCTUARY_CHECK,
                "match_template_color",
                side_effect=lambda img: state["page"] == "sanctuary",
            ),
            patch.object(WHITE_STAR, "match_template_luma", return_value=False),
            patch.object(
                ALCHEMISTS_TOWER,
                "match_template_color",
                side_effect=lambda img: state["page"] == "sanctuary",
            ),
            patch.object(
                ALCHEMISTS_TOWER_CHECK,
                "match_template_color",
                side_effect=lambda img: state["page"] == "tower",
            ),
            patch.object(BACK, "match_template_color", return_value=True),
            patch.object(POPUP_CANCEL, "match_template_color", side_effect=lambda img: state["popup_open"]),
            patch.object(POPUP_CONFIRM, "match_template_color", side_effect=lambda img: state["popup_open"]),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", side_effect=lambda img: state["reward_open"]),
            patch.object(worker, "_ocr_area_items", side_effect=fake_ocr),
        ):
            self.assertTrue(worker.run(already_in_sanctuary=True, now=tuesday))

            self.assertEqual(state["eq_rem"], 0)
            self.assertEqual(state["acc_rem"], 0)
            self.assertEqual(state["page"], "sanctuary")
            self.assertTrue(is_weekly_charm_done_this_week(config, now=same_week_sunday))
            self.assertTrue(is_weekly_charm_done_this_week(config, now=next_monday_before_reset))
            self.assertFalse(is_weekly_charm_done_this_week(config, now=next_monday_after_reset))

            # Same-week rerun skips in <= 0.2s with 0 clicks and 0 screenshots.
            prev_clicks = len(device.clicks)
            prev_shots = device.screenshots
            t0 = time.perf_counter()
            self.assertTrue(worker.run(already_in_sanctuary=True, now=same_week_sunday))
            self.assertLessEqual(time.perf_counter() - t0, 0.2)
            self.assertEqual(len(device.clicks), prev_clicks)
            self.assertEqual(device.screenshots, prev_shots)

    def test_weekly_charms_below_core_floor_stops_and_zero_quota_marks_done(self):
        # 1) Equipment core below floor under register_max -> stops cleanly, exits core page, does NOT lock week
        worker, config, device = self._make_worker(weekly_enable=True, core_floor=200, update="18:00")
        now = datetime(2026, 12, 29, 19, 30, 0)
        state = {"page": "sanctuary", "subpage": "tab1_cards"}

        def on_click(name, area):
            if name == ALCHEMISTS_TOWER.name:
                state["page"] = "tower"
                state["subpage"] = "tab1_cards"
            elif name == BACK.name:
                if state["subpage"] == "core_select":
                    state["subpage"] = "tab1_cards"
                else:
                    state["page"] = "sanctuary"
            elif name.startswith("AlchemistWeeklyCraft_"):
                state["subpage"] = "core_select"

        device.on_click = on_click

        def fake_ocr_low_core(area, name):
            if name == "AlchemistTab1Cards":
                if state["subpage"] != "tab1_cards":
                    return []
                return [
                    ("上级装备强化石", (285, 385, 415, 412)),
                    ("4/4", (264, 455, 301, 481)),
                    ("炼制", (360, 452, 408, 481)),
                    ("上级饰品强化石", (573, 382, 704, 412)),
                    ("4/4", (555, 455, 591, 481)),
                    ("炼制", (649, 452, 699, 481)),
                ]
            if name == "AlchemistTab1CorePage":
                # 500 < 400 + 200 floor under register_max_checked=True -> MUST fail-closed stop!
                return [
                    ("持有材料", (900, 82, 976, 106)),
                    ("登记最大数量", (1140, 82, 1256, 106)),
                    ("所需材料", (302, 484, 378, 516)),
                    ("0/400", (606, 484, 660, 516)),
                    ("每次需要100个根源材料", (400, 670, 578, 692)),
                    ("500", (905, 250, 965, 275)),
                    ("炼制0次", (1110, 655, 1185, 685)),
                ]
            return []

        with (
            patch("tasks.sanctuary.alchemist_tower.server_time_offset", return_value=timedelta(0)),
            patch.object(SANCTUARY_CHECK, "match_template_color", side_effect=lambda img: state["page"] == "sanctuary"),
            patch.object(WHITE_STAR, "match_template_luma", return_value=False),
            patch.object(ALCHEMISTS_TOWER, "match_template_color", side_effect=lambda img: state["page"] == "sanctuary"),
            patch.object(ALCHEMISTS_TOWER_CHECK, "match_template_color", side_effect=lambda img: state["page"] == "tower"),
            patch.object(BACK, "match_template_color", return_value=True),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(worker, "_ocr_area_items", side_effect=fake_ocr_low_core),
        ):
            self.assertTrue(worker.run(already_in_sanctuary=True, now=now))

        click_names = [n for n, _ in device.clicks]
        self.assertFalse(any(n.startswith("AlchemistCoreCell_") for n in click_names))
        self.assertFalse(any(n.startswith("AlchemistTab1CoreCraft_") for n in click_names))
        self.assertNotIn(POPUP_CONFIRM.name, click_names)
        self.assertFalse(is_weekly_charm_done_this_week(config, now=now))

        # 2) Both cards already at 0/4 -> writes WeeklyCharmLastDone directly after returning to sanctuary
        worker2, config2, device2 = self._make_worker(weekly_enable=True, update="18:00")
        state2 = {"page": "sanctuary"}
        device2.on_click = (
            lambda n, a: state2.__setitem__("page", "tower")
            if n == ALCHEMISTS_TOWER.name
            else (state2.__setitem__("page", "sanctuary") if n == BACK.name else None)
        )
        zero_cards = [
            ("上级装备强化石", (285, 385, 415, 412)),
            ("0/4", (264, 455, 301, 481)),
            ("上级饰品强化石", (573, 382, 704, 412)),
            ("0/4", (555, 455, 591, 481)),
        ]
        with (
            patch("tasks.sanctuary.alchemist_tower.server_time_offset", return_value=timedelta(0)),
            patch.object(SANCTUARY_CHECK, "match_template_color", side_effect=lambda img: state2["page"] == "sanctuary"),
            patch.object(WHITE_STAR, "match_template_luma", return_value=False),
            patch.object(ALCHEMISTS_TOWER, "match_template_color", side_effect=lambda img: state2["page"] == "sanctuary"),
            patch.object(ALCHEMISTS_TOWER_CHECK, "match_template_color", side_effect=lambda img: state2["page"] == "tower"),
            patch.object(BACK, "match_template_color", return_value=True),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(worker2, "_ocr_area_items", return_value=zero_cards),
        ):
            self.assertTrue(worker2.run(already_in_sanctuary=True, now=now))
        self.assertTrue(is_weekly_charm_done_this_week(config2, now=now))

    def test_monthly_gems_full_flow_181_over_84_and_month_reset(self):
        worker, config, device = self._make_worker(
            monthly_enable=True,
            gem_set="Speed",
            gem_stat="Speed",
            powder_floor=0,
            update="18:00",
        )
        dec29 = datetime(2026, 12, 29, 19, 30, 0)
        jan1_before = datetime(2027, 1, 1, 17, 55, 0)
        jan1_after = datetime(2027, 1, 1, 18, 5, 0)

        state: dict[str, Any] = {
            "page": "sanctuary",
            "powder": 181,
            "quota": 2,
            "set_selected": False,
            "stat_selected": False,
            "popup_open": False,
            "reward_open": False,
        }

        def on_click(name, area):
            # Assert NEVER clicks forbidden extract zone
            self.assertFalse(is_in_forbidden_extract_zone(area))
            if name == ALCHEMISTS_TOWER.name:
                state["page"] = "tower"
            elif name == BACK.name:
                state["page"] = "sanctuary"
            elif name == "AlchemistGemSet_Speed":
                state["set_selected"] = True
            elif name == "AlchemistGemStat_Speed":
                state["stat_selected"] = True
            elif name == "AlchemistGemCraftButton":
                state["popup_open"] = True
            elif name == POPUP_CONFIRM.name:
                state["popup_open"] = False
                state["reward_open"] = True
                state["powder"] -= 84
                state["quota"] -= 1
            elif name == TOUCH_TO_CLOSE.name:
                state["reward_open"] = False

        device.on_click = on_click

        def fake_ocr(area, name):
            if name.startswith("AlchemistConfirmFrame"):
                return [("确定炼制 上级速度转换石【速度套装】？", (360, 260, 820, 300))]
            rows = [
                ("331/360", (590, 22, 675, 48)),
                ("可萃取转换石炼制新转换石。各套装每月可炼制2次。", (170, 92, 520, 130)),
                ("所需材料", (295, 485, 390, 515)),
                (f"{state['powder']}/84", (590, 485, 660, 515)),
            ] + list(FIXTURE_TAB2_STAT_ROWS)
            # Live UI truth (06e -> 06f): set-only click keeps generic title 上级装备转换石;
            # full title 上级速度转换石【速度套装】 appears only after clicking stat too.
            if state["set_selected"] and state["stat_selected"]:
                rows.append(("上级速度转换石【速度套装】", (370, 402, 594, 424)))
                rows.append((f"{state['quota']}/2", (952, 652, 1016, 686)))
            elif state["set_selected"]:
                rows.append(("上级装备转换石", (416, 402, 548, 424)))
                rows.append((f"{state['quota']}/2", (952, 652, 1016, 686)))
            else:
                rows.append(("上级装备转换石", (416, 402, 548, 424)))
            return rows

        with (
            patch("tasks.sanctuary.alchemist_tower.server_time_offset", return_value=timedelta(0)),
            patch.object(SANCTUARY_CHECK, "match_template_color", side_effect=lambda img: state["page"] == "sanctuary"),
            patch.object(WHITE_STAR, "match_template_luma", return_value=False),
            patch.object(ALCHEMISTS_TOWER, "match_template_color", side_effect=lambda img: state["page"] == "sanctuary"),
            patch.object(ALCHEMISTS_TOWER_CHECK, "match_template_color", side_effect=lambda img: state["page"] == "tower"),
            patch.object(BACK, "match_template_color", return_value=True),
            patch.object(POPUP_CANCEL, "match_template_color", side_effect=lambda img: state["popup_open"]),
            patch.object(POPUP_CONFIRM, "match_template_color", side_effect=lambda img: state["popup_open"]),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", side_effect=lambda img: state["reward_open"]),
            patch.object(worker, "_ocr_area_items", side_effect=fake_ocr),
        ):
            self.assertTrue(worker.run(already_in_sanctuary=True, now=dec29))

            self.assertEqual(state["quota"], 0)
            self.assertEqual(state["powder"], 13)  # 181 - 84*2
            self.assertEqual(state["page"], "sanctuary")
            self.assertTrue(is_monthly_gem_done_this_month(config, now=dec29))
            self.assertTrue(is_monthly_gem_done_this_month(config, now=jan1_before))
            self.assertFalse(is_monthly_gem_done_this_month(config, now=jan1_after))

    def test_monthly_gems_insufficient_powder_skips_without_locking_month(self):
        worker, config, device = self._make_worker(
            monthly_enable=True,
            gem_set="Speed",
            gem_stat="Speed",
            powder_floor=20,
            update="18:00",
        )
        now = datetime(2026, 12, 29, 19, 30, 0)
        state = {"page": "sanctuary"}
        device.on_click = (
            lambda n, a: state.__setitem__("page", "tower")
            if n == ALCHEMISTS_TOWER.name
            else (state.__setitem__("page", "sanctuary") if n == BACK.name else None)
        )
        low_powder_ocr = [
            ("所需材料", (295, 485, 390, 515)),
            ("100/84", (590, 485, 660, 515)),  # 100 < 84 + 20 floor -> skip!
        ]
        with (
            patch("tasks.sanctuary.alchemist_tower.server_time_offset", return_value=timedelta(0)),
            patch.object(SANCTUARY_CHECK, "match_template_color", side_effect=lambda img: state["page"] == "sanctuary"),
            patch.object(ALCHEMISTS_TOWER, "match_template_color", side_effect=lambda img: state["page"] == "sanctuary"),
            patch.object(ALCHEMISTS_TOWER_CHECK, "match_template_color", side_effect=lambda img: state["page"] == "tower"),
            patch.object(BACK, "match_template_color", return_value=True),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(worker, "_ocr_area_items", return_value=low_powder_ocr),
        ):
            self.assertTrue(worker.run(already_in_sanctuary=True, now=now))

        click_names = [n for n, _ in device.clicks]
        self.assertNotIn("AlchemistGemCraftButton", click_names)
        self.assertNotIn(POPUP_CONFIRM.name, click_names)
        # Crucial invariant: insufficient powder MUST NOT lock out the entire month!
        self.assertFalse(is_monthly_gem_done_this_month(config, now=now))

    def test_security_redlines_forbidden_zone_bad_popups_unverified_set_and_takeover(self):
        # 1) _safe_click refuses forbidden extract zone & forbidden text
        worker, _config, device = self._make_worker(monthly_enable=True)
        self.assertFalse(worker._safe_click((704, 105, 793, 120), "ExtractTest"))
        self.assertFalse(worker._safe_click((650, 128, 845, 185), "ExtractTest2"))
        self.assertFalse(
            worker._safe_click((400, 400, 460, 440), "BadText", label_text="萃取转换石")
        )
        self.assertEqual(device.clicks, [])

        # 2) Confirm popup with skystone/extract/product mismatch cancels via POPUP_CANCEL only
        for bad_popup_text in (
            "是否消耗 100 天空石 炼制 上级装备强化石？",
            "是否消耗 1 魔罗戈拉 炼制 上级装备强化石？",
            "是否消耗 10 知识罐 炼制 上级装备强化石？",
            "确认萃取 速度转换石？",
            "确定炼制 错误产物？",
        ):
            w, _c, d = self._make_worker(weekly_enable=True)
            pop_state = {"open": True}
            d.on_click = (
                lambda n, a, s=pop_state: s.__setitem__("open", False)
                if n == POPUP_CANCEL.name
                else None
            )
            with (
                patch.object(POPUP_CONFIRM, "match_template_color", side_effect=lambda img, s=pop_state: s["open"]),
                patch.object(POPUP_CANCEL, "match_template_color", side_effect=lambda img, s=pop_state: s["open"]),
                patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
                patch.object(
                    w,
                    "_ocr_area_items",
                    side_effect=lambda area, name, s=pop_state, t=bad_popup_text: (
                        [(t, (360, 260, 820, 300))] if s["open"] else []
                    ),
                ),
            ):
                self.assertFalse(w._confirm_craft_popup_two_frames(("上级装备强化石",)))
            names = [n for n, _ in d.clicks]
            self.assertIn(POPUP_CANCEL.name, names)
            self.assertNotIn(POPUP_CONFIRM.name, names)

        # 3) Undismissable popup MUST raise RequestHumanTakeover
        w_stuck, _c_stuck, d_stuck = self._make_worker(weekly_enable=True)
        with (
            patch.object(POPUP_CANCEL, "match_template_color", return_value=True),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=True),
            patch.object(
                w_stuck,
                "_ocr_area_items",
                return_value=[("消耗 100 天空石", (360, 260, 700, 300))],
            ),
            self.assertRaises(RequestHumanTakeover),
        ):
            w_stuck._confirm_craft_popup_two_frames(("上级装备强化石",))
        self.assertNotIn(POPUP_CONFIRM.name, [n for n, _ in d_stuck.clicks])
        self.assertEqual(len(d_stuck.clicks), w_stuck.POPUP_CANCEL_MAX_CLICKS)

        # 4) Unverified selected set name -> refuses to click craft button (fail-closed)
        w_set, cfg_set, d_set = self._make_worker(monthly_enable=True, gem_set="Speed", gem_stat="Speed")
        st = {"page": "sanctuary"}
        d_set.on_click = (
            lambda n, a: st.__setitem__("page", "tower")
            if n == ALCHEMISTS_TOWER.name
            else (st.__setitem__("page", "sanctuary") if n == BACK.name else None)
        )
        wrong_set_ocr = [
            ("所需材料", (295, 485, 390, 515)),
            ("181/84", (590, 485, 660, 515)),
            ("反击套装 上级装备转换石", (360, 395, 620, 425)),  # Mismatch!
            ("本月可炼制 2/2", (380, 430, 560, 460)),
        ] + list(FIXTURE_TAB2_STAT_ROWS)
        with (
            patch("tasks.sanctuary.alchemist_tower.server_time_offset", return_value=timedelta(0)),
            patch.object(SANCTUARY_CHECK, "match_template_color", side_effect=lambda img: st["page"] == "sanctuary"),
            patch.object(ALCHEMISTS_TOWER, "match_template_color", side_effect=lambda img: st["page"] == "sanctuary"),
            patch.object(ALCHEMISTS_TOWER_CHECK, "match_template_color", side_effect=lambda img: st["page"] == "tower"),
            patch.object(BACK, "match_template_color", return_value=True),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(w_set, "_ocr_area_items", return_value=wrong_set_ocr),
        ):
            self.assertFalse(w_set.run(already_in_sanctuary=True, now=datetime(2026, 12, 29, 19, 30, 0)))
        self.assertNotIn("AlchemistGemCraftButton", [n for n, _ in d_set.clicks])
        self.assertFalse(is_monthly_gem_done_this_month(cfg_set, now=datetime(2026, 12, 29, 19, 30, 0)))

        # 5) Failed return to page_sanctuary MUST raise RequestHumanTakeover and NEVER persist stamp
        w_ret, cfg_ret, _d_ret = self._make_worker(weekly_enable=True)
        now = datetime(2026, 12, 29, 19, 30, 0)
        with (
            patch("tasks.sanctuary.alchemist_tower.server_time_offset", return_value=timedelta(0)),
            patch.object(w_ret, "_enter_alchemist_tower", return_value=True),
            patch.object(w_ret, "_run_weekly_charms", return_value=(True, True)),
            patch.object(w_ret, "_return_to_sanctuary", return_value=False),
            self.assertRaises(RequestHumanTakeover),
        ):
            w_ret.run(already_in_sanctuary=True, now=now)
        self.assertFalse(is_weekly_charm_done_this_week(cfg_ret, now=now))

    def test_defaults_disabled_config_schema_and_sanctuary_daily_zero_regression(self):
        updater = ConfigUpdater()
        fresh = updater.config_update({})
        alch = fresh["SanctuaryDaily"]["AlchemistTower"]
        self.assertIs(alch["WeeklyCharmEnable"], False)
        self.assertEqual(alch["DemandPlanPath"], "./log/alchemist_demand.json")
        self.assertEqual(alch["EquipmentCoreFloor"], 0)
        self.assertFalse(alch["ProtectedCoreSets"])
        self.assertIs(alch["MonthlyGemEnable"], False)
        self.assertEqual(alch["MonthlyGemSelectionMode"], "fixed")
        self.assertEqual(alch["MonthlyGemSet"], "Speed")
        self.assertEqual(alch["MonthlyGemStat"], "Speed")
        self.assertEqual(alch["GemPowderFloor"], 0)

        # Runtime stamps survive config_update (keepvalue: true)
        old = {
            "SanctuaryDaily": {
                "AlchemistTowerRuntime": {
                    "WeeklyCharmLastDone": "2026-12-29T19:00:00",
                    "MonthlyGemLastDone": "2026-12-29T19:05:00",
                    "MonthlyGemLastChecked": "2026-12-30T19:10:00",
                }
            }
        }
        updated = updater.config_update(old)
        self.assertEqual(
            updated["SanctuaryDaily"]["AlchemistTowerRuntime"]["WeeklyCharmLastDone"],
            datetime(2026, 12, 29, 19, 0, 0),
        )
        self.assertEqual(
            updated["SanctuaryDaily"]["AlchemistTowerRuntime"]["MonthlyGemLastDone"],
            datetime(2026, 12, 29, 19, 5, 0),
        )
        self.assertEqual(
            updated["SanctuaryDaily"]["AlchemistTowerRuntime"]["MonthlyGemLastChecked"],
            datetime(2026, 12, 30, 19, 10, 0),
        )

        # Hidden args hide sub-options when switches are off
        hidden = set(updater.iter_hidden_args(fresh))
        self.assertIn("SanctuaryDaily.AlchemistTower.DemandPlanPath", hidden)
        self.assertIn("SanctuaryDaily.AlchemistTower.EquipmentCoreFloor", hidden)
        self.assertIn("SanctuaryDaily.AlchemistTower.ProtectedCoreSets", hidden)
        self.assertIn("SanctuaryDaily.AlchemistTower.MonthlyGemSelectionMode", hidden)
        self.assertIn("SanctuaryDaily.AlchemistTower.MonthlyGemSet", hidden)
        self.assertIn("SanctuaryDaily.AlchemistTower.MonthlyGemStat", hidden)
        self.assertIn("SanctuaryDaily.AlchemistTower.GemPowderFloor", hidden)

        # Sanctuary.run_daily() with both switches off makes ZERO calls to run_alchemist_tower()
        sanctuary = Sanctuary.__new__(Sanctuary)
        sanctuary.config = cast(Any, _FakeConfig(weekly_enable=False, monthly_enable=False))
        sanctuary.device = cast(Any, _FakeDevice())
        with (
            patch.object(sanctuary, "_enter_sanctuary", return_value=True),
            patch.object(sanctuary, "_enter_daily", return_value=True),
            patch.object(sanctuary, "_daily_claim_rewards", return_value=False),
            patch.object(sanctuary, "_daily_next_run_target", return_value=None),
            patch.object(sanctuary, "_back_to_sanctuary", return_value=True),
            patch.object(sanctuary, "run_alchemist_tower") as tower_mock,
        ):
            self.assertTrue(sanctuary.run_daily())
        tower_mock.assert_not_called()

        # With WeeklyCharmEnable=True and undone -> calls run_alchemist_tower() once after returning to sanctuary
        sanctuary_on = Sanctuary.__new__(Sanctuary)
        sanctuary_on.config = cast(Any, _FakeConfig(weekly_enable=True, monthly_enable=False))
        sanctuary_on.device = cast(Any, _FakeDevice())
        with (
            patch.object(sanctuary_on, "_enter_sanctuary", return_value=True),
            patch.object(sanctuary_on, "_enter_daily", return_value=True),
            patch.object(sanctuary_on, "_daily_claim_rewards", return_value=False),
            patch.object(sanctuary_on, "_daily_next_run_target", return_value=None),
            patch.object(sanctuary_on, "_back_to_sanctuary", return_value=True),
            patch.object(sanctuary_on, "run_alchemist_tower", return_value=True) as tower_mock2,
        ):
            self.assertTrue(sanctuary_on.run_daily())
        tower_mock2.assert_called_once()

        # Mark helpers work cleanly
        now = datetime(2026, 12, 29, 19, 30, 0)
        mark_weekly_charm_done(sanctuary_on.config, now=now)
        mark_monthly_gem_done(sanctuary_on.config, now=now)
        self.assertTrue(is_weekly_charm_done_this_week(sanctuary_on.config, now=now))
        self.assertTrue(is_monthly_gem_done_this_month(sanctuary_on.config, now=now))

    def test_r1_adversarial_c3_confirm_rejects_wrong_set_random_and_non_craft_end_to_end(self):
        # End-to-end check on _confirm_craft_popup_two_frames using build_monthly_gem_confirm_rules
        required_groups, forbidden_kws = build_monthly_gem_confirm_rules("Speed")
        for popup_text in (
            "确定炼制 反击套装 上级装备转换石？",  # C3a
            "确定炼制 生命套装 随机能力值 转换石？",  # C3b
            "转换石背包已满，是否前往清理？",  # C3c
        ):
            w, _c, d = self._make_worker(monthly_enable=True, gem_set="Speed", gem_stat="Speed")
            pop_state = {"open": True}
            d.on_click = (
                lambda n, a, s=pop_state: s.__setitem__("open", False)
                if n == POPUP_CANCEL.name
                else None
            )
            with (
                patch.object(POPUP_CONFIRM, "match_template_color", side_effect=lambda img, s=pop_state: s["open"]),
                patch.object(POPUP_CANCEL, "match_template_color", side_effect=lambda img, s=pop_state: s["open"]),
                patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
                patch.object(
                    w,
                    "_ocr_area_items",
                    side_effect=lambda area, name, s=pop_state, t=popup_text: (
                        [(t, (340, 260, 860, 300))] if s["open"] else []
                    ),
                ),
            ):
                self.assertFalse(
                    w._confirm_craft_popup_two_frames(
                        required_keyword_groups=required_groups,
                        forbidden_extra_keywords=forbidden_kws,
                    )
                )
            names = [n for n, _ in d.clicks]
            self.assertIn(POPUP_CANCEL.name, names)
            self.assertNotIn(POPUP_CONFIRM.name, names)

    def test_r1_adversarial_c4_enter_timeout_after_click_must_return_or_takeover(self):
        # C4a: Click ALCHEMISTS_TOWER then timeout -> MUST call _return_to_sanctuary()
        w_ok, cfg_ok, d_ok = self._make_worker(weekly_enable=True)
        now = datetime(2026, 12, 29, 19, 30, 0)
        with (
            patch("tasks.sanctuary.alchemist_tower.server_time_offset", return_value=timedelta(0)),
            patch.object(SANCTUARY_CHECK, "match_template_color", return_value=False),
            patch.object(ALCHEMISTS_TOWER, "match_template_color", return_value=True),
            patch.object(ALCHEMISTS_TOWER_CHECK, "match_template_color", return_value=False),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(w_ok, "_ocr_area_items", return_value=[]),
            patch.object(w_ok, "_return_to_sanctuary", return_value=True) as ret_mock,
        ):
            self.assertFalse(w_ok.run(already_in_sanctuary=True, now=now))
        self.assertIn(ALCHEMISTS_TOWER.name, [n for n, _ in d_ok.clicks])
        ret_mock.assert_called_once()
        self.assertFalse(is_weekly_charm_done_this_week(cfg_ok, now=now))

        # C4b: Same timeout but _return_to_sanctuary() fails -> MUST raise RequestHumanTakeover
        w_fail, cfg_fail, _d_fail = self._make_worker(weekly_enable=True)
        with (
            patch("tasks.sanctuary.alchemist_tower.server_time_offset", return_value=timedelta(0)),
            patch.object(SANCTUARY_CHECK, "match_template_color", return_value=False),
            patch.object(ALCHEMISTS_TOWER, "match_template_color", return_value=True),
            patch.object(ALCHEMISTS_TOWER_CHECK, "match_template_color", return_value=False),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(w_fail, "_ocr_area_items", return_value=[]),
            patch.object(w_fail, "_return_to_sanctuary", return_value=False) as ret_fail_mock,
            self.assertRaises(RequestHumanTakeover),
        ):
            w_fail.run(already_in_sanctuary=True, now=now)
        ret_fail_mock.assert_called_once()
        self.assertFalse(is_weekly_charm_done_this_week(cfg_fail, now=now))

    def test_r1_adversarial_c5a_c5b_reward_overlay_confirm_and_stuck_cap(self):
        # C5a: Single-button POPUP_CONFIRM during reward overlay MUST NOT return True or click confirm
        w_confirm, _c1, d_confirm = self._make_worker(weekly_enable=True)
        with (
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=True),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(w_confirm, "_ocr_area_items", return_value=[("是否购买礼包？", (360, 260, 700, 300))]),
            self.assertRaises(RequestHumanTakeover),
        ):
            w_confirm._dismiss_safe_reward_overlay()
        self.assertNotIn(POPUP_CONFIRM.name, [n for n, _ in d_confirm.clicks])

        # C5b-1: Default throttled stuck TOUCH_TO_CLOSE MUST NOT spam-click and MUST return False
        w_throttled, _cfg_t, d_throttled = self._make_worker(weekly_enable=True)
        with (
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=True),
            patch.object(w_throttled, "_ocr_area_items", return_value=[("获得 上级装备强化石", (400, 300, 700, 340))]),
        ):
            res_throttled = w_throttled._dismiss_safe_reward_overlay()
        self.assertFalse(res_throttled)
        self.assertGreaterEqual(len(d_throttled.clicks), 1)
        self.assertLessEqual(len(d_throttled.clicks), w_throttled.REWARD_OVERLAY_MAX_CLICKS)

        # C5b-2: Unthrottled stuck TOUCH_TO_CLOSE MUST hit exact click cap == 4 and return False
        w_stuck, cfg_stuck, d_stuck = self._make_worker(weekly_enable=True)
        w_stuck.REWARD_OVERLAY_CLICK_INTERVAL_SECONDS = 0.0
        t0 = time.perf_counter()
        with (
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=True),
            patch.object(w_stuck, "_ocr_area_items", return_value=[("获得 上级装备强化石", (400, 300, 700, 340))]),
        ):
            res = w_stuck._dismiss_safe_reward_overlay()
        elapsed = time.perf_counter() - t0
        self.assertFalse(res)
        self.assertEqual(len(d_stuck.clicks), w_stuck.REWARD_OVERLAY_MAX_CLICKS)
        self.assertLess(elapsed, 1.0)
        self.assertFalse(is_weekly_charm_done_this_week(cfg_stuck, now=datetime(2026, 12, 29, 19, 30, 0)))

    def test_r1_adversarial_c6_stuck_ocr_only_blocking_overlay_raises_takeover(self):
        # C6: OCR-only blocking overlay with forbidden text + OCR '取消' remains visible -> retry 3x & raise
        w, _c, d = self._make_worker(weekly_enable=True)
        stuck_ocr = [
            ("消耗 100 天空石 立即完成", (360, 260, 720, 300)),
            ("取消", (420, 440, 520, 480)),
        ]
        with (
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=True),
            patch.object(w, "_ocr_area_items", return_value=stuck_ocr),
            self.assertRaises(RequestHumanTakeover),
        ):
            w._dismiss_safe_reward_overlay()
        ocr_cancel_clicks = [n for n, _ in d.clicks if n == "AlchemistPopupCancelOcr"]
        self.assertEqual(len(ocr_cancel_clicks), w.POPUP_CANCEL_MAX_CLICKS)
        self.assertNotIn(POPUP_CONFIRM.name, [n for n, _ in d.clicks])
        self.assertNotIn(TOUCH_TO_CLOSE.name, [n for n, _ in d.clicks])

    def test_r1_adversarial_c7_weekly_abort_skips_monthly_and_returns_safely(self):
        # C7: Weekly abnormal abort (False, False) MUST skip _run_monthly_gems and never write monthly stamp
        w, cfg, d = self._make_worker(
            weekly_enable=True,
            monthly_enable=True,
            gem_set="Speed",
            gem_stat="Speed",
        )
        now = datetime(2026, 12, 29, 19, 30, 0)
        with (
            patch("tasks.sanctuary.alchemist_tower.server_time_offset", return_value=timedelta(0)),
            patch.object(w, "_enter_alchemist_tower", return_value=True),
            patch.object(w, "_run_weekly_charms", return_value=(False, False)),
            patch.object(w, "_run_monthly_gems", return_value=(True, True)) as monthly_mock,
            patch.object(w, "_return_to_sanctuary", return_value=True) as ret_mock,
        ):
            res = w.run(already_in_sanctuary=True, now=now)
        self.assertFalse(res)
        monthly_mock.assert_not_called()
        ret_mock.assert_called_once()
        self.assertNotIn("AlchemistTabGem", [n for n, _ in d.clicks])
        self.assertFalse(is_weekly_charm_done_this_week(cfg, now=now))
        self.assertFalse(is_monthly_gem_done_this_month(cfg, now=now))

        # When weekly succeeds cleanly (True, False) but we are no longer in tower, monthly is also skipped
        w2, cfg2, _d2 = self._make_worker(weekly_enable=True, monthly_enable=True)
        with (
            patch("tasks.sanctuary.alchemist_tower.server_time_offset", return_value=timedelta(0)),
            patch.object(w2, "_enter_alchemist_tower", return_value=True),
            patch.object(w2, "_run_weekly_charms", return_value=(True, False)),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(w2, "_is_in_alchemist_tower", return_value=False),
            patch.object(w2, "_run_monthly_gems", return_value=(True, True)) as monthly_mock2,
            patch.object(w2, "_return_to_sanctuary", return_value=True) as ret_mock2,
        ):
            self.assertFalse(w2.run(already_in_sanctuary=True, now=now))
        monthly_mock2.assert_not_called()
        ret_mock2.assert_called_once()
        self.assertFalse(is_monthly_gem_done_this_month(cfg2, now=now))

    def test_r1_p2_2_weekly_core_stock_bounded_short_poll_waits_for_delayed_render(self):
        # Simulate slow emulator: first 2 polls return empty OCR, 3rd poll returns equipment core stock
        w, _cfg, _d = self._make_worker(weekly_enable=True)
        poll_calls = {"n": 0}

        def delayed_ocr(area, name):
            poll_calls["n"] += 1
            if poll_calls["n"] < 3:
                return []
            return [("装备根源", (380, 420, 480, 450)), ("500/80", (520, 420, 620, 450))]

        t0 = time.perf_counter()
        with (
            patch.object(POPUP_CONFIRM, "match_template_color", side_effect=lambda img: poll_calls["n"] >= 2),
            patch.object(POPUP_CANCEL, "match_template_color", side_effect=lambda img: poll_calls["n"] >= 2),
            patch.object(w, "_ocr_area_items", side_effect=delayed_ocr),
        ):
            counter = w._poll_equipment_core_counter()
        self.assertEqual(counter, (500, 80))
        self.assertEqual(poll_calls["n"], 3)
        self.assertLess(time.perf_counter() - t0, 1.0)

    def test_a1_tab1_core_select_pure_parsers_floor_guard_and_forbidden_zone(self):
        # Live 06d OCR layout snapshot (desensitized)
        ocr_06d = [
            ("萃取装备", (652, 90, 844, 136)),
            ("上级装备强化石", (416, 402, 548, 424)),
            ("所需材料", (302, 484, 378, 516)),
            ("0/400", (606, 484, 660, 516)),
            ("每次需要100个根源材料", (400, 670, 578, 692)),
            ("持有材料", (900, 82, 976, 106)),
            ("登记最大数量", (1140, 82, 1256, 106)),
            ("3,264", (905, 250, 965, 275)),
            ("2,915", (1000, 250, 1060, 275)),
            ("927", (1185, 250, 1245, 275)),
            # Fake number inside FORBIDDEN_EXTRACT_ZONE must be strictly ignored
            ("9,999", (700, 180, 760, 200)),
            ("炼制0次", (1110, 655, 1185, 685)),
        ]
        self.assertTrue(is_tab1_core_select_page(ocr_06d))
        self.assertFalse(is_tab1_core_select_page(FIXTURE_06B_ALCHEMIST_OCR))
        self.assertEqual(parse_tab1_core_needed_counter(ocr_06d), (0, 400))
        self.assertEqual(parse_tab1_craft_times_button(ocr_06d), (0, (1110, 655, 1185, 685)))

        cells = parse_tab1_core_stock_cells(ocr_06d)
        self.assertEqual([s for s, _ in cells], [3264, 2915, 927])
        for _, box in cells:
            self.assertFalse(is_in_forbidden_extract_zone(box))

        # Floor == 0: stock >= 100 selects highest cell even under register_max_checked=True
        st, box, stock = select_safe_core_cell(
            [(250, (905, 250, 965, 275))], needed_max=400, floor=0, register_max_checked=True
        )
        self.assertEqual((st, stock), ("ok", 250))
        self.assertEqual(box, (905, 250, 965, 275))

        # Floor > 0 & register_max_checked=True: stock=450 < 400+100 MUST fail-closed (no floor breach)
        st, box, stock = select_safe_core_cell(
            [(450, (905, 250, 965, 275))], needed_max=400, floor=100, register_max_checked=True
        )
        self.assertEqual(st, "floor_protected_register_max")
        self.assertIsNone(box)
        self.assertEqual(stock, 450)

        # Floor > 0 & register_max_checked=True: stock=500 >= 400+100 is safe
        st, box, stock = select_safe_core_cell(
            [(500, (905, 250, 965, 275))], needed_max=400, floor=100, register_max_checked=True
        )
        self.assertEqual((st, stock), ("ok", 500))
        self.assertIsNotNone(box)

        # Floor > 0 & register_max_checked=False: stock=250 >= 100+100 is safe for single craft
        st, box, stock = select_safe_core_cell(
            [(250, (905, 250, 965, 275))], needed_max=400, floor=100, register_max_checked=False
        )
        self.assertEqual((st, stock), ("ok", 250))
        self.assertIsNotNone(box)

        # Cell inside FORBIDDEN_EXTRACT_ZONE is rejected even if passed directly
        st, box, _ = select_safe_core_cell(
            [(9999, (700, 120, 780, 160))], needed_max=400, floor=0, register_max_checked=True
        )
        self.assertEqual(st, "no_cells")
        self.assertIsNone(box)

    def test_a1_tab1_direct_result_without_confirm_popup_completes_cleanly(self):
        worker, config, device = self._make_worker(weekly_enable=True, core_floor=0, update="18:00")
        now = datetime(2026, 12, 30, 12, 0, 0)
        state: dict[str, Any] = {
            "page": "sanctuary",
            "subpage": "tab1_cards",
            "eq_rem": 4,
            "acc_rem": 0,
            "core_selected": False,
            "reward_open": False,
        }

        def on_click(name, area):
            self.assertFalse(is_in_forbidden_extract_zone(area))
            if name == ALCHEMISTS_TOWER.name:
                state["page"] = "tower"
            elif name == BACK.name:
                state["page"] = "sanctuary"
            elif name == "AlchemistWeeklyCraft_equipment_charm":
                state["subpage"] = "core_select"
            elif name.startswith("AlchemistCoreCell_"):
                state["core_selected"] = True
            elif name == "AlchemistTab1CoreCraft_equipment_charm":
                # Direct animation -> TOUCH_TO_CLOSE without POPUP_CONFIRM
                state["reward_open"] = True
                state["eq_rem"] = 0
                state["subpage"] = "tab1_cards"
            elif name == TOUCH_TO_CLOSE.name:
                state["reward_open"] = False

        device.on_click = on_click

        def fake_ocr(area, name):
            if name == "AlchemistTab1Cards":
                return [
                    ("上级装备强化石", (285, 385, 415, 412)),
                    (f"{state['eq_rem']}/4", (264, 455, 301, 481)),
                    ("炼制", (360, 452, 408, 481)),
                    ("上级饰品强化石", (573, 382, 704, 412)),
                    ("0/4", (555, 455, 591, 481)),
                ]
            if name in ("AlchemistTab1CorePage", "AlchemistTab1CoreSelected"):
                needed = "400/400" if state["core_selected"] else "0/400"
                btn = "炼制4次" if state["core_selected"] else "炼制0次"
                return [
                    ("持有材料", (900, 82, 976, 106)),
                    ("登记最大数量", (1140, 82, 1256, 106)),
                    ("所需材料", (302, 484, 378, 516)),
                    (needed, (606, 484, 660, 516)),
                    ("每次需要100个根源材料", (400, 670, 578, 692)),
                    ("3,264", (905, 250, 965, 275)),
                    (btn, (1110, 655, 1185, 685)),
                ]
            if name == "AlchemistRewardOverlay":
                return [("获得 上级装备强化石 x4", (400, 300, 720, 340))]
            return []

        with (
            patch("tasks.sanctuary.alchemist_tower.server_time_offset", return_value=timedelta(0)),
            patch.object(SANCTUARY_CHECK, "match_template_color", side_effect=lambda img: state["page"] == "sanctuary"),
            patch.object(WHITE_STAR, "match_template_luma", return_value=False),
            patch.object(ALCHEMISTS_TOWER, "match_template_color", side_effect=lambda img: state["page"] == "sanctuary"),
            patch.object(ALCHEMISTS_TOWER_CHECK, "match_template_color", side_effect=lambda img: state["page"] == "tower"),
            patch.object(BACK, "match_template_color", return_value=True),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", side_effect=lambda img: state["reward_open"]),
            patch.object(worker, "_ocr_area_items", side_effect=fake_ocr),
        ):
            self.assertTrue(worker.run(already_in_sanctuary=True, now=now))

        click_names = [n for n, _ in device.clicks]
        self.assertIn("AlchemistCoreCell_3264", click_names)
        self.assertIn("AlchemistTab1CoreCraft_equipment_charm", click_names)
        self.assertIn(TOUCH_TO_CLOSE.name, click_names)
        self.assertNotIn(POPUP_CONFIRM.name, click_names)
        self.assertTrue(is_weekly_charm_done_this_week(config, now=now))

    def test_a2_tab2_dual_title_verification_and_bottom_right_quota(self):
        # 06e: set-only leaves generic title -> MUST fail dual verification
        self.assertFalse(
            verify_selected_gem_title(
                [("上级装备转换石", (416, 402, 548, 424))],
                "Speed",
                "Speed",
            )
        )
        # 06f: both set & stat -> exact match passes
        self.assertTrue(
            verify_selected_gem_title(
                [("上级速度转换石【速度套装】", (370, 402, 594, 424))],
                "Speed",
                "Speed",
            )
        )
        # Wrong set with matching stat -> fail-closed
        self.assertFalse(
            verify_selected_gem_title(
                [("上级速度转换石【反击套装】", (370, 402, 594, 424))],
                "Speed",
                "Speed",
            )
        )
        # Wrong stat with matching set -> fail-closed (bracketed 【速度套装】 must NOT spoof Speed stat!)
        self.assertFalse(
            verify_selected_gem_title(
                [("上级攻击力转换石【速度套装】", (370, 402, 594, 424))],
                "Speed",
                "Speed",
            )
        )
        # Flat vs percent strictness on full title
        self.assertTrue(
            verify_selected_gem_title(
                [("上级攻击力(%)转换石【速度套装】", (350, 402, 620, 424))],
                "Speed",
                "AttackPercent",
            )
        )
        self.assertFalse(
            verify_selected_gem_title(
                [("上级攻击力(%)转换石【速度套装】", (350, 402, 620, 424))],
                "Speed",
                "AttackFlat",
            )
        )
        self.assertFalse(
            verify_selected_gem_title(
                [("上级攻击力转换石【速度套装】", (350, 402, 620, 424))],
                "Speed",
                "AttackPercent",
            )
        )
        # Random is permanently rejected
        self.assertFalse(
            verify_selected_gem_title(
                [("上级随机转换石【速度套装】", (370, 402, 594, 424))],
                "Speed",
                "Speed",
            )
        )
        # Bottom-right 2/2 capsule on live 06e/06f layout is parsed accurately
        self.assertEqual(
            parse_monthly_gem_set_quota(
                [
                    ("各套装每月可炼制2次。", (135, 100, 380, 124)),
                    ("所需材料", (302, 484, 378, 516)),
                    ("181/84", (596, 484, 658, 516)),
                    ("1/2", (952, 652, 1016, 686)),
                    ("炼制", (1100, 652, 1180, 686)),
                ]
            ),
            (1, 2),
        )

    def test_a2_tab2_wrong_stat_title_blocks_craft_fail_closed(self):
        worker, config, device = self._make_worker(
            monthly_enable=True,
            gem_set="Speed",
            gem_stat="Speed",
            powder_floor=0,
            update="18:00",
        )
        state = {"page": "sanctuary"}
        device.on_click = (
            lambda n, a: state.__setitem__("page", "tower")
            if n == ALCHEMISTS_TOWER.name
            else (state.__setitem__("page", "sanctuary") if n == BACK.name else None)
        )
        # Set matches Speed, but center title shows AttackFlat -> MUST refuse craft
        wrong_stat_ocr = [
            ("所需材料", (302, 484, 378, 516)),
            ("181/84", (596, 484, 658, 516)),
            ("上级攻击力转换石【速度套装】", (370, 402, 594, 424)),
            ("2/2", (952, 652, 1016, 686)),
        ] + list(FIXTURE_TAB2_STAT_ROWS)
        with (
            patch("tasks.sanctuary.alchemist_tower.server_time_offset", return_value=timedelta(0)),
            patch.object(SANCTUARY_CHECK, "match_template_color", side_effect=lambda img: state["page"] == "sanctuary"),
            patch.object(WHITE_STAR, "match_template_luma", return_value=False),
            patch.object(ALCHEMISTS_TOWER, "match_template_color", side_effect=lambda img: state["page"] == "sanctuary"),
            patch.object(ALCHEMISTS_TOWER_CHECK, "match_template_color", side_effect=lambda img: state["page"] == "tower"),
            patch.object(BACK, "match_template_color", return_value=True),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(worker, "_ocr_area_items", return_value=wrong_stat_ocr),
        ):
            self.assertFalse(worker.run(already_in_sanctuary=True, now=datetime(2026, 12, 30, 12, 0, 0)))
        click_names = [n for n, _ in device.clicks]
        self.assertIn("AlchemistGemSet_Speed", click_names)
        self.assertIn("AlchemistGemStat_Speed", click_names)
        self.assertNotIn("AlchemistGemCraftButton", click_names)
        self.assertFalse(is_monthly_gem_done_this_month(config, now=datetime(2026, 12, 30, 12, 0, 0)))

    def test_a3_return_to_sanctuary_interval_and_stops_immediately_on_page_main(self):
        # Back interval must be >= 2.0s to avoid double-BACK overshoot
        self.assertGreaterEqual(RETURN_SANCTUARY_BACK_INTERVAL_SECONDS, 2.0)

        # Already on page_main -> ZERO BACK clicks (never clicks top-left player avatar!)
        worker, _cfg, device = self._make_worker(weekly_enable=True)
        with (
            patch.object(SANCTUARY_CHECK, "match_template_color", return_value=False),
            patch.object(WHITE_STAR, "match_template_luma", return_value=True),
            patch.object(POPUP_OVERLAY, "match_color", return_value=True),
            patch.object(BACK, "match_template_color", return_value=True),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
        ):
            self.assertTrue(worker._return_to_sanctuary())
        self.assertEqual(worker._last_return_page, "page_main")
        self.assertEqual(device.clicks, [])

        # Overshoot after 1 BACK click -> immediately stops on page_main with exactly 1 BACK click
        worker2, _cfg2, device2 = self._make_worker(weekly_enable=True)
        st = {"page": "tower"}
        device2.on_click = lambda n, a: st.__setitem__("page", "main") if n == BACK.name else None
        with (
            patch.object(SANCTUARY_CHECK, "match_template_color", return_value=False),
            patch.object(WHITE_STAR, "match_template_luma", side_effect=lambda img: st["page"] == "main"),
            patch.object(POPUP_OVERLAY, "match_color", side_effect=lambda img, threshold=30: st["page"] == "main"),
            patch.object(BACK, "match_template_color", return_value=True),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
        ):
            self.assertTrue(worker2._return_to_sanctuary())
        self.assertEqual(worker2._last_return_page, "page_main")
        self.assertEqual(len(device2.clicks), 1)

        # Sanctuary.run_alchemist_tower: ensure_sanctuary=False accepts page_main; True navigates back
        sanc = Sanctuary.__new__(Sanctuary)
        sanc.config = cast(Any, _FakeConfig(weekly_enable=True))
        sanc.device = cast(Any, _FakeDevice())

        class _FakeTowerMain:
            def __init__(self, config, device=None, task="SanctuaryDaily"):
                self._last_return_page = "page_main"

            def run(self, *, already_in_sanctuary=True, now=None):
                return True

        with (
            patch("tasks.sanctuary.sanctuary.AlchemistTower", _FakeTowerMain),
            patch.object(sanc, "ui_goto") as goto_mock,
        ):
            self.assertTrue(sanc.run_alchemist_tower(ensure_sanctuary=False))
            goto_mock.assert_not_called()
            self.assertTrue(sanc.run_alchemist_tower(ensure_sanctuary=True))
            goto_mock.assert_called_once_with(page_sanctuary)

    def test_r1_p1_2_direct_complete_ignores_static_top_bar_blocks_fragment_fp_and_spend(self):
        tab1_top_bar = [
            ("萃取装备", (709, 100, 788, 123)),
            ("使用萃取装备获得的装备根源，可获得强化石。", (179, 93, 531, 116)),
        ]
        tab2_top_bar = [
            ("萃取转换石", (701, 100, 797, 123)),
            ("可萃取转换石炼制新转换石。各套装每月可炼制2次。", (170, 92, 520, 130)),
        ]

        # A1: Tab 1 direct completion via quota drop (4/4 -> 0/4) succeeds even with static top bar
        w1, cfg1, d1 = self._make_worker(weekly_enable=True, core_floor=0, update="18:00")
        now = datetime(2026, 12, 30, 12, 0, 0)
        st1: dict[str, Any] = {
            "page": "sanctuary",
            "subpage": "tab1_cards",
            "eq_rem": 4,
            "core_selected": False,
        }

        def on_click_1(name, area):
            self.assertFalse(is_in_forbidden_extract_zone(area))
            if name == ALCHEMISTS_TOWER.name:
                st1["page"] = "tower"
            elif name == BACK.name:
                st1["page"] = "sanctuary"
            elif name == "AlchemistWeeklyCraft_equipment_charm":
                st1["subpage"] = "core_select"
            elif name.startswith("AlchemistCoreCell_"):
                st1["core_selected"] = True
            elif name == "AlchemistTab1CoreCraft_equipment_charm":
                st1["eq_rem"] = 0
                st1["subpage"] = "tab1_cards"

        d1.on_click = on_click_1

        def ocr_1(area, name):
            if area == TAB1_CARDS_AREA:
                if st1["subpage"] != "tab1_cards":
                    return list(tab1_top_bar)
                return list(tab1_top_bar) + [
                    ("上级装备强化石", (285, 385, 415, 412)),
                    (f"{st1['eq_rem']}/4", (264, 455, 301, 481)),
                    ("炼制", (360, 452, 408, 481)),
                    ("上级饰品强化石", (573, 382, 704, 412)),
                    ("0/4", (555, 455, 591, 481)),
                ]
            if area == POPUP_TEXT_AREA:
                # Even if a mock ignores area crop and returns static top bar, y <= 155 is filtered
                return list(tab1_top_bar)
            needed = "400/400" if st1["core_selected"] else "0/400"
            btn = "炼制4次" if st1["core_selected"] else "炼制0次"
            return list(tab1_top_bar) + [
                ("持有材料", (900, 82, 976, 106)),
                ("登记最大数量", (1140, 82, 1256, 106)),
                ("所需材料", (302, 484, 378, 516)),
                (needed, (606, 484, 660, 516)),
                ("每次需要100个根源材料", (400, 670, 578, 692)),
                ("3,264", (905, 250, 965, 275)),
                (btn, (1110, 655, 1185, 685)),
            ]

        with (
            patch("tasks.sanctuary.alchemist_tower.server_time_offset", return_value=timedelta(0)),
            patch.object(SANCTUARY_CHECK, "match_template_color", side_effect=lambda img: st1["page"] == "sanctuary"),
            patch.object(WHITE_STAR, "match_template_luma", return_value=False),
            patch.object(ALCHEMISTS_TOWER, "match_template_color", side_effect=lambda img: st1["page"] == "sanctuary"),
            patch.object(ALCHEMISTS_TOWER_CHECK, "match_template_color", side_effect=lambda img: st1["page"] == "tower"),
            patch.object(BACK, "match_template_color", return_value=True),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(w1, "_ocr_area_items", side_effect=ocr_1),
        ):
            self.assertTrue(w1.run(already_in_sanctuary=True, now=now))
        self.assertTrue(is_weekly_charm_done_this_week(cfg1, now=now))

        # A2: Broken top-bar fragment "可获得强化石。" (y=93..116) MUST NOT false-positive complete!
        w2, cfg2, d2 = self._make_worker(weekly_enable=True, core_floor=0, update="18:00")
        w2.CONFIRM_WAIT_MAX_POLLS = 2
        w2.TAB1_EXIT_MAX_POLLS = 2
        st2 = {"page": "sanctuary", "subpage": "tab1_cards", "core_selected": False}

        def on_click_2(name, area):
            if name == ALCHEMISTS_TOWER.name:
                st2["page"] = "tower"
            elif name == BACK.name:
                if st2["subpage"] == "core_select":
                    st2["subpage"] = "tab1_cards"
                else:
                    st2["page"] = "sanctuary"
            elif name == "AlchemistWeeklyCraft_equipment_charm":
                st2["subpage"] = "core_select"
            elif name.startswith("AlchemistCoreCell_"):
                st2["core_selected"] = True

        d2.on_click = on_click_2

        def ocr_2(area, name):
            if area == TAB1_CARDS_AREA:
                if st2["subpage"] != "tab1_cards":
                    return [("可获得强化石。", (410, 93, 531, 116))]
                return [
                    ("可获得强化石。", (410, 93, 531, 116)),
                    ("上级装备强化石", (285, 385, 415, 412)),
                    ("4/4", (264, 455, 301, 481)),
                    ("炼制", (360, 452, 408, 481)),
                    ("上级饰品强化石", (573, 382, 704, 412)),
                    ("0/4", (555, 455, 591, 481)),
                ]
            if area == POPUP_TEXT_AREA:
                return [("可获得强化石。", (410, 93, 531, 116))]
            needed = "400/400" if st2["core_selected"] else "0/400"
            btn = "炼制4次" if st2["core_selected"] else "炼制0次"
            return [
                ("可获得强化石。", (410, 93, 531, 116)),
                ("持有材料", (900, 82, 976, 106)),
                ("登记最大数量", (1140, 82, 1256, 106)),
                ("所需材料", (302, 484, 378, 516)),
                (needed, (606, 484, 660, 516)),
                ("每次需要100个根源材料", (400, 670, 578, 692)),
                ("3,264", (905, 250, 965, 275)),
                (btn, (1110, 655, 1185, 685)),
            ]

        with (
            patch("tasks.sanctuary.alchemist_tower.server_time_offset", return_value=timedelta(0)),
            patch.object(SANCTUARY_CHECK, "match_template_color", side_effect=lambda img: st2["page"] == "sanctuary"),
            patch.object(WHITE_STAR, "match_template_luma", return_value=False),
            patch.object(ALCHEMISTS_TOWER, "match_template_color", side_effect=lambda img: st2["page"] == "sanctuary"),
            patch.object(ALCHEMISTS_TOWER_CHECK, "match_template_color", side_effect=lambda img: st2["page"] == "tower"),
            patch.object(BACK, "match_template_color", return_value=True),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(w2, "_ocr_area_items", side_effect=ocr_2),
        ):
            self.assertFalse(w2.run(already_in_sanctuary=True, now=now))
        self.assertFalse(is_weekly_charm_done_this_week(cfg2, now=now))

        # A3: Forbidden spend inside POPUP_TEXT_AREA (y >= 160) MUST fail-closed even if "获得" appears
        w3, cfg3, d3 = self._make_worker(weekly_enable=True, core_floor=0, update="18:00")
        w3.CONFIRM_WAIT_MAX_POLLS = 2
        w3.TAB1_EXIT_MAX_POLLS = 2
        st3 = {"page": "sanctuary", "subpage": "tab1_cards", "core_selected": False, "crafted": False}

        def on_click_3(name, area):
            if name == ALCHEMISTS_TOWER.name:
                st3["page"] = "tower"
            elif name == BACK.name:
                if st3["subpage"] == "core_select":
                    st3["subpage"] = "tab1_cards"
                else:
                    st3["page"] = "sanctuary"
            elif name == "AlchemistWeeklyCraft_equipment_charm":
                st3["subpage"] = "core_select"
            elif name.startswith("AlchemistCoreCell_"):
                st3["core_selected"] = True
            elif name == "AlchemistTab1CoreCraft_equipment_charm":
                st3["crafted"] = True

        d3.on_click = on_click_3

        def ocr_3(area, name):
            if area == POPUP_TEXT_AREA and st3["crafted"]:
                return [
                    ("消耗 100 天空石", (360, 220, 700, 260)),
                    ("获得 上级装备强化石 x4", (400, 300, 720, 340)),
                ]
            if area == TAB1_CARDS_AREA:
                if st3["subpage"] != "tab1_cards":
                    return []
                return [
                    ("上级装备强化石", (285, 385, 415, 412)),
                    ("4/4", (264, 455, 301, 481)),
                    ("炼制", (360, 452, 408, 481)),
                    ("上级饰品强化石", (573, 382, 704, 412)),
                    ("0/4", (555, 455, 591, 481)),
                ]
            needed = "400/400" if st3["core_selected"] else "0/400"
            btn = "炼制4次" if st3["core_selected"] else "炼制0次"
            return [
                ("持有材料", (900, 82, 976, 106)),
                ("登记最大数量", (1140, 82, 1256, 106)),
                ("所需材料", (302, 484, 378, 516)),
                (needed, (606, 484, 660, 516)),
                ("每次需要100个根源材料", (400, 670, 578, 692)),
                ("3,264", (905, 250, 965, 275)),
                (btn, (1110, 655, 1185, 685)),
            ]

        with (
            patch("tasks.sanctuary.alchemist_tower.server_time_offset", return_value=timedelta(0)),
            patch.object(SANCTUARY_CHECK, "match_template_color", side_effect=lambda img: st3["page"] == "sanctuary"),
            patch.object(WHITE_STAR, "match_template_luma", return_value=False),
            patch.object(ALCHEMISTS_TOWER, "match_template_color", side_effect=lambda img: st3["page"] == "sanctuary"),
            patch.object(ALCHEMISTS_TOWER_CHECK, "match_template_color", side_effect=lambda img: st3["page"] == "tower"),
            patch.object(BACK, "match_template_color", return_value=True),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(w3, "_ocr_area_items", side_effect=ocr_3),
        ):
            self.assertFalse(w3.run(already_in_sanctuary=True, now=now))
        self.assertFalse(is_weekly_charm_done_this_week(cfg3, now=now))

        # B1: Tab 2 direct completion via quota drop (2/2 -> 1/2 -> 0/2) works with static "萃取转换石"
        w4, cfg4, d4 = self._make_worker(
            monthly_enable=True,
            gem_set="Counter",
            gem_stat="Speed",
            powder_floor=0,
            update="18:00",
        )
        st4: dict[str, Any] = {
            "page": "sanctuary",
            "powder": 181,
            "quota": 2,
            "set_selected": False,
            "stat_selected": False,
        }

        def on_click_4(name, area):
            self.assertFalse(is_in_forbidden_extract_zone(area))
            if name == ALCHEMISTS_TOWER.name:
                st4["page"] = "tower"
            elif name == BACK.name:
                st4["page"] = "sanctuary"
            elif name == "AlchemistGemSet_Counter":
                st4["set_selected"] = True
            elif name == "AlchemistGemStat_Speed":
                st4["stat_selected"] = True
            elif name == "AlchemistGemCraftButton":
                st4["powder"] -= 84
                st4["quota"] -= 1

        d4.on_click = on_click_4

        def ocr_4(area, name):
            if area == POPUP_TEXT_AREA:
                return list(tab2_top_bar)
            if area == TAB2_QUOTA_BUTTON_AREA:
                return list(tab2_top_bar) + [(f"{st4['quota']}/2", (968, 659, 1004, 684))]
            rows = list(tab2_top_bar) + [
                ("所需材料", (295, 485, 390, 515)),
                (f"{st4['powder']}/84", (590, 485, 660, 515)),
            ] + list(FIXTURE_TAB2_STAT_ROWS)
            if st4["set_selected"] and st4["stat_selected"]:
                rows.append(("上级速度转换石【反击套装】", (370, 402, 594, 424)))
                rows.append((f"{st4['quota']}/2", (968, 659, 1004, 684)))
            elif st4["set_selected"]:
                rows.append(("上级装备转换石", (416, 402, 548, 424)))
                rows.append((f"{st4['quota']}/2", (968, 659, 1004, 684)))
            return rows

        with (
            patch("tasks.sanctuary.alchemist_tower.server_time_offset", return_value=timedelta(0)),
            patch.object(SANCTUARY_CHECK, "match_template_color", side_effect=lambda img: st4["page"] == "sanctuary"),
            patch.object(WHITE_STAR, "match_template_luma", return_value=False),
            patch.object(ALCHEMISTS_TOWER, "match_template_color", side_effect=lambda img: st4["page"] == "sanctuary"),
            patch.object(ALCHEMISTS_TOWER_CHECK, "match_template_color", side_effect=lambda img: st4["page"] == "tower"),
            patch.object(BACK, "match_template_color", return_value=True),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(w4, "_ocr_area_items", side_effect=ocr_4),
        ):
            self.assertTrue(w4.run(already_in_sanctuary=True, now=now))
        self.assertEqual(st4["quota"], 0)
        self.assertTrue(is_monthly_gem_done_this_month(cfg4, now=now))

        # B2: Tab 2 direct complete fails closed if forbidden spend appears in POPUP_TEXT_AREA (y >= 160)
        w5, cfg5, d5 = self._make_worker(
            monthly_enable=True,
            gem_set="Counter",
            gem_stat="Speed",
            powder_floor=0,
            update="18:00",
        )
        w5.CONFIRM_WAIT_MAX_POLLS = 2
        st5 = {"page": "sanctuary", "set_selected": False, "stat_selected": False, "crafted": False}

        def on_click_5(name, area):
            if name == ALCHEMISTS_TOWER.name:
                st5["page"] = "tower"
            elif name == BACK.name:
                st5["page"] = "sanctuary"
            elif name == "AlchemistGemSet_Counter":
                st5["set_selected"] = True
            elif name == "AlchemistGemStat_Speed":
                st5["stat_selected"] = True
            elif name == "AlchemistGemCraftButton":
                st5["crafted"] = True

        d5.on_click = on_click_5

        def ocr_5(area, name):
            if area == POPUP_TEXT_AREA and st5["crafted"]:
                return [
                    ("确认萃取 速度转换石？", (380, 260, 740, 300)),
                    ("获得 转换石", (400, 320, 620, 360)),
                ]
            if area == TAB2_QUOTA_BUTTON_AREA:
                return [("1/2", (968, 659, 1004, 684))]
            rows = list(tab2_top_bar) + [
                ("所需材料", (295, 485, 390, 515)),
                ("181/84", (590, 485, 660, 515)),
            ] + list(FIXTURE_TAB2_STAT_ROWS)
            if st5["set_selected"] and st5["stat_selected"]:
                rows.append(("上级速度转换石【反击套装】", (370, 402, 594, 424)))
                rows.append(("2/2", (968, 659, 1004, 684)))
            return rows

        with (
            patch("tasks.sanctuary.alchemist_tower.server_time_offset", return_value=timedelta(0)),
            patch.object(SANCTUARY_CHECK, "match_template_color", side_effect=lambda img: st5["page"] == "sanctuary"),
            patch.object(WHITE_STAR, "match_template_luma", return_value=False),
            patch.object(ALCHEMISTS_TOWER, "match_template_color", side_effect=lambda img: st5["page"] == "sanctuary"),
            patch.object(ALCHEMISTS_TOWER_CHECK, "match_template_color", side_effect=lambda img: st5["page"] == "tower"),
            patch.object(BACK, "match_template_color", return_value=True),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(w5, "_ocr_area_items", side_effect=ocr_5),
        ):
            self.assertFalse(w5.run(already_in_sanctuary=True, now=now))
        self.assertFalse(is_monthly_gem_done_this_month(cfg5, now=now))

    def test_r1_p1_3_exit_tab1_core_select_fade_in_throttle_and_page_main_stop(self):
        # 1) Fade-in frames: first 2 polls return empty OCR, 3rd returns Tab 1 cards -> ZERO BACK clicks
        w_fade, _c1, d_fade = self._make_worker(weekly_enable=True)
        card_polls = {"n": 0}

        def fade_ocr(area, name):
            if name == "AlchemistTab1Cards":
                card_polls["n"] += 1
                if card_polls["n"] < 3:
                    return []
                return [
                    ("上级装备强化石", (285, 385, 415, 412)),
                    ("0/4", (264, 455, 301, 481)),
                    ("上级饰品强化石", (573, 382, 704, 412)),
                    ("4/4", (555, 455, 591, 481)),
                    ("炼制", (649, 452, 699, 481)),
                ]
            return []

        with (
            patch.object(SANCTUARY_CHECK, "match_template_color", return_value=False),
            patch.object(WHITE_STAR, "match_template_luma", return_value=False),
            patch.object(BACK, "match_template_color", return_value=True),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(w_fade, "_ocr_area_items", side_effect=fade_ocr),
        ):
            self.assertTrue(w_fade._exit_tab1_core_select_page())
        self.assertEqual(d_fade.clicks, [])

        # 2) Throttle interval: consecutive BACK clicks MUST stay >= RETURN_SANCTUARY_BACK_INTERVAL_SECONDS (2.2s)
        w_thr, _c2, d_thr = self._make_worker(weekly_enable=True)
        fake_now = {"t": 100.0}
        back_times: list[float] = []
        exited = {"ok": False}

        def fake_sleep(sec):
            fake_now["t"] += float(sec)

        def on_back_click(name, area):
            if name in (BACK.name, "AlchemistBackFallback"):
                back_times.append(fake_now["t"])
                if len(back_times) >= 2:
                    exited["ok"] = True

        d_thr.sleep = fake_sleep  # type: ignore[method-assign]
        d_thr.on_click = on_back_click

        def core_until_two_backs_ocr(area, name):
            if name == "AlchemistTab1Cards":
                if not exited["ok"]:
                    return []
                return [
                    ("上级装备强化石", (285, 385, 415, 412)),
                    ("0/4", (264, 455, 301, 481)),
                    ("上级饰品强化石", (573, 382, 704, 412)),
                    ("4/4", (555, 455, 591, 481)),
                    ("炼制", (649, 452, 699, 481)),
                ]
            return [
                ("持有材料", (900, 82, 976, 106)),
                ("登记最大数量", (1140, 82, 1256, 106)),
                ("所需材料", (302, 484, 378, 516)),
                ("0/400", (606, 484, 660, 516)),
            ]

        with (
            patch("module.base.timer.time", side_effect=lambda: fake_now["t"]),
            patch.object(SANCTUARY_CHECK, "match_template_color", return_value=False),
            patch.object(WHITE_STAR, "match_template_luma", return_value=False),
            patch.object(BACK, "match_template_color", return_value=True),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(w_thr, "_ocr_area_items", side_effect=core_until_two_backs_ocr),
        ):
            self.assertTrue(w_thr._exit_tab1_core_select_page())
        self.assertEqual(len(back_times), 2)
        self.assertGreaterEqual(
            back_times[1] - back_times[0],
            RETURN_SANCTUARY_BACK_INTERVAL_SECONDS,
        )

        # 3) Reaching page_main mid-exit stops immediately with ZERO further BACK / avatar clicks
        w_main, _c3, d_main = self._make_worker(weekly_enable=True)
        main_st = {"on_main": False}
        d_main.on_click = (
            lambda n, a: main_st.__setitem__("on_main", True)
            if n in (BACK.name, "AlchemistBackFallback")
            else None
        )

        def stuck_core_ocr(area, name):
            if name == "AlchemistTab1Cards":
                return []
            return [
                ("持有材料", (900, 82, 976, 106)),
                ("所需材料", (302, 484, 378, 516)),
                ("0/400", (606, 484, 660, 516)),
            ]

        with (
            patch.object(SANCTUARY_CHECK, "match_template_color", return_value=False),
            patch.object(WHITE_STAR, "match_template_luma", side_effect=lambda img: main_st["on_main"]),
            patch.object(POPUP_OVERLAY, "match_color", side_effect=lambda img, threshold=30: main_st["on_main"]),
            patch.object(BACK, "match_template_color", return_value=False),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(w_main, "_ocr_area_items", side_effect=stuck_core_ocr),
        ):
            self.assertFalse(w_main._exit_tab1_core_select_page())
        self.assertEqual(w_main._last_return_page, "page_main")
        self.assertEqual(len(d_main.clicks), 1)

    def test_r1_p2_1_tab1_post_select_floor_cross_checks_craft_times_against_misread_needed(self):
        # stock=500, floor=200, register_max_checked=False -> 500 >= 100+200 passes initial select.
        # Post-select OCR misreads needed_after as 100/400 while button reads 炼制4次 ->
        # effective_committed = max(100, 4*100) = 400 -> 500-400 = 100 < 200 MUST abort before craft!
        worker, config, device = self._make_worker(weekly_enable=True, core_floor=200, update="18:00")
        now = datetime(2026, 12, 30, 12, 0, 0)
        st = {"page": "sanctuary", "subpage": "tab1_cards", "core_selected": False}

        def on_click(name, area):
            if name == ALCHEMISTS_TOWER.name:
                st["page"] = "tower"
            elif name == BACK.name:
                if st["subpage"] == "core_select":
                    st["subpage"] = "tab1_cards"
                else:
                    st["page"] = "sanctuary"
            elif name == "AlchemistWeeklyCraft_equipment_charm":
                st["subpage"] = "core_select"
            elif name.startswith("AlchemistCoreCell_"):
                st["core_selected"] = True

        device.on_click = on_click

        def fake_ocr(area, name):
            if name == "AlchemistTab1Cards":
                if st["subpage"] != "tab1_cards":
                    return []
                return [
                    ("上级装备强化石", (285, 385, 415, 412)),
                    ("4/4", (264, 455, 301, 481)),
                    ("炼制", (360, 452, 408, 481)),
                    ("上级饰品强化石", (573, 382, 704, 412)),
                    ("0/4", (555, 455, 591, 481)),
                ]
            if name == "AlchemistTab1CoreSelected":
                return [
                    ("持有材料", (900, 82, 976, 106)),
                    ("所需材料", (302, 484, 378, 516)),
                    ("100/400", (606, 484, 660, 516)),  # OCR under-reads 400 as 100
                    ("500", (905, 250, 965, 275)),
                    ("炼制4次", (1110, 655, 1185, 685)),  # True batch cost is 400
                ]
            return [
                ("持有材料", (900, 82, 976, 106)),
                ("所需材料", (302, 484, 378, 516)),
                ("0/400", (606, 484, 660, 516)),
                ("500", (905, 250, 965, 275)),
                ("炼制0次", (1110, 655, 1185, 685)),
            ]

        with (
            patch("tasks.sanctuary.alchemist_tower.server_time_offset", return_value=timedelta(0)),
            patch.object(worker, "_is_register_max_checked", return_value=False),
            patch.object(SANCTUARY_CHECK, "match_template_color", side_effect=lambda img: st["page"] == "sanctuary"),
            patch.object(WHITE_STAR, "match_template_luma", return_value=False),
            patch.object(ALCHEMISTS_TOWER, "match_template_color", side_effect=lambda img: st["page"] == "sanctuary"),
            patch.object(ALCHEMISTS_TOWER_CHECK, "match_template_color", side_effect=lambda img: st["page"] == "tower"),
            patch.object(BACK, "match_template_color", return_value=True),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(worker, "_ocr_area_items", side_effect=fake_ocr),
        ):
            self.assertTrue(worker.run(already_in_sanctuary=True, now=now))
        click_names = [n for n, _ in device.clicks]
        self.assertIn("AlchemistCoreCell_500", click_names)
        self.assertFalse(any(n.startswith("AlchemistTab1CoreCraft_") for n in click_names))
        self.assertFalse(is_weekly_charm_done_this_week(config, now=now))

    def test_r1_p2_2_tab2_cropped_quota_fallback_for_dim_zero_of_two(self):
        # Full-screen OCR misses dim disabled "0/2"; cropped TAB2_QUOTA_BUTTON_AREA rescues it
        # and persists MonthlyGemLastDone cleanly.
        worker, config, device = self._make_worker(
            monthly_enable=True,
            gem_set="Speed",
            gem_stat="Speed",
            powder_floor=0,
            update="18:00",
        )
        now = datetime(2026, 12, 30, 12, 0, 0)
        st = {"page": "sanctuary"}
        device.on_click = (
            lambda n, a: st.__setitem__("page", "tower")
            if n == ALCHEMISTS_TOWER.name
            else (st.__setitem__("page", "sanctuary") if n == BACK.name else None)
        )
        crop_calls = {"n": 0}

        def fake_ocr(area, name):
            if area == TAB2_QUOTA_BUTTON_AREA:
                crop_calls["n"] += 1
                return [("0/2", (968, 659, 1004, 684))]
            return [
                ("客套装每月可炼制2次。", (132, 84, 365, 142)),
                ("所需材料", (295, 485, 390, 515)),
                ("181/84", (590, 485, 660, 515)),
                ("上级装备转换石", (416, 402, 548, 424)),
            ] + list(FIXTURE_TAB2_STAT_ROWS)

        with (
            patch("tasks.sanctuary.alchemist_tower.server_time_offset", return_value=timedelta(0)),
            patch.object(SANCTUARY_CHECK, "match_template_color", side_effect=lambda img: st["page"] == "sanctuary"),
            patch.object(WHITE_STAR, "match_template_luma", return_value=False),
            patch.object(ALCHEMISTS_TOWER, "match_template_color", side_effect=lambda img: st["page"] == "sanctuary"),
            patch.object(ALCHEMISTS_TOWER_CHECK, "match_template_color", side_effect=lambda img: st["page"] == "tower"),
            patch.object(BACK, "match_template_color", return_value=True),
            patch.object(POPUP_CANCEL, "match_template_color", return_value=False),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(worker, "_ocr_area_items", side_effect=fake_ocr),
        ):
            self.assertTrue(worker.run(already_in_sanctuary=True, now=now))
        self.assertGreaterEqual(crop_calls["n"], 1)
        self.assertNotIn("AlchemistGemCraftButton", [n for n, _ in device.clicks])
        self.assertTrue(is_monthly_gem_done_this_month(config, now=now))

    def test_r1_p2_3_tab2_multi_round_preserves_selection_and_handles_reset(self):
        now = datetime(2026, 12, 30, 12, 0, 0)

        # Subtest A: Selection persists across rounds AND clicking stat again would toggle it off.
        # Round 2 sees verify_selected_gem_title == True and MUST NOT re-click stat.
        w_keep, cfg_keep, d_keep = self._make_worker(
            monthly_enable=True,
            gem_set="Counter",
            gem_stat="Speed",
            powder_floor=0,
            update="18:00",
        )
        st_keep: dict[str, Any] = {
            "page": "sanctuary",
            "powder": 181,
            "quota": 2,
            "set_selected": False,
            "stat_selected": False,
            "popup_open": False,
        }

        def on_click_keep(name, area):
            if name == ALCHEMISTS_TOWER.name:
                st_keep["page"] = "tower"
            elif name == BACK.name:
                st_keep["page"] = "sanctuary"
            elif name == "AlchemistGemSet_Counter":
                st_keep["set_selected"] = True
            elif name == "AlchemistGemStat_Speed":
                # Clicking stat a 2nd time simulates toggle-off deselect!
                st_keep["stat_selected"] = not st_keep["stat_selected"]
            elif name == "AlchemistGemCraftButton":
                st_keep["popup_open"] = True
            elif name == POPUP_CONFIRM.name:
                st_keep["popup_open"] = False
                st_keep["powder"] -= 84
                st_keep["quota"] -= 1

        d_keep.on_click = on_click_keep

        def ocr_keep(area, name):
            if name.startswith("AlchemistConfirmFrame"):
                return [("确定炼制 上级速度转换石【反击套装】？", (360, 260, 820, 300))]
            rows = [
                ("萃取转换石", (701, 100, 797, 123)),
                ("所需材料", (295, 485, 390, 515)),
                (f"{st_keep['powder']}/84", (590, 485, 660, 515)),
            ] + list(FIXTURE_TAB2_STAT_ROWS)
            if st_keep["set_selected"] and st_keep["stat_selected"]:
                rows.append(("上级速度转换石【反击套装】", (370, 402, 594, 424)))
                rows.append((f"{st_keep['quota']}/2", (968, 659, 1004, 684)))
            elif st_keep["set_selected"]:
                rows.append(("上级装备转换石", (416, 402, 548, 424)))
                rows.append((f"{st_keep['quota']}/2", (968, 659, 1004, 684)))
            return rows

        with (
            patch("tasks.sanctuary.alchemist_tower.server_time_offset", return_value=timedelta(0)),
            patch.object(SANCTUARY_CHECK, "match_template_color", side_effect=lambda img: st_keep["page"] == "sanctuary"),
            patch.object(WHITE_STAR, "match_template_luma", return_value=False),
            patch.object(ALCHEMISTS_TOWER, "match_template_color", side_effect=lambda img: st_keep["page"] == "sanctuary"),
            patch.object(ALCHEMISTS_TOWER_CHECK, "match_template_color", side_effect=lambda img: st_keep["page"] == "tower"),
            patch.object(BACK, "match_template_color", return_value=True),
            patch.object(POPUP_CANCEL, "match_template_color", side_effect=lambda img: st_keep["popup_open"]),
            patch.object(POPUP_CONFIRM, "match_template_color", side_effect=lambda img: st_keep["popup_open"]),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(w_keep, "_ocr_area_items", side_effect=ocr_keep),
        ):
            self.assertTrue(w_keep.run(already_in_sanctuary=True, now=now))
        keep_names = [n for n, _ in d_keep.clicks]
        self.assertEqual(keep_names.count("AlchemistGemSet_Counter"), 1)
        self.assertEqual(keep_names.count("AlchemistGemStat_Speed"), 1)
        self.assertEqual(keep_names.count("AlchemistGemCraftButton"), 2)
        self.assertEqual(st_keep["quota"], 0)
        self.assertTrue(is_monthly_gem_done_this_month(cfg_keep, now=now))

        # Subtest B: Selection resets to generic title after round 1 -> Round 2 re-clicks set + stat
        w_rst, cfg_rst, d_rst = self._make_worker(
            monthly_enable=True,
            gem_set="Counter",
            gem_stat="Speed",
            powder_floor=0,
            update="18:00",
        )
        st_rst: dict[str, Any] = {
            "page": "sanctuary",
            "powder": 181,
            "quota": 2,
            "set_selected": False,
            "stat_selected": False,
            "popup_open": False,
        }

        def on_click_rst(name, area):
            if name == ALCHEMISTS_TOWER.name:
                st_rst["page"] = "tower"
            elif name == BACK.name:
                st_rst["page"] = "sanctuary"
            elif name == "AlchemistGemSet_Counter":
                st_rst["set_selected"] = True
            elif name == "AlchemistGemStat_Speed":
                st_rst["stat_selected"] = True
            elif name == "AlchemistGemCraftButton":
                st_rst["popup_open"] = True
            elif name == POPUP_CONFIRM.name:
                st_rst["popup_open"] = False
                st_rst["powder"] -= 84
                st_rst["quota"] -= 1
                # Simulate game resetting selection after each craft!
                st_rst["set_selected"] = False
                st_rst["stat_selected"] = False

        d_rst.on_click = on_click_rst

        def ocr_rst(area, name):
            if name.startswith("AlchemistConfirmFrame"):
                return [("确定炼制 上级速度转换石【反击套装】？", (360, 260, 820, 300))]
            if area == TAB2_QUOTA_BUTTON_AREA:
                return (
                    [(f"{st_rst['quota']}/2", (968, 659, 1004, 684))]
                    if st_rst["set_selected"]
                    else []
                )
            rows = [
                ("萃取转换石", (701, 100, 797, 123)),
                ("所需材料", (295, 485, 390, 515)),
                (f"{st_rst['powder']}/84", (590, 485, 660, 515)),
            ] + list(FIXTURE_TAB2_STAT_ROWS)
            if st_rst["set_selected"] and st_rst["stat_selected"]:
                rows.append(("上级速度转换石【反击套装】", (370, 402, 594, 424)))
                rows.append((f"{st_rst['quota']}/2", (968, 659, 1004, 684)))
            elif st_rst["set_selected"]:
                rows.append(("上级装备转换石", (416, 402, 548, 424)))
                rows.append((f"{st_rst['quota']}/2", (968, 659, 1004, 684)))
            else:
                rows.append(("上级装备转换石", (416, 402, 548, 424)))
            return rows

        with (
            patch("tasks.sanctuary.alchemist_tower.server_time_offset", return_value=timedelta(0)),
            patch.object(SANCTUARY_CHECK, "match_template_color", side_effect=lambda img: st_rst["page"] == "sanctuary"),
            patch.object(WHITE_STAR, "match_template_luma", return_value=False),
            patch.object(ALCHEMISTS_TOWER, "match_template_color", side_effect=lambda img: st_rst["page"] == "sanctuary"),
            patch.object(ALCHEMISTS_TOWER_CHECK, "match_template_color", side_effect=lambda img: st_rst["page"] == "tower"),
            patch.object(BACK, "match_template_color", return_value=True),
            patch.object(POPUP_CANCEL, "match_template_color", side_effect=lambda img: st_rst["popup_open"]),
            patch.object(POPUP_CONFIRM, "match_template_color", side_effect=lambda img: st_rst["popup_open"]),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(w_rst, "_ocr_area_items", side_effect=ocr_rst),
        ):
            self.assertTrue(w_rst.run(already_in_sanctuary=True, now=now))
        rst_names = [n for n, _ in d_rst.clicks]
        self.assertEqual(rst_names.count("AlchemistGemSet_Counter"), 3)  # Initial + round 2 + final 0/2 verify
        self.assertEqual(rst_names.count("AlchemistGemStat_Speed"), 2)
        self.assertEqual(rst_names.count("AlchemistGemCraftButton"), 2)
        self.assertEqual(st_rst["quota"], 0)
        self.assertTrue(is_monthly_gem_done_this_month(cfg_rst, now=now))

    def test_live_confirm_popup_blue_craft_button_and_concise_prompt_validation(self):
        """Live calibration: blue '炼制' button OCR fallback + concise prompt two-frame guard."""
        # 1) Pure confirm-button locator accepts right-side blue '炼制', rejects cancel/spend/forbidden zone.
        ok_btn = find_alchemist_popup_confirm_button_in_items([
            ("取消", (510, 446, 557, 476)),
            ("炼制", (725, 447, 773, 477)),
        ])
        self.assertEqual(ok_btn, ("炼制", (725, 447, 773, 477)))
        self.assertIsNone(
            find_alchemist_popup_confirm_button_in_items([("取消", (725, 447, 773, 477))])
        )
        self.assertIsNone(
            find_alchemist_popup_confirm_button_in_items([
                ("炼制", (725, 447, 773, 477)),
                ("消耗天空石", (700, 480, 790, 498)),
            ])
        )
        self.assertIsNone(
            find_alchemist_popup_confirm_button_in_items([("炼制", (700, 100, 790, 125))])
        )

        # 2) Tab 1 concise prompt requires exact craft count and blocks spend/wrong charm.
        t1_groups, t1_forb = build_weekly_charm_confirm_rules("equipment_charm")
        live_popup_items = [
            ("是否进行4次炼制？", (557, 312, 725, 335)),
            ("取消", (510, 446, 557, 476)),
            ("炼制", (726, 448, 772, 475)),
            ("400", (319, 603, 353, 619)),
        ]
        self.assertEqual(
            verify_alchemist_craft_confirm_popup(
                live_popup_items,
                required_keyword_groups=t1_groups,
                forbidden_extra_keywords=t1_forb,
                allow_concise_craft_prompt=True,
                expected_craft_times=4,
                allow_unsized_concise_prompt=False,
            ),
            (True, "ok"),
        )
        self.assertEqual(
            verify_alchemist_craft_confirm_popup(
                live_popup_items,
                required_keyword_groups=t1_groups,
                forbidden_extra_keywords=t1_forb,
                allow_concise_craft_prompt=True,
                expected_craft_times=3,
                allow_unsized_concise_prompt=False,
            ),
            (False, "craft_times_mismatch"),
        )
        self.assertEqual(
            verify_alchemist_craft_confirm_popup(
                [("是否进行炼制？", (557, 312, 725, 335))],
                required_keyword_groups=t1_groups,
                forbidden_extra_keywords=t1_forb,
                allow_concise_craft_prompt=True,
                expected_craft_times=4,
                allow_unsized_concise_prompt=False,
            ),
            (False, "craft_times_mismatch"),
        )
        self.assertEqual(
            verify_alchemist_craft_confirm_popup(
                [("是否进行4次炼制？消耗100天空石", (500, 312, 780, 335))],
                required_keyword_groups=t1_groups,
                forbidden_extra_keywords=t1_forb,
                allow_concise_craft_prompt=True,
                expected_craft_times=4,
                allow_unsized_concise_prompt=False,
            ),
            (False, "forbidden_spend_detected"),
        )

        # 3) Tab 2 concise prompt allows 1次/unsized, rejects count!=1, conflict set, or stat without target set.
        t2_groups, t2_forb = build_monthly_gem_confirm_rules("Speed")
        for ok_text in ("是否进行1次炼制？", "是否进行炼制？"):
            self.assertEqual(
                verify_alchemist_craft_confirm_popup(
                    [(ok_text, (557, 312, 725, 335))],
                    required_keyword_groups=t2_groups,
                    forbidden_extra_keywords=t2_forb,
                    allow_concise_craft_prompt=True,
                    expected_craft_times=1,
                    allow_unsized_concise_prompt=True,
                ),
                (True, "ok"),
            )
        self.assertEqual(
            verify_alchemist_craft_confirm_popup(
                [("是否进行2次炼制？", (557, 312, 725, 335))],
                required_keyword_groups=t2_groups,
                forbidden_extra_keywords=t2_forb,
                allow_concise_craft_prompt=True,
                expected_craft_times=1,
                allow_unsized_concise_prompt=True,
            ),
            (False, "craft_times_mismatch"),
        )
        self.assertEqual(
            verify_alchemist_craft_confirm_popup(
                [("是否进行1次炼制？【暴击套装】", (500, 312, 780, 335))],
                required_keyword_groups=t2_groups,
                forbidden_extra_keywords=t2_forb,
                allow_concise_craft_prompt=True,
                expected_craft_times=1,
                allow_unsized_concise_prompt=True,
            ),
            (False, "forbidden_popup_keyword"),
        )
        self.assertEqual(
            verify_alchemist_craft_confirm_popup(
                [("是否进行1次炼制？上级攻击力转换石", (500, 312, 780, 335))],
                required_keyword_groups=t2_groups,
                forbidden_extra_keywords=t2_forb,
                allow_concise_craft_prompt=True,
                expected_craft_times=1,
                allow_unsized_concise_prompt=True,
            ),
            (False, "product_mismatch"),
        )

        # 4) Two-frame state machine clicks OCR blue '炼制' button when POPUP_CONFIRM template is absent.
        worker, _cfg, dev = self._make_worker()
        st = {"popup_open": True}

        def on_click(name, _area):
            if name == "AlchemistPopupConfirmButton":
                st["popup_open"] = False

        dev.on_click = on_click

        def ocr_live(area, name):
            if area == POPUP_CONFIRM_BUTTON_SAFE_AREA:
                return [("炼制", (725, 447, 773, 477))] if st["popup_open"] else []
            if name.startswith("AlchemistConfirmFrame"):
                return list(live_popup_items)
            return []

        with (
            patch.object(POPUP_CANCEL, "match_template_color", side_effect=lambda img: st["popup_open"]),
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
            patch.object(worker, "_ocr_area_items", side_effect=ocr_live),
        ):
            self.assertTrue(
                worker._confirm_craft_popup_two_frames(
                    required_keyword_groups=t1_groups,
                    forbidden_extra_keywords=t1_forb,
                    allow_concise_craft_prompt=True,
                    expected_craft_times=4,
                    allow_unsized_concise_prompt=False,
                )
            )
        click_names = [n for n, _ in dev.clicks]
        self.assertEqual(click_names, ["AlchemistPopupConfirmButton"])

    def test_tab2_button_coords_switch_retry_fail_closed_and_concise_zero_count(self):
        # 1) TAB_GEM_BUTTON calibrated to live Tab 2 icon center ~(55, 179), outside forbidden zone.
        x1, y1, x2, y2 = TAB_GEM_BUTTON.area
        self.assertEqual((x1, y1, x2, y2), (24, 158, 86, 200))
        self.assertEqual(((x1 + x2) // 2, (y1 + y2) // 2), (55, 179))
        self.assertFalse(is_in_forbidden_extract_zone(TAB_GEM_BUTTON.area))

        # 2) Pure Tab 2 detector distinguishes Tab 1 vs Tab 2 features.
        self.assertFalse(is_tab2_gem_page(FIXTURE_06B_ALCHEMIST_OCR))
        self.assertFalse(is_tab2_gem_page([]))
        self.assertTrue(is_tab2_gem_page([("炼制转换石", (900, 82, 1040, 120))]))
        self.assertTrue(is_tab2_gem_page([("选择套装", (900, 138, 980, 165))]))
        self.assertTrue(is_tab2_gem_page([("选择能力值", (900, 328, 1000, 355))]))
        self.assertTrue(
            is_tab2_gem_page(
                [
                    ("所需材料", (295, 485, 390, 515)),
                    ("181/84", (590, 485, 660, 515)),
                ]
            )
        )
        # Tab 1 exclusive prompt overrides any coincidental Tab 2 keyword.
        self.assertFalse(
            is_tab2_gem_page(
                [
                    ("请选择要炼制的强化石。", (396, 597, 588, 627)),
                    ("转换石", (900, 82, 980, 120)),
                ]
            )
        )

        # 3) First click stays on Tab 1 -> retries after >=0.8s and succeeds on attempt 2.
        worker, cfg, dev = self._make_worker(
            monthly_enable=True,
            gem_set="Speed",
            gem_stat="Speed",
            powder_floor=200,
        )
        sleeps: list[float] = []
        dev.sleep = sleeps.append  # type: ignore[method-assign]
        tab_clicks = {"n": 0}

        def on_click_retry(name, area):
            self.assertFalse(is_in_forbidden_extract_zone(area))
            if name == "AlchemistTabGem":
                tab_clicks["n"] += 1

        dev.on_click = on_click_retry

        tab1_rows: list[tuple[str, tuple[int, int, int, int]]] = [
            (
                str(row["text"]),
                cast(tuple[int, int, int, int], tuple(cast(list[int], row["bbox"]))),
            )
            for row in FIXTURE_06B_ALCHEMIST_OCR
        ]

        def ocr_retry(_area, _name):
            if tab_clicks["n"] <= 1:
                return list(tab1_rows)
            return [
                ("炼制转换石", (900, 82, 1040, 120)),
                ("所需材料", (295, 485, 390, 515)),
                ("181/84", (590, 485, 660, 515)),
            ]

        with patch.object(worker, "_ocr_area_items", side_effect=ocr_retry):
            ok, completed = worker._run_monthly_gems()

        self.assertEqual((ok, completed), (True, False))
        self.assertEqual(tab_clicks["n"], 2)
        self.assertEqual([n for n, _ in dev.clicks], ["AlchemistTabGem", "AlchemistTabGem"])
        self.assertGreaterEqual(len(sleeps), 2)
        self.assertTrue(all(s >= 0.8 for s in sleeps[:2]))
        self.assertFalse(is_monthly_gem_done_this_month(cfg))

        # 4) Still on Tab 1 after 3 attempts -> Fail-Closed abort with zero set/stat/craft clicks.
        worker_fail, cfg_fail, dev_fail = self._make_worker(
            monthly_enable=True,
            gem_set="Speed",
            gem_stat="Speed",
            powder_floor=0,
        )
        fail_sleeps: list[float] = []
        dev_fail.sleep = fail_sleeps.append  # type: ignore[method-assign]

        with patch.object(worker_fail, "_ocr_area_items", return_value=tab1_rows):
            ok_fail, completed_fail = worker_fail._run_monthly_gems()

        self.assertEqual((ok_fail, completed_fail), (False, False))
        self.assertEqual(
            [n for n, _ in dev_fail.clicks],
            ["AlchemistTabGem", "AlchemistTabGem", "AlchemistTabGem"],
        )
        self.assertEqual(len(fail_sleeps), 3)
        self.assertTrue(all(s >= 0.8 for s in fail_sleeps))
        self.assertFalse(is_monthly_gem_done_this_month(cfg_fail))

        # 5) P2-2: expected_craft_times=None rejects 0-count concise prompt even when unsized allowed.
        t2_groups, t2_forb = build_monthly_gem_confirm_rules("Speed")
        for unsized_flag in (False, True):
            self.assertEqual(
                verify_alchemist_craft_confirm_popup(
                    [("是否进行0次炼制？", (557, 312, 725, 335))],
                    required_keyword_groups=t2_groups,
                    forbidden_extra_keywords=t2_forb,
                    allow_concise_craft_prompt=True,
                    expected_craft_times=None,
                    allow_unsized_concise_prompt=unsized_flag,
                ),
                (False, "craft_times_mismatch"),
            )
        self.assertEqual(
            verify_alchemist_craft_confirm_popup(
                [("是否进行1次炼制？", (557, 312, 725, 335))],
                required_keyword_groups=t2_groups,
                forbidden_extra_keywords=t2_forb,
                allow_concise_craft_prompt=True,
                expected_craft_times=None,
                allow_unsized_concise_prompt=False,
            ),
            (True, "ok"),
        )

    def test_switch_to_tab2_aborts_on_unexpected_popup_before_and_after_click(self):
        tab2_overlay_ocr = [
            ("炼制转换石", (900, 82, 1040, 120)),
            ("选择套装", (900, 138, 980, 165)),
            ("选择能力值", (900, 328, 1000, 355)),
            ("所需材料", (295, 485, 390, 515)),
            ("181/84", (590, 485, 660, 515)),
        ]

        # 1) Popup already present before clicking TAB_GEM_BUTTON:
        #    immediately cancel and return None with 0 clicks on TAB_GEM_BUTTON / set_area and 0 swipes.
        for popup_kind in ("cancel", "confirm"):
            for call_via_monthly in (False, True):
                worker, cfg, dev = self._make_worker(
                    monthly_enable=True,
                    gem_set="Penetration",  # scroll_steps=1
                    gem_stat="Speed",
                    powder_floor=0,
                )
                state = {"popup_open": True}

                def on_click_pre(name, _area, s=state):
                    if name in (POPUP_CANCEL.name, "AlchemistPopupCancelOcr"):
                        s["popup_open"] = False

                dev.on_click = on_click_pre

                def ocr_pre(area, _name, s=state):
                    if area == POPUP_TEXT_AREA:
                        return [("取消", (510, 446, 557, 476))] if s["popup_open"] else []
                    return list(tab2_overlay_ocr)

                with (
                    patch.object(
                        POPUP_CANCEL,
                        "match_template_color",
                        side_effect=lambda _img, k=popup_kind, s=state: k == "cancel"
                        and s["popup_open"],
                    ),
                    patch.object(
                        POPUP_CONFIRM,
                        "match_template_color",
                        side_effect=lambda _img, k=popup_kind, s=state: k == "confirm"
                        and s["popup_open"],
                    ),
                    patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
                    patch.object(worker, "_ocr_area_items", side_effect=ocr_pre),
                    patch.object(
                        worker,
                        "_cancel_popup_or_raise",
                        wraps=worker._cancel_popup_or_raise,
                    ) as cancel_spy,
                ):
                    if call_via_monthly:
                        res = worker._run_monthly_gems()
                        self.assertEqual(res, (False, False))
                    else:
                        self.assertIsNone(worker._switch_to_tab2())

                cancel_spy.assert_called_once_with(reason="unexpected_popup_switching_tab2")
                click_names = [n for n, _ in dev.clicks]
                self.assertEqual(click_names.count(TAB_GEM_BUTTON.name), 0)
                self.assertEqual(click_names.count("AlchemistGemSet_Penetration"), 0)
                self.assertEqual(click_names.count(POPUP_CONFIRM.name), 0)
                self.assertEqual(dev.swipes, [])
                self.assertFalse(is_monthly_gem_done_this_month(cfg))

        # 2) Popup appears right after clicking TAB_GEM_BUTTON + screenshot:
        #    covers both semi-transparent overlay (background OCR still has Tab 2 keywords)
        #    and occluded overlay (background OCR has no Tab 2 keywords).
        for popup_kind in ("cancel", "confirm"):
            for bg_mode, bg_ocr in (
                ("semi_transparent_tab2_ocr", tab2_overlay_ocr),
                ("occluded_non_tab2_ocr", []),
            ):
                for call_via_monthly in (False, True):
                    worker, cfg, dev = self._make_worker(
                        monthly_enable=True,
                        gem_set="Penetration",  # scroll_steps=1
                        gem_stat="Speed",
                        powder_floor=0,
                    )
                    state = {"popup_open": False}

                    def on_click_post(name, _area, s=state):
                        if name == TAB_GEM_BUTTON.name:
                            s["popup_open"] = True
                        elif name in (POPUP_CANCEL.name, "AlchemistPopupCancelOcr"):
                            s["popup_open"] = False

                    dev.on_click = on_click_post

                    def ocr_post(area, _name, s=state, rows=bg_ocr):
                        if area == POPUP_TEXT_AREA:
                            return [("取消", (510, 446, 557, 476))] if s["popup_open"] else []
                        return list(rows)

                    with (
                        self.subTest(
                            popup_kind=popup_kind,
                            bg_mode=bg_mode,
                            call_via_monthly=call_via_monthly,
                        ),
                        patch.object(
                            POPUP_CANCEL,
                            "match_template_color",
                            side_effect=lambda _img, k=popup_kind, s=state: k == "cancel"
                            and s["popup_open"],
                        ),
                        patch.object(
                            POPUP_CONFIRM,
                            "match_template_color",
                            side_effect=lambda _img, k=popup_kind, s=state: k == "confirm"
                            and s["popup_open"],
                        ),
                        patch.object(TOUCH_TO_CLOSE, "match_template_color", return_value=False),
                        patch.object(worker, "_ocr_area_items", side_effect=ocr_post),
                        patch.object(
                            worker,
                            "_cancel_popup_or_raise",
                            wraps=worker._cancel_popup_or_raise,
                        ) as cancel_spy,
                    ):
                        if call_via_monthly:
                            res = worker._run_monthly_gems()
                            self.assertEqual(res, (False, False))
                        else:
                            self.assertIsNone(worker._switch_to_tab2())

                        cancel_spy.assert_called_once_with(
                            reason="unexpected_popup_switching_tab2"
                        )
                        click_names = [n for n, _ in dev.clicks]
                        self.assertEqual(click_names.count(TAB_GEM_BUTTON.name), 1)
                        self.assertEqual(click_names.count("AlchemistGemSet_Penetration"), 0)
                        self.assertEqual(click_names.count(POPUP_CONFIRM.name), 0)
                        self.assertEqual(dev.swipes, [])
                        self.assertFalse(is_monthly_gem_done_this_month(cfg))

    def test_tab2_live_06h_confirm_popup_coords_and_same_row_guard(self):
        """Live 06h calibration: Tab 2 blue '炼制' button hit + cancel_box same-row anti-spoof guard."""
        # Safe area covers Tab 1 (y~450..490) and Tab 2 (y=524..550, x=803..849) while staying
        # strictly right of POPUP_CANCEL, below FORBIDDEN_EXTRACT_ZONE, and above GEM_CRAFT_BUTTON_AREA.
        self.assertEqual(POPUP_CONFIRM_BUTTON_SAFE_AREA, (645, 420, 885, 575))
        self.assertFalse(is_in_forbidden_extract_zone(POPUP_CONFIRM_BUTTON_SAFE_AREA))

        # 1) Live 06h Tab 2 confirm popup OCR items.
        cancel_box = (464, 526, 504, 546)
        tab2_live_items = [
            ("炼制转换石", (560, 160, 721, 199)),
            ("要炼制下列转换石吗？", (543, 251, 740, 274)),
            ("上级速度转换石【速度套装】", (518, 431, 764, 454)),
            ("取消", (462, 524, 506, 551)),
            ("120,000", (667, 527, 740, 548)),
            ("炼制", (803, 524, 849, 550)),
        ]
        self.assertEqual(
            find_alchemist_popup_confirm_button_in_items(
                tab2_live_items, cancel_box=cancel_box
            ),
            ("炼制", (803, 524, 849, 550)),
        )
        t2_groups, t2_forb = build_monthly_gem_confirm_rules("Speed")
        self.assertEqual(
            verify_alchemist_craft_confirm_popup(
                tab2_live_items,
                required_keyword_groups=t2_groups,
                forbidden_extra_keywords=t2_forb,
                allow_concise_craft_prompt=True,
                expected_craft_times=1,
                allow_unsized_concise_prompt=True,
            ),
            (True, "ok"),
        )

        # 2) Same-row anti-spoof guard rejects body-line '炼制' whose cy differs > 45px from cancel_box.
        self.assertIsNone(
            find_alchemist_popup_confirm_button_in_items(
                [
                    ("上级速度转换石【速度套装】", (518, 431, 764, 454)),
                    ("炼制", (700, 435, 745, 458)),
                ],
                cancel_box=cancel_box,
            )
        )

        # 3) Backward compatibility: Tab 1 coords (y~455..485) still pass with cancel_box=None and Tab 1 cancel_box.
        tab1_btn = ("炼制", (725, 455, 773, 485))
        self.assertEqual(
            find_alchemist_popup_confirm_button_in_items([tab1_btn]),
            tab1_btn,
        )
        self.assertEqual(
            find_alchemist_popup_confirm_button_in_items(
                [tab1_btn], cancel_box=(510, 446, 557, 476)
            ),
            tab1_btn,
        )

        # 4) _find_alchemist_popup_confirm_button forwards POPUP_CANCEL.button and tolerates invalid stub .button.
        worker, _cfg, _dev = self._make_worker()

        class _CancelStub:
            def __init__(self, button=None, has_button=True):
                if has_button:
                    self.button = button

            def match_template_color(self, _img):
                return True

        with (
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch(
                "tasks.sanctuary.alchemist_tower.POPUP_CANCEL",
                _CancelStub(button=cancel_box),
            ),
            patch.object(worker, "_ocr_area_items", return_value=tab2_live_items),
        ):
            wrapper, ocr_btn = worker._find_alchemist_popup_confirm_button()
            self.assertIsNone(wrapper)
            self.assertEqual(ocr_btn, ("炼制", (803, 524, 849, 550)))

        with (
            patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
            patch(
                "tasks.sanctuary.alchemist_tower.POPUP_CANCEL",
                _CancelStub(button=cancel_box),
            ),
            patch.object(
                worker,
                "_ocr_area_items",
                return_value=[("炼制", (700, 435, 745, 458))],
            ),
        ):
            wrapper, ocr_btn = worker._find_alchemist_popup_confirm_button()
            self.assertIsNone(wrapper)
            self.assertIsNone(ocr_btn)

        # Stub POPUP_CANCEL without .button or with invalid .button falls back to cancel_box=None safely.
        for bad_stub in (_CancelStub(has_button=False), _CancelStub(button="invalid")):
            with (
                patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
                patch("tasks.sanctuary.alchemist_tower.POPUP_CANCEL", bad_stub),
                patch.object(worker, "_ocr_area_items", return_value=[tab1_btn]),
            ):
                wrapper, ocr_btn = worker._find_alchemist_popup_confirm_button()
                self.assertIsNone(wrapper)
                self.assertEqual(ocr_btn, tab1_btn)

    def test_valid_box4_and_popup_confirm_numpy_and_boundary_guards(self):
        """R1 regression: numpy scalar boxes, _valid_box4 abnormal inputs, exact gap/row bounds, cross-row poison."""
        # 1) _valid_box4 accepts Python int/float and numpy integer/floating scalars (incl. area_offset).
        np32_box = area_offset((450, 510, 490, 530), np.array([14, 16], dtype=np.int32))
        np64_box = area_offset((450, 510, 490, 530), np.array([14, 16], dtype=np.int64))
        self.assertTrue(all(isinstance(v, np.int32) for v in np32_box))
        self.assertTrue(all(isinstance(v, np.int64) for v in np64_box))
        self.assertEqual(_valid_box4(np32_box), (464, 526, 504, 546))
        self.assertEqual(_valid_box4(np64_box), (464, 526, 504, 546))
        self.assertEqual(
            _valid_box4((np.float32(464.0), np.float64(526.0), 504.0, 546)),
            (464, 526, 504, 546),
        )

        # 2) _valid_box4 rejects bool/np.bool_, inverted boxes, zero-area boxes, NaN/Inf without raising.
        invalid_boxes: list[Any] = [
            (True, 10, 50, 60),
            (0, False, 50, 60),
            (np.bool_(True), 10, 50, 60),
            (0, np.bool_(False), 50, 60),
            (504, 526, 464, 546),  # inverted x2 < x1
            (464, 546, 504, 526),  # inverted y2 < y1
            (504, 546, 464, 526),  # inverted both
            (464, 526, 464, 546),  # zero width (x2 == x1)
            (464, 526, 504, 526),  # zero height (y2 == y1)
            (500, 500, 500, 500),  # zero area point
            (float("nan"), 526, 504, 546),
            (464, float("inf"), 504, 546),
            (464, 526, float("-inf"), 546),
            (np.float64("nan"), 526, 504, 546),
            (464, 526, np.float64("inf"), 546),
            None,
            [464, 526, 504, 546],
            (464, 526, 504),
            ("464", 526, 504, 546),
        ]
        for bad_box in invalid_boxes:
            self.assertIsNone(
                _valid_box4(bad_box),
                msg=f"_valid_box4 should return None for {bad_box!r}",
            )

        # 3) _find_alchemist_popup_confirm_button with real numpy POPUP_CANCEL.button (np.int32 & np.int64).
        worker, _cfg, _dev = self._make_worker()

        class _NumpyCancelStub:
            def __init__(self, button):
                self.button = button

            def match_template_color(self, _img):
                return True

        off_row_fake = ("炼制", (700, 435, 745, 458))
        live_06h_real = ("炼制", (803, 524, 849, 550))
        for np_cancel in (
            np32_box,
            np64_box,
            (np.int32(464), np.int32(526), np.int32(504), np.int32(546)),
            (np.int64(464), np.int64(526), np.int64(504), np.int64(546)),
        ):
            # Off-row fake alone MUST be blocked.
            with (
                patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
                patch(
                    "tasks.sanctuary.alchemist_tower.POPUP_CANCEL",
                    _NumpyCancelStub(np_cancel),
                ),
                patch.object(worker, "_ocr_area_items", return_value=[off_row_fake]),
            ):
                wrapper, ocr_btn = worker._find_alchemist_popup_confirm_button()
                self.assertIsNone(wrapper)
                self.assertIsNone(ocr_btn)

            # Off-row fake placed BEFORE real 06h '炼制' MUST be skipped; same-row 06h real hits.
            with (
                patch.object(POPUP_CONFIRM, "match_template_color", return_value=False),
                patch(
                    "tasks.sanctuary.alchemist_tower.POPUP_CANCEL",
                    _NumpyCancelStub(np_cancel),
                ),
                patch.object(
                    worker,
                    "_ocr_area_items",
                    return_value=[off_row_fake, live_06h_real],
                ),
            ):
                wrapper, ocr_btn = worker._find_alchemist_popup_confirm_button()
                self.assertIsNone(wrapper)
                self.assertEqual(ocr_btn, live_06h_real)

        # 4) Exact horizontal gap (cancel_box[2] + 39 vs + 40) and vertical center delta (45.0 vs 45.5).
        # cancel_box right edge = 620, cancel_cy = 500.0; all candidate boxes lie within safe area.
        boundary_cancel = (560, 490, 620, 510)
        self.assertIsNone(
            find_alchemist_popup_confirm_button_in_items(
                [("炼制", (659, 490, 705, 510))],
                cancel_box=boundary_cancel,
            )
        )
        self.assertEqual(
            find_alchemist_popup_confirm_button_in_items(
                [("炼制", (660, 490, 706, 510))],
                cancel_box=boundary_cancel,
            ),
            ("炼制", (660, 490, 706, 510)),
        )
        # Vertical center delta == 45.0 accepted (both above cy=455.0 and below cy=545.0).
        self.assertEqual(
            find_alchemist_popup_confirm_button_in_items(
                [("炼制", (700, 445, 746, 465))],
                cancel_box=boundary_cancel,
            ),
            ("炼制", (700, 445, 746, 465)),
        )
        self.assertEqual(
            find_alchemist_popup_confirm_button_in_items(
                [("炼制", (700, 535, 746, 555))],
                cancel_box=boundary_cancel,
            ),
            ("炼制", (700, 535, 746, 555)),
        )
        # Vertical center delta == 45.5 rejected (both above cy=454.5 and below cy=545.5).
        self.assertIsNone(
            find_alchemist_popup_confirm_button_in_items(
                [("炼制", (700, 444, 746, 465))],
                cancel_box=boundary_cancel,
            )
        )
        self.assertIsNone(
            find_alchemist_popup_confirm_button_in_items(
                [("炼制", (700, 535, 746, 556))],
                cancel_box=boundary_cancel,
            )
        )

        # 5) Cross-row forbidden or cancel text inside POPUP_CONFIRM_BUTTON_SAFE_AREA rejects whole zone
        # even when a valid same-row '炼制' button is present.
        for poison_item in (
            ("确认萃取", (680, 435, 780, 458)),
            ("消耗100天空石", (680, 435, 820, 458)),
            ("消耗已选装备", (680, 435, 820, 458)),
            ("取消", (680, 435, 740, 458)),
            ("返回", (680, 435, 740, 458)),
        ):
            self.assertIsNone(
                find_alchemist_popup_confirm_button_in_items(
                    [live_06h_real, poison_item],
                    cancel_box=(464, 526, 504, 546),
                ),
                msg=f"Cross-row poison {poison_item!r} must reject entire safe zone",
            )


class AlchemistTowerDynamicDemandTests(unittest.TestCase):
    """Offline tests for dynamic demand plan, Tab 1 core badge protection, and Tab 2 queue."""

    @staticmethod
    def _write_plan(tmp_dir: Path, payload: object, name: str = "alchemist_demand.json") -> Path:
        path = tmp_dir / name
        if isinstance(payload, str):
            path.write_text(payload, encoding="utf-8")
        else:
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return path

    @staticmethod
    def _valid_plan_payload(
        *,
        generated_at: str = "2026-12-30T23:50:00+08:00",
        max_age_days: int = 14,
        weekly_charm_order: list[str] | None = None,
        protected_core_sets: list[str] | None = None,
        monthly_gem_queue: list[dict[str, object]] | None = None,
    ) -> dict[str, object]:
        return {
            "schema_version": 1,
            "generated_at": generated_at,
            "max_age_days": max_age_days,
            "source_export": "test-export.json",
            "source_inventory": "daily_snapshot",
            "gem_inventory_complete": False,
            "weekly_charm_order": (
                weekly_charm_order
                if weekly_charm_order is not None
                else ["accessory_charm", "equipment_charm"]
            ),
            "protected_core_sets": (
                protected_core_sets
                if protected_core_sets is not None
                else ["Speed", "Penetration", "Immunity", "Counter"]
            ),
            "monthly_gem_queue": (
                monthly_gem_queue
                if monthly_gem_queue is not None
                else [
                    {
                        "set": "Speed",
                        "stat": "HealthPercent",
                        "tier": "hard_deficit",
                        "demand": 4,
                        "stock": 0,
                        "deficit": 4,
                    },
                    {
                        "set": "Penetration",
                        "stat": "CriticalChance",
                        "tier": "pool_lowest_stock",
                        "demand": 2,
                        "stock": 0,
                        "deficit": 2,
                    },
                ]
            ),
        }

    @staticmethod
    def _build_synthetic_06d_image_and_cells() -> tuple[
        np.ndarray, list[tuple[int, tuple[int, int, int, int]]], dict[tuple[int, int, int, int], str]
    ]:
        """Compose a deterministic 1280x720 image with real calibrated 28x28 badges at 06d coords."""
        img = np.full((720, 1280, 3), 24, dtype=np.uint8)
        specs = [
            (3264, (916, 257, 964, 278), "Speed"),
            (2915, (1009, 257, 1058, 278), "Critical"),
            (2811, (1104, 257, 1150, 278), "Hit"),
            (927, (1204, 258, 1236, 277), "Destruction"),
            (822, (924, 384, 956, 403), "Counter"),
            (775, (1017, 384, 1050, 403), "Lifesteal"),
            (773, (1111, 384, 1143, 403), "Penetration"),
            (721, (1206, 384, 1236, 403), "Injury"),
            (672, (924, 509, 956, 528), "Resist"),
            (530, (1016, 507, 1049, 529), "Torrent"),
            (480, (1110, 510, 1143, 528), "_unmapped_2_4"),
            (480, (1204, 509, 1237, 528), "Health"),
        ]
        cells: list[tuple[int, tuple[int, int, int, int]]] = []
        expected: dict[tuple[int, int, int, int], str] = {}
        for stock, box, tpl_name in specs:
            tpl_path = CORE_BADGE_TEMPLATE_DIR / f"{tpl_name}.png"
            tpl = np.array(Image.open(tpl_path).convert("RGB"))
            scx = (box[0] + box[2]) / 2.0
            scy = (box[1] + box[3]) / 2.0
            bx = round(scx + CORE_BADGE_OFFSET_XY[0])
            by = round(scy + CORE_BADGE_OFFSET_XY[1])
            th, tw = tpl.shape[:2]
            img[by - th // 2 : by - th // 2 + th, bx - tw // 2 : bx - tw // 2 + tw] = tpl
            cells.append((stock, box))
            expected[box] = "UNKNOWN" if tpl_name.startswith("_") else tpl_name
        return img, cells, expected

    def test_load_alchemist_demand_plan_validation_and_fail_closed(self):
        now = datetime(2026, 12, 30, 23, 55, 0, tzinfo=timezone(timedelta(hours=8)))
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)

            # Valid v1 plan with contract stat aliases (Attack/CriticalChance/CriticalDamage)
            valid_payload = self._valid_plan_payload(
                weekly_charm_order=["accessory_charm", "equipment_charm", "accessory_charm"],
                monthly_gem_queue=[
                    {"set": "Speed", "stat": "HealthPercent", "tier": "hard_deficit"},
                    {"set": "Penetration", "stat": "CriticalChance", "tier": "pool_lowest_stock"},
                    {"set": "Counter", "stat": "Attack", "tier": "hard_deficit"},
                ],
            )
            valid_path = self._write_plan(tmp_dir, valid_payload)
            plan, reason = load_alchemist_demand_plan(valid_path, now=now)
            self.assertEqual(reason, "ok")
            assert plan is not None
            self.assertEqual(plan.weekly_charm_order, ("accessory_charm", "equipment_charm"))
            self.assertEqual(
                plan.protected_core_sets, ("Speed", "Penetration", "Immunity", "Counter")
            )
            self.assertEqual(
                [(c.set_key, c.stat_key) for c in plan.monthly_gem_queue],
                [
                    ("Speed", "HealthPercent"),
                    ("Penetration", "CritRate"),
                    ("Counter", "AttackFlat"),
                ],
            )

            # Small future skew (<= 10 min) and upper-bound max_age_days (= 3650) allowed
            skew_ok_path = self._write_plan(
                tmp_dir,
                self._valid_plan_payload(
                    generated_at="2026-12-31T00:04:00+08:00",
                    max_age_days=3650,
                ),
                name="skew_ok.json",
            )
            plan_ok, reason_ok = load_alchemist_demand_plan(skew_ok_path, now=now)
            self.assertIsNotNone(plan_ok)
            self.assertEqual(reason_ok, "ok")

            # Fail-closed rejections
            self.assertEqual(load_alchemist_demand_plan(tmp_dir / "missing.json", now=now)[0], None)
            bad_json = self._write_plan(tmp_dir, "{bad json", name="bad.json")
            self.assertEqual(load_alchemist_demand_plan(bad_json, now=now), (None, "invalid_json"))

            cases: list[tuple[str, dict[str, object], str]] = [
                ("bad_ver", {**self._valid_plan_payload(), "schema_version": 2}, "invalid_schema_version"),
                ("bool_ver", {**self._valid_plan_payload(), "schema_version": True}, "invalid_schema_version"),
                (
                    "expired",
                    self._valid_plan_payload(generated_at="2026-12-01T00:00:00+08:00", max_age_days=14),
                    "plan_expired",
                ),
                (
                    "future",
                    self._valid_plan_payload(generated_at="2026-12-31T00:15:00+08:00"),
                    "generated_at_in_future",
                ),
                (
                    "bad_charm",
                    self._valid_plan_payload(weekly_charm_order=["unknown_charm"]),
                    "invalid_weekly_charm_order",
                ),
                (
                    "bad_protected",
                    self._valid_plan_payload(protected_core_sets=["Speed", "FakeSet"]),
                    "invalid_protected_core_sets",
                ),
                (
                    "empty_queue",
                    self._valid_plan_payload(monthly_gem_queue=[]),
                    "invalid_monthly_gem_queue",
                ),
                (
                    "random_stat",
                    self._valid_plan_payload(
                        monthly_gem_queue=[{"set": "Speed", "stat": "Random"}]
                    ),
                    "invalid_monthly_gem_queue",
                ),
                (
                    "bad_set",
                    self._valid_plan_payload(
                        monthly_gem_queue=[{"set": "Unity", "stat": "Speed"}]
                    ),
                    "invalid_monthly_gem_queue",
                ),
                (
                    "overflow_max_age_days",
                    {**self._valid_plan_payload(), "max_age_days": 1e12},
                    "invalid_max_age_days",
                ),
                (
                    "too_large_max_age_days",
                    {**self._valid_plan_payload(), "max_age_days": 3651},
                    "invalid_max_age_days",
                ),
                (
                    "bool_demand",
                    self._valid_plan_payload(
                        monthly_gem_queue=[
                            {"set": "Speed", "stat": "HealthPercent", "demand": True}
                        ]
                    ),
                    "invalid_monthly_gem_queue",
                ),
                (
                    "bool_stock",
                    self._valid_plan_payload(
                        monthly_gem_queue=[
                            {"set": "Speed", "stat": "HealthPercent", "stock": False}
                        ]
                    ),
                    "invalid_monthly_gem_queue",
                ),
                (
                    "bool_deficit",
                    self._valid_plan_payload(
                        monthly_gem_queue=[
                            {"set": "Speed", "stat": "HealthPercent", "deficit": True}
                        ]
                    ),
                    "invalid_monthly_gem_queue",
                ),
            ]
            for label, payload, expected_reason in cases:
                p = self._write_plan(tmp_dir, payload, name=f"{label}.json")
                loaded, err = load_alchemist_demand_plan(p, now=now)
                self.assertIsNone(loaded, msg=label)
                self.assertEqual(err, expected_reason, msg=label)

    def test_p1_1_invalid_protected_core_tokens_fail_closed_zero_clicks(self):
        now = datetime(2026, 12, 30, 23, 55, 0, tzinfo=timezone(timedelta(hours=8)))
        self.assertEqual(parse_protected_core_sets(""), (frozenset(), ()))
        self.assertEqual(parse_protected_core_sets(None), (frozenset(), ()))
        self.assertEqual(
            parse_protected_core_sets("Speed, Penetration"),
            (frozenset({"Speed", "Penetration"}), ()),
        )
        for bad_raw, bad_tokens in (
            ("speed", ("speed",)),
            ("速度", ("速度",)),
            ("Sped", ("Sped",)),
            ("Speed,FakeSet", ("FakeSet",)),
            ("Speed,Penetration,速度", ("速度",)),
        ):
            valid_sets, invalid_tokens = parse_protected_core_sets(bad_raw)
            self.assertEqual(invalid_tokens, bad_tokens, msg=bad_raw)
            self.assertNotIn(bad_tokens[0], MONTHLY_GEM_SET_OPTIONS, msg=bad_raw)
            self.assertTrue(set(invalid_tokens).isdisjoint(valid_sets), msg=bad_raw)
            cfg = _FakeConfig(
                weekly_enable=True,
                demand_plan_path="",
                protected_core_sets=bad_raw,
            )
            dev = _FakeDevice()
            tower = AlchemistTower(cfg, device=dev)
            ok, done = tower._run_weekly_charms(now=now)
            self.assertFalse(ok, msg=bad_raw)
            self.assertFalse(done, msg=bad_raw)
            self.assertEqual(dev.clicks, [], msg=bad_raw)
            self.assertEqual(dev.swipes, [], msg=bad_raw)
            self.assertNotIn(
                "SanctuaryDaily.AlchemistTowerRuntime.WeeklyCharmLastDone",
                cfg._store,
                msg=bad_raw,
            )

    def test_p2_4_weekly_missing_config_keys_use_global_defaults(self):
        now = datetime(2026, 12, 30, 23, 55, 0, tzinfo=timezone(timedelta(hours=8)))
        self.assertEqual(DEFAULT_DEMAND_PLAN_PATH, "./log/alchemist_demand.json")
        self.assertEqual(DEFAULT_PROTECTED_CORE_SETS, "")
        cfg = _FakeConfig(weekly_enable=True)
        delattr(cfg, "AlchemistTower_DemandPlanPath")
        delattr(cfg, "AlchemistTower_ProtectedCoreSets")
        cfg._store.pop("SanctuaryDaily.AlchemistTower.DemandPlanPath")
        cfg._store.pop("SanctuaryDaily.AlchemistTower.ProtectedCoreSets")
        dev = _FakeDevice()
        tower = AlchemistTower(cfg, device=dev)
        with (
            patch.object(tower, "_safe_click", return_value=False),
            self.assertLogs(logger, level="INFO") as logs,
        ):
            ok, done = tower._run_weekly_charms(now=now)
        self.assertFalse(ok)
        self.assertFalse(done)
        self.assertEqual(dev.clicks, [])
        joined = "\n".join(logs.output)
        self.assertIn(DEFAULT_DEMAND_PLAN_PATH, joined)
        self.assertIn("file_not_found", joined)

    def test_p1_2_empty_protected_config_skips_badges_and_plan_still_protects(self):
        now = datetime(2026, 12, 30, 23, 55, 0, tzinfo=timezone(timedelta(hours=8)))
        img_06d, cells_06d, _ = self._build_synthetic_06d_image_and_cells()

        def run_weekly_once(
            cfg: _FakeConfig, image: np.ndarray
        ) -> tuple[bool, bool, list[str], _FakeDevice, list[str]]:
            dev = _FakeDevice()
            dev.image = image
            tower = AlchemistTower(cfg, device=dev)
            state: dict[str, Any] = {"page": "tab1_cards", "selected": False}

            def on_click(name: str, _area: tuple[int, int, int, int]):
                if name.startswith("AlchemistWeeklyCraft_"):
                    state["page"] = "core_select"
                    state["selected"] = False
                elif name.startswith("AlchemistCoreCell_"):
                    state["selected"] = True

            dev.on_click = on_click

            def fake_ocr(area, name):
                if state["page"] == "tab1_cards":
                    return [
                        ("上级装备强化石", (285, 385, 415, 412)),
                        ("4/4", (264, 455, 301, 481)),
                        ("炼制", (360, 452, 408, 481)),
                        ("上级饰品强化石", (573, 382, 704, 412)),
                        ("0/4", (555, 455, 591, 481)),
                        ("炼制", (649, 452, 699, 481)),
                    ]
                needed = "400/400" if state["selected"] else "0/400"
                btn = "炼制4次" if state["selected"] else "炼制0次"
                rows: list[tuple[str, tuple[int, int, int, int]]] = [
                    ("所需材料", (295, 486, 390, 514)),
                    (needed, (578, 486, 650, 514)),
                    ("持有材料", (898, 84, 982, 112)),
                    (btn, (1080, 656, 1185, 684)),
                ]
                for stock_val, box in cells_06d:
                    rows.append((f"{stock_val:,}", box))
                return rows

            with (
                patch.object(tower, "_ocr_area_items", side_effect=fake_ocr),
                patch.object(tower, "_appear_button", return_value=False),
                patch.object(tower, "_is_register_max_checked", return_value=True),
                patch.object(tower, "_confirm_or_complete_craft", return_value=False),
                patch.object(tower, "_exit_tab1_core_select_page", return_value=False),
                self.assertLogs(logger, level="INFO") as logs,
            ):
                ok, done = tower._run_weekly_charms(now=now)
            return ok, done, [n for n, _ in dev.clicks], dev, logs.output

        with tempfile.TemporaryDirectory() as tmp:
            missing_plan = str(Path(tmp) / "missing.json")
            # Empty config + unavailable plan: badge filtering is skipped (no template scan, no scroll)
            ok0, done0, clicks0, dev0, logs0 = run_weekly_once(
                _FakeConfig(
                    weekly_enable=True,
                    demand_plan_path=missing_plan,
                    protected_core_sets="",
                ),
                img_06d,
            )
            self.assertFalse(ok0)
            self.assertFalse(done0)
            self.assertIn("AlchemistCoreCell_3264", clicks0)
            self.assertEqual(dev0.swipes, [])
            self.assertFalse(any("skipping core cell" in ln for ln in logs0))

            # Empty config + valid plan protected_core_sets: plan protection still applies
            plan_path = self._write_plan(
                Path(tmp),
                self._valid_plan_payload(protected_core_sets=["Speed", "Counter"]),
            )
            ok1, done1, clicks1, dev1, logs1 = run_weekly_once(
                _FakeConfig(
                    weekly_enable=True,
                    demand_plan_path=str(plan_path),
                    protected_core_sets="",
                ),
                img_06d,
            )
            self.assertFalse(ok1)
            self.assertFalse(done1)
            self.assertIn("AlchemistCoreCell_2915", clicks1)
            self.assertNotIn("AlchemistCoreCell_3264", clicks1)
            self.assertNotIn("AlchemistCoreCell_822", clicks1)
            self.assertEqual(dev1.swipes, [])
            self.assertTrue(any("skipping core cell" in ln for ln in logs1))

    def test_06d_core_badges_skip_protected_and_unknown_and_hit_critical_or_hit(self):
        protected, invalid_tokens = parse_protected_core_sets(
            "Speed,Penetration,Immunity,Counter"
        )
        self.assertEqual(invalid_tokens, ())
        self.assertEqual(protected, frozenset({"Speed", "Penetration", "Immunity", "Counter"}))
        img, cells, expected = self._build_synthetic_06d_image_and_cells()

        badges: dict[tuple[int, int, int, int], str] = {}
        for _, box in cells:
            name, score, margin = identify_core_cell_badge(img, box)
            self.assertEqual(name, expected[box], msg=f"box={box} score={score:.3f} margin={margin:.3f}")
            badges[box] = name

        # Must skip 3,264 (Speed), 822 (Counter), 773 (Penetration), 480 (UNKNOWN) -> hit 2,915 (Critical)
        status, sel_box, sel_stock = select_safe_core_cell(
            cells,
            needed_max=400,
            floor=100,
            register_max_checked=True,
            protected_sets=protected,
            cell_badges=badges,
        )
        self.assertEqual(status, "ok")
        self.assertEqual(sel_stock, 2915)
        assert sel_box is not None
        self.assertEqual(badges[sel_box], "Critical")

        # If Critical is also protected -> hit 2,811 (Hit)
        status2, sel_box2, sel_stock2 = select_safe_core_cell(
            cells,
            needed_max=400,
            floor=100,
            register_max_checked=True,
            protected_sets=protected | {"Critical"},
            cell_badges=badges,
        )
        self.assertEqual(status2, "ok")
        self.assertEqual(sel_stock2, 2811)
        assert sel_box2 is not None
        self.assertEqual(badges[sel_box2], "Hit")

        # Blank image -> all UNKNOWN -> Fail-Closed refusal
        blank = np.zeros((720, 1280, 3), dtype=np.uint8)
        blank_badges = {box: identify_core_cell_badge(blank, box)[0] for _, box in cells}
        self.assertTrue(all(v == "UNKNOWN" for v in blank_badges.values()))
        status_blank, box_blank, _ = select_safe_core_cell(
            cells,
            needed_max=400,
            floor=100,
            register_max_checked=True,
            protected_sets=protected,
            cell_badges=blank_badges,
        )
        self.assertEqual(status_blank, "all_protected_or_unknown")
        self.assertIsNone(box_blank)

        # Optional local live-capture regression when E7_LIVE_06D_PNG is explicitly provided
        live_06d_env = os.environ.get("E7_LIVE_06D_PNG", "").strip()
        live_06d = Path(live_06d_env) if live_06d_env else None
        if live_06d is not None and live_06d.is_file():
            live_img = np.array(Image.open(live_06d).convert("RGB"))
            live_badges = {box: identify_core_cell_badge(live_img, box)[0] for _, box in cells}
            for _, box in cells:
                self.assertEqual(live_badges[box], expected[box])
            st_live, box_live, stock_live = select_safe_core_cell(
                cells,
                needed_max=400,
                floor=100,
                register_max_checked=True,
                protected_sets=protected,
                cell_badges=live_badges,
            )
            self.assertEqual(st_live, "ok")
            self.assertEqual(stock_live, 2915)
            assert box_live is not None
            self.assertEqual(live_badges[box_live], "Critical")

    def test_tab1_dynamic_charm_order_protected_scroll_and_fail_closed_no_lock(self):
        now = datetime(2026, 12, 30, 23, 55, 0, tzinfo=timezone(timedelta(hours=8)))
        img_06d, cells_06d, _ = self._build_synthetic_06d_image_and_cells()
        blank_img = np.zeros((720, 1280, 3), dtype=np.uint8)

        with tempfile.TemporaryDirectory() as tmp:
            plan_path = self._write_plan(
                Path(tmp),
                self._valid_plan_payload(
                    weekly_charm_order=["accessory_charm", "equipment_charm"],
                    protected_core_sets=["Speed", "Penetration", "Immunity", "Counter"],
                ),
            )
            cfg = _FakeConfig(
                weekly_enable=True,
                core_floor=100,
                demand_plan_path=str(plan_path),
                protected_core_sets="Speed",
            )
            dev = _FakeDevice()
            tower = AlchemistTower(cfg, device=dev)

            state: dict[str, Any] = {
                "page": "tab1_cards",
                "eq_remain": 4,
                "acc_remain": 4,
                "core_scrolls": 0,
                "selected": False,
                "active_kind": None,
                "crafted_order": [],
            }

            def on_click(name: str, area: tuple[int, int, int, int]):
                if name.startswith("AlchemistWeeklyCraft_"):
                    state["active_kind"] = name.replace("AlchemistWeeklyCraft_", "")
                    state["page"] = "core_select"
                    state["core_scrolls"] = 0
                    state["selected"] = False
                    # Scroll 0 shows blank/unknown image so tower MUST scroll down once to find Critical!
                    dev.image = blank_img
                elif name.startswith("AlchemistCoreCell_"):
                    state["selected"] = True
                elif name.startswith("AlchemistTab1CoreCraft_"):
                    kind = state["active_kind"]
                    state["crafted_order"].append((kind, area))
                    if kind == "accessory_charm":
                        state["acc_remain"] = 0
                    else:
                        state["eq_remain"] = 0
                    state["page"] = "tab1_cards"

            dev.on_click = on_click
            orig_swipe = dev.swipe

            def on_swipe(start, end, duration=(0.3, 0.4)):
                orig_swipe(start, end, duration=duration)
                state["core_scrolls"] += 1
                # Reveal 06d badges on scroll 1
                dev.image = img_06d

            dev.swipe = on_swipe  # type: ignore[method-assign]

            def fake_ocr(area, name):
                if state["page"] == "tab1_cards":
                    return [
                        ("上级装备强化石", (285, 385, 415, 412)),
                        (f"{state['eq_remain']}/4", (264, 455, 301, 481)),
                        ("炼制", (360, 452, 408, 481)),
                        ("上级饰品强化石", (573, 382, 704, 412)),
                        (f"{state['acc_remain']}/4", (555, 455, 591, 481)),
                        ("炼制", (649, 452, 699, 481)),
                    ]
                needed = "400/400" if state["selected"] else "0/400"
                btn = "炼制4次" if state["selected"] else "炼制0次"
                rows: list[tuple[str, tuple[int, int, int, int]]] = [
                    ("所需材料", (295, 486, 390, 514)),
                    (needed, (578, 486, 650, 514)),
                    ("持有材料", (898, 84, 982, 112)),
                    (btn, (1080, 656, 1185, 684)),
                ]
                for stock_val, box in cells_06d:
                    rows.append((f"{stock_val:,}", box))
                return rows

            with (
                patch("tasks.sanctuary.alchemist_tower.server_time_offset", return_value=timedelta(0)),
                patch.object(tower, "_ocr_area_items", side_effect=fake_ocr),
                patch.object(tower, "_appear_button", return_value=False),
                patch.object(tower, "_is_in_sanctuary", return_value=False),
                patch.object(tower, "_is_in_main", return_value=False),
                patch.object(tower, "_is_register_max_checked", return_value=True),
                patch.object(tower, "_confirm_or_complete_craft", return_value=True),
            ):
                ok, done = tower._run_weekly_charms(now=now)

            self.assertTrue(ok)
            self.assertTrue(done)
            # Demand plan ordered accessory_charm first, then equipment_charm
            self.assertEqual([k for k, _ in state["crafted_order"]], ["accessory_charm", "equipment_charm"])
            # Must have clicked 2,915 (Critical) and NEVER 3,264 (Speed)
            core_clicks = [name for name, _ in dev.clicks if name.startswith("AlchemistCoreCell_")]
            self.assertEqual(core_clicks, ["AlchemistCoreCell_2915", "AlchemistCoreCell_2915"])
            self.assertEqual(len(dev.swipes), 2)

            # All-protected / all-unknown across 2 scrolls -> safe exit without locking week
            dev2 = _FakeDevice()
            dev2.image = blank_img
            tower2 = AlchemistTower(cfg, device=dev2)
            state2: dict[str, Any] = {"page": "tab1_cards"}

            def on_click2(name: str, _area):
                if name.startswith("AlchemistWeeklyCraft_"):
                    state2["page"] = "core_select"
                elif name in ("AlchemistBackFallback", "BACK"):
                    state2["page"] = "tab1_cards"

            dev2.on_click = on_click2

            def fake_ocr2(area, name):
                if state2["page"] == "tab1_cards":
                    return [
                        ("上级装备强化石", (285, 385, 415, 412)),
                        ("4/4", (264, 455, 301, 481)),
                        ("炼制", (360, 452, 408, 481)),
                        ("上级饰品强化石", (573, 382, 704, 412)),
                        ("4/4", (555, 455, 591, 481)),
                        ("炼制", (649, 452, 699, 481)),
                    ]
                return [
                    ("所需材料", (295, 486, 390, 514)),
                    ("0/400", (578, 486, 650, 514)),
                    ("持有材料", (898, 84, 982, 112)),
                    ("炼制0次", (1080, 656, 1185, 684)),
                    ("3,264", (916, 257, 964, 278)),
                ]

            with (
                patch.object(tower2, "_ocr_area_items", side_effect=fake_ocr2),
                patch.object(tower2, "_appear_button", return_value=False),
                patch.object(tower2, "_is_in_sanctuary", return_value=False),
                patch.object(tower2, "_is_in_main", return_value=False),
                patch.object(tower2, "_is_register_max_checked", return_value=True),
            ):
                ok2, done2 = tower2._run_weekly_charms(now=now)

            self.assertTrue(ok2)
            self.assertFalse(done2)
            self.assertEqual(len(dev2.swipes), 2)
            self.assertFalse(any(n.startswith("AlchemistCoreCell_") for n, _ in dev2.clicks))

    def test_tab2_demand_plan_fail_closed_when_invalid_never_falls_back(self):
        now = datetime(2026, 12, 30, 23, 55, 0, tzinfo=timezone(timedelta(hours=8)))
        with tempfile.TemporaryDirectory() as tmp:
            bad_path = self._write_plan(
                Path(tmp),
                self._valid_plan_payload(
                    monthly_gem_queue=[{"set": "Speed", "stat": "Random"}]
                ),
            )
            cfg = _FakeConfig(
                monthly_enable=True,
                monthly_gem_mode="demand_plan",
                demand_plan_path=str(bad_path),
                gem_set="Speed",
                gem_stat="Speed",
            )
            dev = _FakeDevice()
            tower = AlchemistTower(cfg, device=dev)
            ok, checked = tower._run_monthly_gems(now=now)
            self.assertFalse(ok)
            self.assertFalse(checked)
            self.assertEqual(dev.clicks, [])

    def test_tab2_demand_plan_queue_scroll_reset_settle_wait_and_daily_cooldown(self):
        now = datetime(2026, 12, 30, 20, 0, 0, tzinfo=timezone(timedelta(hours=8)))
        with tempfile.TemporaryDirectory() as tmp:
            # Candidate 1: Penetration (scroll=1) at 0/2 -> skip!
            # Candidate 2: Speed (scroll=0) + HealthPercent at 2/2 -> must scroll back UP, craft once,
            # wait 2 stale frames during post-craft settle without double-clicking, then stop on low powder!
            plan_path = self._write_plan(
                Path(tmp),
                self._valid_plan_payload(
                    generated_at="2026-12-30T19:50:00+08:00",
                    monthly_gem_queue=[
                        {"set": "Penetration", "stat": "CriticalChance", "tier": "hard_deficit"},
                        {"set": "Speed", "stat": "HealthPercent", "tier": "hard_deficit"},
                    ],
                ),
            )
            cfg = _FakeConfig(
                update="18:00",
                monthly_enable=True,
                monthly_gem_mode="demand_plan",
                demand_plan_path=str(plan_path),
                powder_floor=10,
            )
            dev = _FakeDevice()
            tower = AlchemistTower(cfg, device=dev)

            state: dict[str, Any] = {
                "selected_set": None,
                "selected_stat": None,
                "powder": 100,  # 100 >= 84 + 10 -> 1 craft leaves 16 (< 94) -> stop cleanly
                "quotas": {"Penetration": 0, "Speed": 2},
                "stale_settle_polls": 0,
                "craft_clicks": 0,
            }

            def on_click(name: str, _area):
                if name.startswith("AlchemistGemSet_"):
                    state["selected_set"] = name.replace("AlchemistGemSet_", "")
                    state["selected_stat"] = None
                elif name.startswith("AlchemistGemStat_"):
                    state["selected_stat"] = name.replace("AlchemistGemStat_", "")
                elif name == "AlchemistGemCraftButton":
                    state["craft_clicks"] += 1
                    # Simulate animation lag: 2 stale settle polls before quota/powder drop
                    state["stale_settle_polls"] = 2

            dev.on_click = on_click

            def fake_ocr(area, name):
                if name == "AlchemistTab2Settle" and state["stale_settle_polls"] > 0:
                    state["stale_settle_polls"] -= 1
                    if state["stale_settle_polls"] == 0:
                        state["powder"] = 16
                        state["quotas"]["Speed"] = 1

                rows: list[tuple[str, tuple[int, int, int, int]]] = [
                    ("炼制转换石", (910, 88, 1040, 122)),
                    ("所需材料", (295, 486, 390, 514)),
                    (f"{state['powder']}/84", (578, 486, 650, 514)),
                ] + list(FIXTURE_TAB2_STAT_ROWS)

                s_set = state["selected_set"]
                s_stat = state["selected_stat"]
                if s_set == "Penetration":
                    rows.append((f"{state['quotas']['Penetration']}/2", (955, 654, 1005, 686)))
                    if s_stat == "CritRate":
                        rows.append(("上级暴击率转换石【穿透套装】", (350, 415, 610, 445)))
                elif s_set == "Speed":
                    rows.append((f"{state['quotas']['Speed']}/2", (955, 654, 1005, 686)))
                    if s_stat == "HealthPercent":
                        rows.append(("上级生命值（%）转换石【速度套装】", (350, 415, 630, 445)))
                return rows

            with (
                patch("tasks.sanctuary.alchemist_tower.server_time_offset", return_value=timedelta(0)),
                patch.object(tower, "_enter_alchemist_tower", return_value=True),
                patch.object(tower, "_return_to_sanctuary", return_value=True),
                patch.object(tower, "_ocr_area_items", side_effect=fake_ocr),
                patch.object(tower, "_appear_button", return_value=False),
                patch.object(tower, "_confirm_or_complete_craft", return_value=True),
            ):
                ok = tower.run(already_in_sanctuary=True, now=now)

            self.assertTrue(ok)
            # Crafted exactly once (settle wait prevented double-click during animation lag)
            self.assertEqual(state["craft_clicks"], 1)
            # Swiped down for Penetration (y_start > y_end), then swiped UP for Speed (y_start < y_end)
            self.assertEqual(len(dev.swipes), 2)
            self.assertGreater(dev.swipes[0][0][1], dev.swipes[0][1][1])
            self.assertLess(dev.swipes[1][0][1], dev.swipes[1][1][1])

            # Daily cooldown: MonthlyGemLastChecked persisted (NOT MonthlyGemLastDone)
            self.assertEqual(cfg.AlchemistTowerRuntime_MonthlyGemLastDone, "")
            self.assertTrue(is_monthly_gem_checked_today(cfg, now=now))
            self.assertFalse(should_run_alchemist_tower(cfg, now=now + timedelta(hours=2)))
            # Next day after 18:00 reset -> due again!
            next_day = datetime(2026, 12, 31, 18, 5, 0, tzinfo=timezone(timedelta(hours=8)))
            self.assertFalse(is_monthly_gem_checked_today(cfg, now=next_day))
            self.assertTrue(should_run_alchemist_tower(cfg, now=next_day))
            # Direct helper sanity check
            mark_monthly_gem_checked(cfg, now=next_day)
            self.assertTrue(is_monthly_gem_checked_today(cfg, now=next_day))

    def test_tab2_post_craft_settle_abort_propagates_in_fixed_and_demand_plan(self):
        now = datetime(2026, 12, 30, 20, 0, 0, tzinfo=timezone(timedelta(hours=8)))

        # 1) Direct settle helper: unexpected popup -> cancel and return (False, None)
        dev_popup = _FakeDevice()
        tower_popup = AlchemistTower(_FakeConfig(monthly_enable=True), device=dev_popup)
        cancelled: list[str] = []
        with (
            patch.object(
                tower_popup,
                "_appear_button",
                side_effect=lambda btn: btn is POPUP_CANCEL,
            ),
            patch.object(
                tower_popup,
                "_cancel_popup_or_raise",
                side_effect=lambda *, reason: cancelled.append(reason),
            ),
        ):
            ok_p, ocr_p = tower_popup._wait_monthly_gem_post_craft_settle(
                prev_quota=2, prev_powder=200
            )
        self.assertFalse(ok_p)
        self.assertIsNone(ocr_p)
        self.assertEqual(cancelled, ["unexpected_popup_during_tab2_settle"])

        # 2) Direct settle helper: stuck/forbidden TOUCH_TO_CLOSE -> return (False, None)
        dev_overlay = _FakeDevice()
        tower_overlay = AlchemistTower(_FakeConfig(monthly_enable=True), device=dev_overlay)
        with (
            patch.object(
                tower_overlay,
                "_appear_button",
                side_effect=lambda btn: btn is TOUCH_TO_CLOSE,
            ),
            patch.object(tower_overlay, "_dismiss_safe_reward_overlay", return_value=False),
        ):
            ok_o, ocr_o = tower_overlay._wait_monthly_gem_post_craft_settle(
                prev_quota=2, prev_powder=200
            )
        self.assertFalse(ok_o)
        self.assertIsNone(ocr_o)

        # 3) _run_monthly_gems_fixed must immediately abort (False, False) when settle fails
        cfg_fixed = _FakeConfig(
            monthly_enable=True,
            monthly_gem_mode="fixed",
            gem_set="Speed",
            gem_stat="HealthPercent",
            powder_floor=0,
        )
        dev_fixed = _FakeDevice()
        tower_fixed = AlchemistTower(cfg_fixed, device=dev_fixed)
        fixed_state = {"craft_clicks": 0, "overlay_stuck": False}

        def fixed_on_click(name: str, _area):
            if name == "AlchemistGemCraftButton":
                fixed_state["craft_clicks"] += 1
                fixed_state["overlay_stuck"] = True

        dev_fixed.on_click = fixed_on_click

        def fixed_ocr(area, name):
            return [
                ("炼制转换石", (910, 88, 1040, 122)),
                ("所需材料", (295, 486, 390, 514)),
                ("200/84", (578, 486, 650, 514)),
                ("2/2", (955, 654, 1005, 686)),
                ("上级生命值（%）转换石【速度套装】", (350, 415, 630, 445)),
            ] + list(FIXTURE_TAB2_STAT_ROWS)

        with (
            patch.object(tower_fixed, "_ocr_area_items", side_effect=fixed_ocr),
            patch.object(
                tower_fixed,
                "_appear_button",
                side_effect=lambda btn: fixed_state["overlay_stuck"] and btn is TOUCH_TO_CLOSE,
            ),
            patch.object(tower_fixed, "_dismiss_safe_reward_overlay", return_value=False),
            patch.object(tower_fixed, "_confirm_or_complete_craft", return_value=True),
        ):
            ok_fixed, done_fixed = tower_fixed._run_monthly_gems_fixed()
        self.assertFalse(ok_fixed)
        self.assertFalse(done_fixed)
        self.assertEqual(fixed_state["craft_clicks"], 1)

        # 4) _run_monthly_gems_demand_plan must immediately abort (False, False) when settle fails
        with tempfile.TemporaryDirectory() as tmp:
            plan_path = self._write_plan(
                Path(tmp),
                self._valid_plan_payload(
                    generated_at="2026-12-30T19:50:00+08:00",
                    monthly_gem_queue=[
                        {"set": "Speed", "stat": "HealthPercent", "tier": "hard_deficit"},
                        {"set": "Hit", "stat": "HealthPercent", "tier": "hard_deficit"},
                    ],
                ),
            )
            cfg_dyn = _FakeConfig(
                monthly_enable=True,
                monthly_gem_mode="demand_plan",
                demand_plan_path=str(plan_path),
                powder_floor=0,
            )
            dev_dyn = _FakeDevice()
            tower_dyn = AlchemistTower(cfg_dyn, device=dev_dyn)
            dyn_state = {"craft_clicks": 0, "popup_after_craft": False}
            dyn_cancelled: list[str] = []

            def dyn_on_click(name: str, _area):
                if name == "AlchemistGemCraftButton":
                    dyn_state["craft_clicks"] += 1
                    dyn_state["popup_after_craft"] = True

            dev_dyn.on_click = dyn_on_click

            with (
                patch.object(tower_dyn, "_ocr_area_items", side_effect=fixed_ocr),
                patch.object(
                    tower_dyn,
                    "_appear_button",
                    side_effect=lambda btn: dyn_state["popup_after_craft"]
                    and btn is POPUP_CONFIRM,
                ),
                patch.object(
                    tower_dyn,
                    "_cancel_popup_or_raise",
                    side_effect=lambda *, reason: dyn_cancelled.append(reason),
                ),
                patch.object(tower_dyn, "_confirm_or_complete_craft", return_value=True),
            ):
                ok_dyn, checked_dyn = tower_dyn._run_monthly_gems_demand_plan(now=now)
            self.assertFalse(ok_dyn)
            self.assertFalse(checked_dyn)
            self.assertEqual(dyn_state["craft_clicks"], 1)
            self.assertEqual(dyn_cancelled, ["unexpected_popup_during_tab2_settle"])
            self.assertFalse(any(n == "AlchemistGemSet_Hit" for n, _ in dev_dyn.clicks))

    def test_tab2_demand_plan_scroll_and_set_click_guard_intercepts_popup_and_overlay(self):
        now = datetime(2026, 12, 30, 20, 0, 0, tzinfo=timezone(timedelta(hours=8)))
        tab2_init_ocr: list[tuple[str, tuple[int, int, int, int]]] = [
            ("炼制转换石", (910, 88, 1040, 122)),
            ("所需材料", (295, 486, 390, 514)),
            ("200/84", (578, 486, 650, 514)),
        ] + list(FIXTURE_TAB2_STAT_ROWS)

        with tempfile.TemporaryDirectory() as tmp:
            # A) Popup appears BEFORE scroll down (Penetration requires scroll=1) -> 0 swipes, 0 set clicks
            plan_pen = self._write_plan(
                Path(tmp),
                self._valid_plan_payload(
                    generated_at="2026-12-30T19:50:00+08:00",
                    monthly_gem_queue=[
                        {"set": "Penetration", "stat": "CriticalChance", "tier": "hard_deficit"},
                    ],
                ),
                name="plan_pen.json",
            )
            cfg_a = _FakeConfig(
                monthly_enable=True,
                monthly_gem_mode="demand_plan",
                demand_plan_path=str(plan_pen),
            )
            dev_a = _FakeDevice()
            tower_a = AlchemistTower(cfg_a, device=dev_a)
            cancelled_a: list[str] = []
            with (
                patch.object(tower_a, "_switch_to_tab2", return_value=tab2_init_ocr),
                patch.object(
                    tower_a,
                    "_appear_button",
                    side_effect=lambda btn: btn is POPUP_CANCEL,
                ),
                patch.object(
                    tower_a,
                    "_cancel_popup_or_raise",
                    side_effect=lambda *, reason: cancelled_a.append(reason),
                ),
            ):
                ok_a, checked_a = tower_a._run_monthly_gems_demand_plan(now=now)
            self.assertFalse(ok_a)
            self.assertFalse(checked_a)
            self.assertEqual(dev_a.swipes, [])
            self.assertEqual(dev_a.clicks, [])
            self.assertEqual(cancelled_a, ["unexpected_popup_before_tab2_scroll"])

            # B) Popup appears AFTER scroll down -> 1 swipe, 0 set clicks, cancelled immediately
            dev_b = _FakeDevice()
            tower_b = AlchemistTower(cfg_a, device=dev_b)
            cancelled_b: list[str] = []
            with (
                patch.object(tower_b, "_switch_to_tab2", return_value=tab2_init_ocr),
                patch.object(
                    tower_b,
                    "_appear_button",
                    side_effect=lambda btn: len(dev_b.swipes) >= 1 and btn is POPUP_CONFIRM,
                ),
                patch.object(
                    tower_b,
                    "_cancel_popup_or_raise",
                    side_effect=lambda *, reason: cancelled_b.append(reason),
                ),
            ):
                ok_b, checked_b = tower_b._run_monthly_gems_demand_plan(now=now)
            self.assertFalse(ok_b)
            self.assertFalse(checked_b)
            self.assertEqual(len(dev_b.swipes), 1)
            self.assertEqual(dev_b.clicks, [])
            self.assertEqual(cancelled_b, ["unexpected_popup_after_tab2_scroll"])

            # C) Undismissable TOUCH_TO_CLOSE appears BEFORE set_area click (scroll=0 Speed) -> 0 clicks
            plan_speed = self._write_plan(
                Path(tmp),
                self._valid_plan_payload(
                    generated_at="2026-12-30T19:50:00+08:00",
                    monthly_gem_queue=[
                        {"set": "Speed", "stat": "HealthPercent", "tier": "hard_deficit"},
                    ],
                ),
                name="plan_speed.json",
            )
            cfg_c = _FakeConfig(
                monthly_enable=True,
                monthly_gem_mode="demand_plan",
                demand_plan_path=str(plan_speed),
            )
            dev_c = _FakeDevice()
            tower_c = AlchemistTower(cfg_c, device=dev_c)
            with (
                patch.object(tower_c, "_switch_to_tab2", return_value=tab2_init_ocr),
                patch.object(
                    tower_c,
                    "_appear_button",
                    side_effect=lambda btn: btn is TOUCH_TO_CLOSE,
                ),
                patch.object(tower_c, "_dismiss_safe_reward_overlay", return_value=False),
            ):
                ok_c, checked_c = tower_c._run_monthly_gems_demand_plan(now=now)
            self.assertFalse(ok_c)
            self.assertFalse(checked_c)
            self.assertEqual(dev_c.clicks, [])

            # D) Popup appears AFTER scroll UP (Penetration 0/2 -> scroll back up for Speed) -> never clicks Speed
            plan_two = self._write_plan(
                Path(tmp),
                self._valid_plan_payload(
                    generated_at="2026-12-30T19:50:00+08:00",
                    monthly_gem_queue=[
                        {"set": "Penetration", "stat": "CriticalChance", "tier": "hard_deficit"},
                        {"set": "Speed", "stat": "HealthPercent", "tier": "hard_deficit"},
                    ],
                ),
                name="plan_two.json",
            )
            cfg_d = _FakeConfig(
                monthly_enable=True,
                monthly_gem_mode="demand_plan",
                demand_plan_path=str(plan_two),
            )
            dev_d = _FakeDevice()
            tower_d = AlchemistTower(cfg_d, device=dev_d)
            cancelled_d: list[str] = []

            def ocr_d(area, name):
                return tab2_init_ocr + [("0/2", (955, 654, 1005, 686))]

            with (
                patch.object(tower_d, "_switch_to_tab2", return_value=tab2_init_ocr),
                patch.object(tower_d, "_ocr_area_items", side_effect=ocr_d),
                patch.object(
                    tower_d,
                    "_appear_button",
                    side_effect=lambda btn: len(dev_d.swipes) >= 2 and btn is POPUP_CANCEL,
                ),
                patch.object(
                    tower_d,
                    "_cancel_popup_or_raise",
                    side_effect=lambda *, reason: cancelled_d.append(reason),
                ),
            ):
                ok_d, checked_d = tower_d._run_monthly_gems_demand_plan(now=now)
            self.assertFalse(ok_d)
            self.assertFalse(checked_d)
            self.assertEqual(len(dev_d.swipes), 2)
            self.assertEqual(
                [name for name, _ in dev_d.clicks],
                ["AlchemistGemSet_Penetration"],
            )
            self.assertEqual(cancelled_d, ["unexpected_popup_after_tab2_scroll"])

    def test_tab2_demand_plan_skips_exhausted_set_without_reclick_or_budget_cost(self):
        now = datetime(2026, 12, 30, 20, 0, 0, tzinfo=timezone(timedelta(hours=8)))
        # 5 Speed candidates (all 0/2) + 8 other exhausted sets + 10th distinct set Hit (2/2) + 11th Resist
        # Because the 4 duplicate Speed candidates are skipped via exhausted_sets without consuming
        # MAX_DEMAND_CANDIDATES (= 10) budget, Hit (queue index #14, distinct #10) MUST be reached and crafted.
        queue_entries: list[dict[str, object]] = [
            {"set": "Speed", "stat": "HealthPercent", "tier": "hard_deficit"},
            {"set": "Speed", "stat": "AttackPercent", "tier": "hard_deficit"},
            {"set": "Speed", "stat": "CriticalDamage", "tier": "hard_deficit"},
            {"set": "Speed", "stat": "DefensePercent", "tier": "hard_deficit"},
            {"set": "Speed", "stat": "CriticalChance", "tier": "hard_deficit"},
            {"set": "Health", "stat": "HealthPercent", "tier": "hard_deficit"},
            {"set": "Defense", "stat": "HealthPercent", "tier": "hard_deficit"},
            {"set": "Attack", "stat": "HealthPercent", "tier": "hard_deficit"},
            {"set": "Critical", "stat": "HealthPercent", "tier": "hard_deficit"},
            {"set": "Immunity", "stat": "HealthPercent", "tier": "hard_deficit"},
            {"set": "Counter", "stat": "HealthPercent", "tier": "hard_deficit"},
            {"set": "Lifesteal", "stat": "HealthPercent", "tier": "hard_deficit"},
            {"set": "Destruction", "stat": "HealthPercent", "tier": "hard_deficit"},
            {"set": "Hit", "stat": "HealthPercent", "tier": "hard_deficit"},
            {"set": "Resist", "stat": "HealthPercent", "tier": "hard_deficit"},
        ]

        with tempfile.TemporaryDirectory() as tmp:
            plan_path = self._write_plan(
                Path(tmp),
                self._valid_plan_payload(
                    generated_at="2026-12-30T19:50:00+08:00",
                    monthly_gem_queue=queue_entries,
                ),
            )
            cfg = _FakeConfig(
                monthly_enable=True,
                monthly_gem_mode="demand_plan",
                demand_plan_path=str(plan_path),
                powder_floor=0,
            )
            dev = _FakeDevice()
            tower = AlchemistTower(cfg, device=dev)

            state: dict[str, Any] = {
                "selected_set": None,
                "selected_stat": None,
                "powder": 200,
                "hit_quota": 2,
                "craft_clicks": 0,
            }

            def on_click(name: str, _area):
                if name.startswith("AlchemistGemSet_"):
                    state["selected_set"] = name.replace("AlchemistGemSet_", "")
                    state["selected_stat"] = None
                elif name.startswith("AlchemistGemStat_"):
                    state["selected_stat"] = name.replace("AlchemistGemStat_", "")
                elif name == "AlchemistGemCraftButton":
                    state["craft_clicks"] += 1
                    state["powder"] -= 84
                    state["hit_quota"] -= 1

            dev.on_click = on_click

            def fake_ocr(area, name):
                rows: list[tuple[str, tuple[int, int, int, int]]] = [
                    ("炼制转换石", (910, 88, 1040, 122)),
                    ("所需材料", (295, 486, 390, 514)),
                    (f"{state['powder']}/84", (578, 486, 650, 514)),
                ] + list(FIXTURE_TAB2_STAT_ROWS)
                if state["selected_set"] == "Hit":
                    rows.append((f"{state['hit_quota']}/2", (955, 654, 1005, 686)))
                    if state["selected_stat"] == "HealthPercent":
                        rows.append(("上级生命值（%）转换石【命中套装】", (350, 415, 630, 445)))
                elif state["selected_set"] is not None:
                    rows.append(("0/2", (955, 654, 1005, 686)))
                return rows

            with (
                patch.object(tower, "_ocr_area_items", side_effect=fake_ocr),
                patch.object(tower, "_appear_button", return_value=False),
                patch.object(tower, "_confirm_or_complete_craft", return_value=True),
            ):
                ok, checked = tower._run_monthly_gems_demand_plan(now=now)

            self.assertTrue(ok)
            self.assertTrue(checked)
            set_clicks = [n for n, _ in dev.clicks if n.startswith("AlchemistGemSet_")]
            # Speed must be clicked ONLY once (4 duplicates skipped without re-click or OCR)
            self.assertEqual(set_clicks.count("AlchemistGemSet_Speed"), 1)
            # Hit (10th distinct set, 14th queue entry) MUST be reached and crafted twice
            self.assertEqual(set_clicks.count("AlchemistGemSet_Hit"), 1)
            self.assertEqual(state["craft_clicks"], 2)
            # 11th distinct set (Resist) must NOT be clicked (budget capped at 10 distinct candidates)
            self.assertNotIn("AlchemistGemSet_Resist", set_clicks)
            self.assertEqual(len(set_clicks), 10)


if __name__ == "__main__":
    unittest.main()

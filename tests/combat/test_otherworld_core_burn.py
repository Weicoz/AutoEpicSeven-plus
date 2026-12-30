"""Offline unit tests for PR-3: Otherworld Ogre spectral-core burn & Shadow Commission overflow warning."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
import yaml

from module.config.config import AzurLaneConfig
from module.config.config_generated import GeneratedConfig
from module.exception import RequestHumanTakeover
from tasks.base.assets.assets_base_popup import (
    AD_BUFF_X_CLOSE,
    POPUP_CANCEL,
    POPUP_CONFIRM,
    TOUCH_TO_CLOSE,
)
from tasks.base.page import page_combat
from tasks.base.resource_bar import RESOURCE_KIND_INT, ResourceBarSpec, ResourceBarValue
from tasks.base.resource_scheduling import ResourceCoordinator
from tasks.dungeon.assets.assets_dungeon_action import COMBAT_START
from tasks.dungeon.assets.assets_dungeon_popup import LEIF_NOT_SELECTED, LEIF_SELECTED
from tasks.dungeon.assets.assets_dungeon_repeat_common import REPEAT_COMBAT_MENU
from tasks.dungeon.assets.assets_dungeon_state import (
    AUTO_COMBAT_EXIST,
    COMBAT_RESULT_CLEAR,
)
from tasks.dungeon.dungeon import Combat
from tasks.dungeon.otherworld_core import (
    check_shadow_commission_overflow,
    clear_otherworld_core_runtime_caches,
    contains_zero_spend_forbidden_keyword,
    plan_otherworld_core_burn,
    read_observed_spectral_core,
    record_spectral_core_probe,
    resolve_otherworld_core_burn_target_boss,
    should_probe_spectral_core,
    temporary_otherworld_core_burn_config,
)
from tests.support.resources import ResourceConfig

REPO_ROOT = Path(__file__).resolve().parents[2]


class _TrackingConfig:
    """Mimics AzurLaneConfig.__setattr__ persistence trap for bound keys."""

    def __init__(self):
        object.__setattr__(self, "bound", {
            "Combat_Domain": "Combat.Combat.Domain",
            "Combat_HuntBoss": "Combat.Combat.HuntBoss",
            "Combat_HuntGrade": "Combat.Combat.HuntGrade",
            "Combat_RepeatCombatLeifCount": "Combat.Combat.RepeatCombatLeifCount",
            "Combat_RepeatCombatPrioritizeStamina": "Combat.Combat.RepeatCombatPrioritizeStamina",
        })
        object.__setattr__(self, "overridden", {})
        object.__setattr__(self, "modified", {})
        object.__setattr__(self, "save_calls", 0)
        object.__setattr__(self, "Combat_Domain", "Hunt")
        object.__setattr__(self, "Combat_HuntBoss", "Wyvern")
        object.__setattr__(self, "Combat_HuntGrade", "Hell")
        object.__setattr__(self, "Combat_RepeatCombatLeifCount", 5)
        object.__setattr__(self, "Combat_RepeatCombatPrioritizeStamina", True)

    def __setattr__(self, key, value):
        if key in self.bound:
            self.modified[self.bound[key]] = value
            self.save()
        else:
            object.__setattr__(self, key, value)

    def save(self):
        object.__setattr__(self, "save_calls", self.save_calls + 1)


def _make_stub_combat(config=None) -> Combat:
    task = Combat.__new__(Combat)
    if config is None:
        config = ResourceConfig()
        config.task = SimpleNamespace(command="Combat")
        config.overridden = {}
        config.Combat_Domain = "Hunt"
        config.Combat_HuntBoss = "Wyvern"
        config.Combat_RepeatCombatLeifCount = 5
        config.Combat_RepeatCombatPrioritizeStamina = True
        config.Combat_OtherworldCoreBurnEnable = True
        config.Combat_OtherworldCoreBurnThreshold = 20
        config.Combat_OtherworldCoreBurnMaxRuns = 10
        config.Combat_OtherworldCoreBurnMinReserve = 0
    task.config = config
    task.device = SimpleNamespace(
        image=np.zeros((720, 1280, 3), dtype=np.uint8),
        screenshot=MagicMock(return_value=np.zeros((720, 1280, 3), dtype=np.uint8)),
        click=MagicMock(),
        click_record_remove=MagicMock(),
        stuck_record_clear=MagicMock(),
        app_is_running=MagicMock(return_value=True),
    )
    task.interval_timer = {}
    return task


def _observe_spectral_core(config, value: int, *, at: datetime | None = None) -> None:
    spec = ResourceBarSpec(key="spectral_core", kind=RESOURCE_KIND_INT)
    parsed = {"spectral_core": ResourceBarValue(spec=spec, text=str(value), value=value)}
    if at is not None:
        with patch("tasks.base.resource_scheduling.local_now", return_value=at):
            ResourceCoordinator(config).observe(parsed, "server_repeat")
    else:
        ResourceCoordinator(config).observe(parsed, "server_repeat")


class OtherworldCoreBurnTests(unittest.TestCase):
    def setUp(self):
        clear_otherworld_core_runtime_caches()

    def tearDown(self):
        clear_otherworld_core_runtime_caches()

    def test_plan_otherworld_core_burn_fail_closed_boundaries(self):
        # Disabled
        res = plan_otherworld_core_burn(
            enabled=False, spectral_core=50, threshold=20, max_runs=10, min_reserve=0
        )
        self.assertFalse(res["should_burn"])
        self.assertEqual(res["planned_runs"], 0)
        self.assertEqual(res["reason"], "disabled")

        # Non-bool truthy enabled must fail closed
        for bad_enabled in (1, "false", "true", "yes"):
            with self.subTest(enabled=bad_enabled):
                res = plan_otherworld_core_burn(
                    enabled=bad_enabled,
                    spectral_core=50,
                    threshold=20,
                    max_runs=10,
                    min_reserve=0,
                )
                self.assertFalse(res["should_burn"])
                self.assertEqual(res["reason"], "disabled")

        # Invalid spectral_core values: None, bool, negative, float, str
        for bad_core in (None, True, False, -1, -20, 20.5, "25"):
            with self.subTest(spectral_core=bad_core):
                res = plan_otherworld_core_burn(
                    enabled=True,
                    spectral_core=bad_core,
                    threshold=20,
                    max_runs=10,
                    min_reserve=0,
                )
                self.assertFalse(res["should_burn"])
                self.assertEqual(res["planned_runs"], 0)
                self.assertEqual(res["reason"], "invalid_spectral_core")

        # Below threshold
        res = plan_otherworld_core_burn(
            enabled=True, spectral_core=19, threshold=20, max_runs=10, min_reserve=0
        )
        self.assertFalse(res["should_burn"])
        self.assertEqual(res["planned_runs"], 0)
        self.assertEqual(res["reason"], "below_threshold")

        # Exact threshold
        res = plan_otherworld_core_burn(
            enabled=True, spectral_core=20, threshold=20, max_runs=10, min_reserve=0
        )
        self.assertTrue(res["should_burn"])
        self.assertEqual(res["planned_runs"], 10)
        self.assertEqual(res["reason"], "ready")

        # min_reserve protection: 20 - 15 = 5 spendable (< max_runs=10)
        res = plan_otherworld_core_burn(
            enabled=True, spectral_core=20, threshold=20, max_runs=10, min_reserve=15
        )
        self.assertTrue(res["should_burn"])
        self.assertEqual(res["planned_runs"], 5)

        # min_reserve leaves 0 spendable
        res = plan_otherworld_core_burn(
            enabled=True, spectral_core=20, threshold=20, max_runs=10, min_reserve=20
        )
        self.assertFalse(res["should_burn"])
        self.assertEqual(res["planned_runs"], 0)
        self.assertEqual(res["reason"], "reserve_protected")

        # max_runs cap
        res = plan_otherworld_core_burn(
            enabled=True, spectral_core=100, threshold=20, max_runs=7, min_reserve=0
        )
        self.assertTrue(res["should_burn"])
        self.assertEqual(res["planned_runs"], 7)

        # core_cost_per_run > 1 (e.g. 3 cores/run: spendable=14 -> 4 runs)
        res = plan_otherworld_core_burn(
            enabled=True,
            spectral_core=24,
            threshold=20,
            max_runs=10,
            min_reserve=10,
            core_cost_per_run=3,
        )
        self.assertTrue(res["should_burn"])
        self.assertEqual(res["planned_runs"], 4)

        # core_cost_per_run > spendable -> fail closed
        res = plan_otherworld_core_burn(
            enabled=True,
            spectral_core=20,
            threshold=20,
            max_runs=10,
            min_reserve=19,
            core_cost_per_run=2,
        )
        self.assertFalse(res["should_burn"])
        self.assertEqual(res["planned_runs"], 0)
        self.assertEqual(res["reason"], "reserve_protected")

    def test_temporary_config_override_normal_and_exception_restore_without_save(self):
        cfg = _TrackingConfig()
        # Normal exit: when Domain=="Hunt" and HuntBoss=="Wyvern", follow Wyvern + Dimensional
        with temporary_otherworld_core_burn_config(cfg, planned_runs=3) as ctx:
            self.assertEqual(ctx["planned_runs"], 3)
            self.assertEqual(ctx["target_boss"], "Wyvern")
            self.assertEqual(cfg.Combat_Domain, "Hunt")
            self.assertEqual(cfg.Combat_HuntBoss, "Wyvern")
            self.assertEqual(cfg.Combat_HuntGrade, "Dimensional")
            # Hard-locked 0 Leif even though original config was 5
            self.assertEqual(cfg.Combat_RepeatCombatLeifCount, 0)
            self.assertFalse(cfg.Combat_RepeatCombatPrioritizeStamina)
            self.assertEqual(cfg.overridden["Combat_HuntBoss"], "Wyvern")
            self.assertEqual(cfg.overridden["Combat_HuntGrade"], "Dimensional")
            self.assertEqual(cfg.save_calls, 0)
            self.assertEqual(cfg.modified, {})

        self.assertEqual(cfg.Combat_Domain, "Hunt")
        self.assertEqual(cfg.Combat_HuntBoss, "Wyvern")
        self.assertEqual(cfg.Combat_HuntGrade, "Hell")
        self.assertEqual(cfg.Combat_RepeatCombatLeifCount, 5)
        self.assertTrue(cfg.Combat_RepeatCombatPrioritizeStamina)
        self.assertEqual(cfg.overridden, {})
        self.assertEqual(cfg.save_calls, 0)
        self.assertEqual(cfg.modified, {})

        # Exception exit must still 100% restore and never persist
        with (
            self.assertRaises(RuntimeError),
            temporary_otherworld_core_burn_config(cfg, planned_runs=2),
        ):
            self.assertEqual(cfg.Combat_HuntBoss, "Wyvern")
            self.assertEqual(cfg.Combat_HuntGrade, "Dimensional")
            self.assertEqual(cfg.Combat_RepeatCombatLeifCount, 0)
            raise RuntimeError("simulated mid-battle failure")

        self.assertEqual(cfg.Combat_Domain, "Hunt")
        self.assertEqual(cfg.Combat_HuntBoss, "Wyvern")
        self.assertEqual(cfg.Combat_HuntGrade, "Hell")
        self.assertEqual(cfg.Combat_RepeatCombatLeifCount, 5)
        self.assertTrue(cfg.Combat_RepeatCombatPrioritizeStamina)
        self.assertEqual(cfg.overridden, {})
        self.assertEqual(cfg.save_calls, 0)
        self.assertEqual(cfg.modified, {})

    def test_resolve_otherworld_core_burn_target_boss_follows_hunt_boss_or_falls_back_to_ogre(self):
        for boss in ("Wyvern", "Golem", "Banshee", "Azimanak", "Caides", "Ogre"):
            cfg = SimpleNamespace(Combat_Domain="Hunt", Combat_HuntBoss=boss)
            self.assertEqual(resolve_otherworld_core_burn_target_boss(cfg), boss)

        # Non-Hunt domain falls back to Ogre
        self.assertEqual(
            resolve_otherworld_core_burn_target_boss(
                SimpleNamespace(Combat_Domain="SpiritAltar", Combat_HuntBoss="Wyvern")
            ),
            "Ogre",
        )
        # Invalid HuntBoss falls back to Ogre
        self.assertEqual(
            resolve_otherworld_core_burn_target_boss(
                SimpleNamespace(Combat_Domain="Hunt", Combat_HuntBoss="UnknownBoss")
            ),
            "Ogre",
        )
        task = _make_stub_combat()
        task.config.Combat_Domain = "Hunt"
        task.config.Combat_HuntBoss = "Wyvern"
        self.assertEqual(task._otherworld_core_burn_target_boss(), "Wyvern")

    def test_temporary_config_override_survives_real_auto_update_cross_set_and_invalidate(self):
        """P0-1 regression: real AzurLaneConfig(auto_update=True) must preserve all 4 overrides
        across cross_set() + ResourceCoordinator.invalidate(), restore on normal/exception exit,
        and never pollute the disk JSON with Ogre.
        """
        template_data = json.loads(
            (REPO_ROOT / "config/template.json").read_text(encoding="utf-8")
        )
        template_data["Combat"]["Combat"]["Domain"] = "SpiritAltar"
        template_data["Combat"]["Combat"]["HuntBoss"] = "Wyvern"
        template_data["Combat"]["Combat"]["RepeatCombatLeifCount"] = 5
        template_data["Combat"]["Combat"]["RepeatCombatPrioritizeStamina"] = True

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "e7_test_auto_update.json"
            cfg_path.write_text(
                json.dumps(template_data, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

            def _fake_filepath(filename, mod_name="alas"):
                if filename == "e7_test_auto_update":
                    return str(cfg_path)
                return str(REPO_ROOT / "config" / f"{filename}.json")

            with (
                patch("module.config.config.filepath_config", side_effect=_fake_filepath),
                patch("module.config.config_updater.filepath_config", side_effect=_fake_filepath),
                patch("module.config.utils.filepath_config", side_effect=_fake_filepath),
            ):
                cfg = AzurLaneConfig("e7_test_auto_update", task="Combat")
                self.assertTrue(cfg.auto_update)
                self.assertEqual(cfg.Combat_Domain, "SpiritAltar")
                self.assertEqual(cfg.Combat_HuntBoss, "Wyvern")
                self.assertEqual(cfg.Combat_RepeatCombatLeifCount, 5)
                self.assertTrue(cfg.Combat_RepeatCombatPrioritizeStamina)

                # Seed a valid spectral_core observation so invalidate() writes to disk via cross_set().
                _observe_spectral_core(cfg, 25)

                # Normal exit: cross_set + invalidate inside with-block must NOT wipe overrides.
                with temporary_otherworld_core_burn_config(cfg, planned_runs=3):
                    self.assertEqual(cfg.Combat_Domain, "Hunt")
                    self.assertEqual(cfg.Combat_HuntBoss, "Ogre")
                    self.assertEqual(cfg.Combat_RepeatCombatLeifCount, 0)
                    self.assertFalse(cfg.Combat_RepeatCombatPrioritizeStamina)

                    cfg.cross_set("DataUpdate.Scheduler.Enable", True)
                    ResourceCoordinator(cfg).invalidate("spectral_core")

                    # Overrides MUST survive config.update() -> load() -> bind().
                    self.assertEqual(cfg.Combat_Domain, "Hunt")
                    self.assertEqual(cfg.Combat_HuntBoss, "Ogre")
                    self.assertEqual(cfg.Combat_RepeatCombatLeifCount, 0)
                    self.assertFalse(cfg.Combat_RepeatCombatPrioritizeStamina)

                # Restored after normal exit and still restored after another update().
                self.assertEqual(cfg.Combat_Domain, "SpiritAltar")
                self.assertEqual(cfg.Combat_HuntBoss, "Wyvern")
                self.assertEqual(cfg.Combat_RepeatCombatLeifCount, 5)
                self.assertTrue(cfg.Combat_RepeatCombatPrioritizeStamina)
                self.assertNotIn("Combat_HuntBoss", cfg.overridden)
                cfg.update()
                self.assertEqual(cfg.Combat_Domain, "SpiritAltar")
                self.assertEqual(cfg.Combat_HuntBoss, "Wyvern")

                # Exception exit: also survives invalidate inside and restores cleanly.
                _observe_spectral_core(cfg, 24)
                with (
                    self.assertRaises(RuntimeError),
                    temporary_otherworld_core_burn_config(cfg, planned_runs=2),
                ):
                    ResourceCoordinator(cfg).invalidate("spectral_core")
                    self.assertEqual(cfg.Combat_HuntBoss, "Ogre")
                    raise RuntimeError("boom during battle")

                self.assertEqual(cfg.Combat_Domain, "SpiritAltar")
                self.assertEqual(cfg.Combat_HuntBoss, "Wyvern")
                self.assertEqual(cfg.Combat_RepeatCombatLeifCount, 5)
                self.assertTrue(cfg.Combat_RepeatCombatPrioritizeStamina)
                self.assertNotIn("Combat_HuntBoss", cfg.overridden)

                # Disk JSON MUST have zero Ogre pollution.
                disk_data = json.loads(cfg_path.read_text(encoding="utf-8"))
                self.assertEqual(disk_data["Combat"]["Combat"]["Domain"], "SpiritAltar")
                self.assertEqual(disk_data["Combat"]["Combat"]["HuntBoss"], "Wyvern")
                self.assertEqual(disk_data["Combat"]["Combat"]["RepeatCombatLeifCount"], 5)
                self.assertTrue(disk_data["Combat"]["Combat"]["RepeatCombatPrioritizeStamina"])
                self.assertNotIn("Ogre", json.dumps(disk_data["Combat"]["Combat"]))

    def test_run_normal_combat_strict_zero_spend_blocks_refill_popup_never_confirms(self):
        """P0-2 regression: strict_zero_spend=True must NEVER call handle_popup_confirm,
        only click POPUP_CANCEL until closed, and immediately abort fail-closed.
        """
        for trigger_button in (LEIF_SELECTED, LEIF_NOT_SELECTED, POPUP_CANCEL):
            with self.subTest(trigger=trigger_button.name):
                task = _make_stub_combat()
                popup_visible = {"open": True}
                clicked = []

                def _fake_appear(
                    btn,
                    interval=0,
                    _trigger=trigger_button,
                    _state=popup_visible,
                ):
                    if btn in (_trigger, POPUP_CANCEL):
                        return _state["open"]
                    if btn is POPUP_CONFIRM:
                        return _state["open"]
                    return False

                def _fake_click(btn, _clicked=clicked, _state=popup_visible):
                    _clicked.append(btn)
                    if btn is POPUP_CANCEL:
                        _state["open"] = False

                task.device.click = MagicMock(side_effect=_fake_click)
                task.appear = MagicMock(side_effect=_fake_appear)
                task.appear_then_click = MagicMock(return_value=False)
                task._raise_if_package_full = MagicMock()
                task._is_prepare_page = MagicMock(return_value=False)
                task._handle_dungeon_additional = MagicMock(
                    side_effect=AssertionError("_handle_dungeon_additional must not be called")
                )
                task.handle_popup_confirm = MagicMock(
                    side_effect=AssertionError("handle_popup_confirm must not be called")
                )

                result = task._run_normal_combat(
                    completion_check=lambda: False,
                    skip_first_screenshot=True,
                    strict_zero_spend=True,
                )
                self.assertFalse(result)
                self.assertEqual(clicked, [POPUP_CANCEL])
                task.handle_popup_confirm.assert_not_called()
                task._handle_dungeon_additional.assert_not_called()

    def test_run_normal_combat_strict_zero_spend_blocks_spend_keyword_popup(self):
        """P0-2 regression: OCR spend/refill keyword dialog aborts fail-closed without POPUP_CONFIRM."""
        self.assertTrue(contains_zero_spend_forbidden_keyword("行动力不足，是否使用天空石补充？"))
        self.assertTrue(contains_zero_spend_forbidden_keyword("Use Leif to refill?"))
        self.assertFalse(contains_zero_spend_forbidden_keyword("战斗胜利"))

        task = _make_stub_combat()
        task.appear = MagicMock(side_effect=lambda btn, interval=0: btn is TOUCH_TO_CLOSE)
        task.appear_then_click = MagicMock(return_value=False)
        task._raise_if_package_full = MagicMock()
        task._is_prepare_page = MagicMock(return_value=False)
        task._handle_dungeon_network_error = MagicMock(return_value=False)
        task._ocr_zero_spend_popup_text = MagicMock(return_value="光谱核心不足，是否消耗天空石购买")
        task.handle_popup_confirm = MagicMock(
            side_effect=AssertionError("handle_popup_confirm must not be called")
        )
        task._handle_dungeon_additional = MagicMock(
            side_effect=AssertionError("_handle_dungeon_additional must not be called")
        )

        result = task._run_normal_combat(
            completion_check=lambda: False,
            skip_first_screenshot=True,
            strict_zero_spend=True,
        )
        self.assertFalse(result)
        task.device.click.assert_not_called()
        task.handle_popup_confirm.assert_not_called()

    def test_read_live_otherworld_spectral_core_opens_reads_writes_and_closes_without_confirm(self):
        """P0-2/P1-3 helper: opens repeat menu, reads spectral_core, updates ResourceCoordinator,
        closes via AD_BUFF_X_CLOSE back to prepare page, never calls handle_popup_confirm.
        """
        task = _make_stub_combat()
        state = {"menu_open": False}
        clicked = []

        def _fake_appear_then_click(btn, interval=0):
            if btn is REPEAT_COMBAT_MENU and not state["menu_open"]:
                clicked.append("REPEAT_COMBAT_MENU")
                state["menu_open"] = True
                return True
            if btn is AD_BUFF_X_CLOSE and state["menu_open"]:
                clicked.append("AD_BUFF_X_CLOSE")
                state["menu_open"] = False
                return True
            return False

        spec = ResourceBarSpec(key="spectral_core", kind=RESOURCE_KIND_INT)
        parsed = {"spectral_core": ResourceBarValue(spec=spec, text="23", value=23)}

        task._handle_dungeon_network_error = MagicMock(return_value=False)
        task._detect_zero_spend_popup = MagicMock(return_value=None)
        task._is_prepare_page = MagicMock(side_effect=lambda: not state["menu_open"])
        task._is_repeat_menu_open = MagicMock(side_effect=lambda: state["menu_open"])
        task._is_repeat_combat_unavailable = MagicMock(return_value=False)
        task._ocr_server_repeat_resources = MagicMock(return_value=parsed)
        task.appear_then_click = MagicMock(side_effect=_fake_appear_then_click)
        task.handle_popup_confirm = MagicMock(
            side_effect=AssertionError("handle_popup_confirm must not be called")
        )

        live_val = task._read_live_otherworld_spectral_core(skip_first_screenshot=True)
        self.assertEqual(live_val, 23)
        self.assertEqual(clicked, ["REPEAT_COMBAT_MENU", "AD_BUFF_X_CLOSE"])
        self.assertEqual(read_observed_spectral_core(task.config), 23)

    def test_live_prepare_balance_trims_and_aborts_fail_closed(self):
        """P0-2 regression: live balance lower than cache trims runs; unreadable or <= reserve stops."""
        # Case A: cache says 30 (would plan 10), min_reserve=18, live before run 1 is 20 -> trims to 2 runs,
        # and before run 2 live reads 18 (== min_reserve) -> stops after 1 run!
        task = _make_stub_combat()
        task.config.Combat_OtherworldCoreBurnThreshold = 20
        task.config.Combat_OtherworldCoreBurnMaxRuns = 10
        task.config.Combat_OtherworldCoreBurnMinReserve = 18
        _observe_spectral_core(task.config, 30)

        task._is_in_dungeon_context = MagicMock(return_value=True)
        task.is_in_main = MagicMock(return_value=False)
        task._dungeon_navigate = MagicMock(return_value=True)
        task._leave_to_main = MagicMock(return_value=True)
        task._read_live_otherworld_spectral_core = MagicMock(side_effect=[20, 18])
        task._run_normal_combat = MagicMock(return_value=True)

        completed = task._run_otherworld_core_burn_if_ready()
        self.assertEqual(completed, 1)
        self.assertEqual(task._run_normal_combat.call_count, 1)
        _, kwargs = task._run_normal_combat.call_args
        self.assertTrue(kwargs.get("strict_zero_spend"))

        # Case B: live balance unreadable (None) before run 1 -> 0 runs, never enters _run_normal_combat.
        task2 = _make_stub_combat()
        _observe_spectral_core(task2.config, 30)
        task2._is_in_dungeon_context = MagicMock(return_value=True)
        task2.is_in_main = MagicMock(return_value=False)
        task2._dungeon_navigate = MagicMock(return_value=True)
        task2._leave_to_main = MagicMock(return_value=True)
        task2._read_live_otherworld_spectral_core = MagicMock(return_value=None)
        task2._run_normal_combat = MagicMock(return_value=True)

        self.assertEqual(task2._run_otherworld_core_burn_if_ready(), 0)
        task2._run_normal_combat.assert_not_called()

        # Case C: cache says 25, live says 19 (< threshold 20) -> 0 runs.
        task3 = _make_stub_combat()
        _observe_spectral_core(task3.config, 25)
        task3._is_in_dungeon_context = MagicMock(return_value=True)
        task3.is_in_main = MagicMock(return_value=False)
        task3._dungeon_navigate = MagicMock(return_value=True)
        task3._leave_to_main = MagicMock(return_value=True)
        task3._read_live_otherworld_spectral_core = MagicMock(return_value=19)
        task3._run_normal_combat = MagicMock(return_value=True)

        self.assertEqual(task3._run_otherworld_core_burn_if_ready(), 0)
        task3._run_normal_combat.assert_not_called()

    def test_enabled_non_bool_rejected_in_combat_runner(self):
        """P1-1 regression: enabled='false' or 1 must be rejected without navigating."""
        for raw_enabled in ("false", "true", 1, None, False):
            with self.subTest(enabled=raw_enabled):
                task = _make_stub_combat()
                task.config.Combat_OtherworldCoreBurnEnable = raw_enabled
                _observe_spectral_core(task.config, 30)
                task._dungeon_navigate = MagicMock(return_value=True)
                self.assertEqual(task._run_otherworld_core_burn_if_ready(), 0)
                task._dungeon_navigate.assert_not_called()

    def test_routes_to_page_combat_when_starting_from_page_store(self):
        """P1-2 regression: starting on page_store (not in dungeon context and not in main)
        must call ui_goto(page_combat) before _dungeon_navigate().
        """
        task = _make_stub_combat()
        _observe_spectral_core(task.config, 25)
        call_order = []
        task._is_in_dungeon_context = MagicMock(return_value=False)
        task.is_in_main = MagicMock(return_value=False)
        task.ui_goto = MagicMock(side_effect=lambda page, **kw: call_order.append(("ui_goto", page)))
        task._dungeon_navigate = MagicMock(
            side_effect=lambda **kw: (call_order.append(("navigate", None)), True)[1]
        )
        task._read_live_otherworld_spectral_core = MagicMock(return_value=10)
        task._leave_to_main = MagicMock(return_value=True)

        completed = task._run_otherworld_core_burn_if_ready()
        self.assertEqual(completed, 0)
        self.assertEqual(call_order[0], ("ui_goto", page_combat))
        self.assertEqual(call_order[1], ("navigate", None))

    def test_no_fresh_observation_triggers_readonly_probe_with_cooldown(self):
        """P1-3 regression: without fresh spectral_core observation, probes Ogre prepare page once,
        respects 6h cooldown, burns immediately if above threshold, and exits cleanly if below.
        """
        base_time = datetime(2026, 12, 29, 10, 0, 0)

        # Subcase 1: probe reads 12 (< threshold 20) -> 0 runs, 2nd call inside cooldown skips navigation.
        task = _make_stub_combat()
        task._is_in_dungeon_context = MagicMock(return_value=True)
        task.is_in_main = MagicMock(return_value=False)
        task._dungeon_navigate = MagicMock(return_value=True)
        task._read_live_otherworld_spectral_core = MagicMock(return_value=12)
        task._run_normal_combat = MagicMock(return_value=True)
        task._leave_to_main = MagicMock(return_value=True)

        with patch("tasks.dungeon.otherworld_core.local_now", return_value=base_time):
            self.assertEqual(task._run_otherworld_core_burn_if_ready(), 0)
        self.assertEqual(task._dungeon_navigate.call_count, 1)
        task._run_normal_combat.assert_not_called()

        # 2 hours later (inside 6h cooldown), still no fresh observation -> skipped without navigation.
        with patch(
            "tasks.dungeon.otherworld_core.local_now",
            return_value=base_time + timedelta(hours=2),
        ):
            self.assertFalse(should_probe_spectral_core(task.config))
            self.assertEqual(task._run_otherworld_core_burn_if_ready(), 0)
        self.assertEqual(task._dungeon_navigate.call_count, 1)

        # 6 hours later (cooldown elapsed) -> probes again; reads 21 (max_runs=1) -> burns 1 run on the spot!
        task.config.Combat_OtherworldCoreBurnMaxRuns = 1
        task._read_live_otherworld_spectral_core = MagicMock(return_value=21)
        with patch(
            "tasks.dungeon.otherworld_core.local_now",
            return_value=base_time + timedelta(hours=6),
        ):
            self.assertTrue(should_probe_spectral_core(task.config))
            self.assertEqual(task._run_otherworld_core_burn_if_ready(), 1)
        self.assertEqual(task._dungeon_navigate.call_count, 2)
        self.assertEqual(task._run_normal_combat.call_count, 1)

        # Named config cooldown check across instances
        named_cfg = SimpleNamespace(config_name="e7_global", Emulator_PackageName="com.stove.epic7.google")
        self.assertTrue(should_probe_spectral_core(named_cfg, now=base_time))
        record_spectral_core_probe(named_cfg, now=base_time)
        self.assertFalse(should_probe_spectral_core(named_cfg, now=base_time + timedelta(hours=5)))
        self.assertTrue(should_probe_spectral_core(named_cfg, now=base_time + timedelta(hours=6)))

    def test_read_observed_spectral_core_missing_stale_and_invalid(self):
        cfg = ResourceConfig()
        base_time = datetime(2026, 12, 29, 12, 0, 0)
        # Missing
        self.assertIsNone(read_observed_spectral_core(cfg, now=base_time))
        # Fresh
        _observe_spectral_core(cfg, 22, at=base_time)
        self.assertEqual(
            read_observed_spectral_core(cfg, now=base_time + timedelta(seconds=100)),
            22,
        )
        # Stale (>300s)
        self.assertIsNone(
            read_observed_spectral_core(cfg, now=base_time + timedelta(seconds=301))
        )
        # Invalid stored value (bool / negative / string)
        for bad_val in (True, -1, "22", None):
            with patch.object(
                ResourceCoordinator,
                "observation",
                return_value={"value": bad_val, "valid": True},
            ):
                self.assertIsNone(read_observed_spectral_core(cfg, now=base_time))

    def test_shadow_commission_warn_wording_edges_and_same_day_same_value_dedup(self):
        """P2-1 & P2-3 regression: season-level wording, missing/invalid/max/prioritized branches,
        and same-day same-value deduplication.
        """
        day1 = datetime(2026, 12, 29, 9, 0, 0)
        day2 = datetime(2026, 12, 30, 9, 0, 0)

        def _make_cfg(value=25, total=30, threshold=25, *, missing_shadow=False):
            stored = SimpleNamespace() if missing_shadow else SimpleNamespace(
                ShadowCommission=SimpleNamespace(value=value, total=total)
            )
            return SimpleNamespace(
                UrgentTasks_ShadowCommissionWarnThreshold=threshold,
                stored=stored,
            )

        # Missing / invalid values -> unavailable, no crash, no warning
        for cfg in (
            _make_cfg(missing_shadow=True),
            _make_cfg(value=None),
            _make_cfg(value=True),
            _make_cfg(value=-1),
            _make_cfg(value="25"),
        ):
            with patch("tasks.dungeon.otherworld_core.logger.warning") as warn_mock:
                res = check_shadow_commission_overflow(
                    cfg,
                    urgent_tasks_enabled=True,
                    urgent_tasks_checked=False,
                    now=day1,
                )
                self.assertFalse(res["warned"])
                self.assertEqual(res["status"], "unavailable")
                warn_mock.assert_not_called()

        # 24 -> ok, no warning
        with patch("tasks.dungeon.otherworld_core.logger.warning") as warn_mock:
            res = check_shadow_commission_overflow(
                _make_cfg(24),
                urgent_tasks_enabled=True,
                urgent_tasks_checked=False,
                now=day1,
            )
            self.assertFalse(res["warned"])
            self.assertEqual(res["status"], "ok")
            warn_mock.assert_not_called()

        # 25 with urgent_tasks_disabled -> warns with season-level wording, deduplicated on repeat same day/value
        cfg25 = _make_cfg(25)
        with patch("tasks.dungeon.otherworld_core.logger.warning") as warn_mock:
            res1 = check_shadow_commission_overflow(
                cfg25,
                urgent_tasks_enabled=False,
                urgent_tasks_checked=False,
                now=day1,
            )
            self.assertTrue(res1["warned"])
            self.assertFalse(res1["deduplicated"])
            self.assertEqual(res1["status"], "urgent_tasks_disabled")
            warn_mock.assert_called_once()
            msg = warn_mock.call_args[0][0]
            self.assertIn("暗影情报委托赛季等级（25/30）接近或达到上限（阈值 25", msg)

            # Same day, same value -> deduplicated!
            res2 = check_shadow_commission_overflow(
                cfg25,
                urgent_tasks_enabled=False,
                urgent_tasks_checked=False,
                now=day1 + timedelta(hours=3),
            )
            self.assertFalse(res2["warned"])
            self.assertTrue(res2["deduplicated"])
            warn_mock.assert_called_once()

            # Same day, level rises to 30 -> warns again!
            cfg25.stored.ShadowCommission.value = 30
            res3 = check_shadow_commission_overflow(
                cfg25,
                urgent_tasks_enabled=True,
                urgent_tasks_checked=False,
                now=day1 + timedelta(hours=4),
            )
            self.assertTrue(res3["warned"])
            self.assertEqual(res3["status"], "urgent_tasks_prioritized")
            self.assertEqual(warn_mock.call_count, 2)

            # Next day, same value 30 -> warns again!
            res4 = check_shadow_commission_overflow(
                cfg25,
                urgent_tasks_enabled=True,
                urgent_tasks_checked=True,
                now=day2,
            )
            self.assertTrue(res4["warned"])
            self.assertEqual(res4["status"], "urgent_tasks_checked_today")
            self.assertEqual(warn_mock.call_count, 3)

        # Illegal threshold falls back to default 25
        with patch("tasks.dungeon.otherworld_core.logger.warning") as warn_mock:
            res = check_shadow_commission_overflow(
                _make_cfg(value=25, threshold="bad"),
                urgent_tasks_enabled=True,
                urgent_tasks_checked=False,
                now=day1,
            )
            self.assertTrue(res["warned"])
            self.assertEqual(res["threshold"], 25)
            warn_mock.assert_called_once()

    def test_otherworld_burn_completed_still_schedules_rewards_when_regular_combat_stamina_deferred(self):
        """P2-2 regression: when Otherworld burn completes >=1 run and subsequent regular combat
        triggers stamina_deferred, MissionReward and schedule_activity_after_battle must still run.
        """
        task = _make_stub_combat()
        task.config.task_call = MagicMock()
        task.config.task_delay = MagicMock()

        task._rune_balance_enabled = MagicMock(return_value=False)
        task._new_daily_combat_budget = MagicMock(return_value=SimpleNamespace(active=False))
        task._prepare_background_repeat_check_context = MagicMock()
        task._adopt_existing_background_repeat_combat = MagicMock()
        task._combat_runtime_active = MagicMock(return_value=False)
        task._urgent_tasks_enabled = MagicMock(return_value=False)
        task._run_otherworld_core_burn_if_ready = MagicMock(return_value=2)
        task._prepare_rune_balance_target = MagicMock()
        task._is_in_dungeon_context = MagicMock(return_value=True)
        task._combat_fast_enabled = MagicMock(return_value=False)
        task._combat_should_use_fast = MagicMock(return_value=False)
        task._combat_fast_count = MagicMock(return_value=0)
        task._uses_server_repeat_combat = MagicMock(return_value=True)
        task._combat_burnout_enabled = MagicMock(return_value=False)
        task._repeat_leif_step = MagicMock(return_value=1)
        task._repeat_combat_leif_count = MagicMock(return_value=1)
        task._repeat_prioritize_stamina = MagicMock(return_value=True)
        task._repeat_gear_mode = MagicMock(return_value="Extract")
        task._combat_supports_fast_combat = MagicMock(return_value=True)
        task._dungeon_navigate = MagicMock(return_value=True)
        task._update_prepare_resource_snapshot = MagicMock(
            return_value={"stamina": SimpleNamespace(value=40)}
        )
        task._combat_available_stamina = MagicMock(return_value=0)
        task._server_repeat_target_leif_count = MagicMock(return_value=1)

        def _defer_repeat(**kwargs):
            task._combat_stamina_deferred = True
            return False

        task._prepare_repeat_combat = MagicMock(side_effect=_defer_repeat)
        task._combat_runtime_clear = MagicMock()
        task._leave_to_main = MagicMock(return_value=True)
        task._combat_burnout_schedule = MagicMock(return_value=False)
        task._combat_delay_for_stamina_reserve = MagicMock(return_value=True)

        with (
            patch("tasks.dungeon.dungeon.server.is_oversea_server", return_value=False),
            patch("tasks.dungeon.dungeon.should_schedule_mission_reward", return_value=True),
            patch("tasks.dungeon.dungeon.schedule_activity_after_battle") as sched_act_mock,
        ):
            ok = task.run()

        self.assertTrue(ok)
        task.config.task_call.assert_called_once_with("MissionReward", force_call=False)
        sched_act_mock.assert_called_once_with(task.config)

    def test_r2_p0_1_confirm_only_spend_popup_e2e_raises_takeover_zero_confirm_clicks(self):
        """R2-P0-1 E2E regression: confirm_only_spend_popup through _run_otherworld_core_burn_if_ready()
        must NEVER click POPUP_CONFIRM (even via _leave_to_main/_handle_dungeon_additional) and
        must raise RequestHumanTakeover while restoring user config.
        """
        task = _make_stub_combat()
        _observe_spectral_core(task.config, 25)
        clicked = []

        def _fake_appear(btn, interval=0):
            return btn is POPUP_CONFIRM

        def _fake_click(btn):
            clicked.append(btn)

        task.device.click = MagicMock(side_effect=_fake_click)
        task.appear = MagicMock(side_effect=_fake_appear)
        task.appear_then_click = MagicMock(return_value=False)
        task._is_in_dungeon_context = MagicMock(return_value=True)
        task.is_in_main = MagicMock(return_value=False)
        task._dungeon_navigate = MagicMock(return_value=True)
        task._read_live_otherworld_spectral_core = MagicMock(return_value=25)
        task._raise_if_package_full = MagicMock()
        task._is_prepare_page = MagicMock(return_value=False)
        task._handle_dungeon_network_error = MagicMock(return_value=False)
        task._ocr_zero_spend_popup_text = MagicMock(
            return_value="光谱核心不足，是否消耗天空石购买"
        )
        task.ui_additional = MagicMock(return_value=False)
        task.handle_popup_confirm = MagicMock(
            side_effect=lambda interval=1: (clicked.append(POPUP_CONFIRM), True)[1]
        )

        with self.assertRaises(RequestHumanTakeover):
            task._run_otherworld_core_burn_if_ready()

        self.assertEqual(clicked.count(POPUP_CONFIRM), 0)
        self.assertEqual(clicked, [])
        task.handle_popup_confirm.assert_not_called()
        self.assertEqual(task.config.Combat_Domain, "Hunt")
        self.assertEqual(task.config.Combat_HuntBoss, "Wyvern")

    def test_r2_p0_1_cancel_retry_exhausted_popup_e2e_raises_takeover_zero_confirm_clicks(self):
        """R2-P0-1 E2E regression: LEIF_SELECTED + POPUP_CANCEL + POPUP_CONFIRM persisting after 3
        POPUP_CANCEL retries through _run_otherworld_core_burn_if_ready() must raise
        RequestHumanTakeover and record strictly 0 POPUP_CONFIRM clicks.
        """
        task = _make_stub_combat()
        _observe_spectral_core(task.config, 25)
        clicked = []

        def _fake_appear(btn, interval=0):
            return btn in (LEIF_SELECTED, POPUP_CANCEL, POPUP_CONFIRM)

        def _fake_click(btn):
            clicked.append(btn)

        task.device.click = MagicMock(side_effect=_fake_click)
        task.appear = MagicMock(side_effect=_fake_appear)
        task.appear_then_click = MagicMock(return_value=False)
        task._is_in_dungeon_context = MagicMock(return_value=True)
        task.is_in_main = MagicMock(return_value=False)
        task._dungeon_navigate = MagicMock(return_value=True)
        task._read_live_otherworld_spectral_core = MagicMock(return_value=25)
        task._raise_if_package_full = MagicMock()
        task._is_prepare_page = MagicMock(return_value=False)
        task._handle_dungeon_network_error = MagicMock(return_value=False)
        task.ui_additional = MagicMock(return_value=False)
        task.handle_popup_confirm = MagicMock(
            side_effect=lambda interval=1: (clicked.append(POPUP_CONFIRM), True)[1]
        )

        with self.assertRaises(RequestHumanTakeover):
            task._run_otherworld_core_burn_if_ready()

        self.assertEqual(clicked, [POPUP_CANCEL, POPUP_CANCEL, POPUP_CANCEL])
        self.assertEqual(clicked.count(POPUP_CONFIRM), 0)
        task.handle_popup_confirm.assert_not_called()
        self.assertEqual(task.config.Combat_Domain, "Hunt")
        self.assertEqual(task.config.Combat_HuntBoss, "Wyvern")

    def test_r2_p0_1_leave_to_main_strict_zero_spend_blocks_confirm_and_raises_on_stuck_popup(self):
        """R2-P0-1 regression: _leave_to_main(strict_zero_spend=True) disables _handle_dungeon_additional,
        dismisses cancelable popups with POPUP_CANCEL only, and raises RequestHumanTakeover if stuck.
        """
        # Subcase A: cancelable popup dismissed then reaches main
        task = _make_stub_combat()
        state = {"popup": True, "main": False}
        clicked = []

        def _fake_appear(btn, interval=0):
            return state["popup"] and btn in (POPUP_CANCEL, POPUP_CONFIRM)

        def _fake_click(btn):
            clicked.append(btn)
            if btn is POPUP_CANCEL:
                state["popup"] = False
                state["main"] = True

        task.device.click = MagicMock(side_effect=_fake_click)
        task.appear = MagicMock(side_effect=_fake_appear)
        task.is_in_main = MagicMock(side_effect=lambda interval=0: state["main"])
        task.sync_pending_resources = MagicMock()
        task._handle_dungeon_network_error = MagicMock(return_value=False)
        task._handle_dungeon_additional = MagicMock(
            side_effect=AssertionError("_handle_dungeon_additional must not be called")
        )
        task.handle_popup_confirm = MagicMock(
            side_effect=AssertionError("handle_popup_confirm must not be called")
        )

        self.assertTrue(task._leave_to_main(skip_first_screenshot=True, strict_zero_spend=True))
        self.assertEqual(clicked, [POPUP_CANCEL])
        task._handle_dungeon_additional.assert_not_called()
        task.handle_popup_confirm.assert_not_called()

        # Subcase B: confirm-only popup on _leave_to_main(strict_zero_spend=True) raises RequestHumanTakeover
        task2 = _make_stub_combat()
        task2.appear = MagicMock(side_effect=lambda btn, interval=0: btn is POPUP_CONFIRM)
        task2.is_in_main = MagicMock(return_value=False)
        task2._handle_dungeon_network_error = MagicMock(return_value=False)
        task2._ocr_zero_spend_popup_text = MagicMock(return_value="消耗天空石购买")
        task2._handle_dungeon_additional = MagicMock(
            side_effect=AssertionError("_handle_dungeon_additional must not be called")
        )
        task2.handle_popup_confirm = MagicMock(
            side_effect=AssertionError("handle_popup_confirm must not be called")
        )

        with self.assertRaises(RequestHumanTakeover):
            task2._leave_to_main(skip_first_screenshot=True, strict_zero_spend=True)
        task2.device.click.assert_not_called()

    def test_r2_p2_1_daily_budget_active_still_schedules_rewards_after_otherworld_burn(self):
        """R2-P2-1 regression: when DailyBudget.active is True and Otherworld burn already completed
        runs, entering _run_daily_combat_batch (even if deferred) must still schedule rewards.
        """
        task = _make_stub_combat()
        task.config.task_call = MagicMock()
        task.config.task_delay = MagicMock()

        budget = SimpleNamespace(active=True)
        task._rune_balance_enabled = MagicMock(return_value=False)
        task._new_daily_combat_budget = MagicMock(return_value=budget)
        task._prepare_background_repeat_check_context = MagicMock()
        task._adopt_existing_background_repeat_combat = MagicMock()
        task._combat_runtime_active = MagicMock(return_value=False)
        task._urgent_tasks_enabled = MagicMock(return_value=False)
        task._run_otherworld_core_burn_if_ready = MagicMock(return_value=2)
        task._prepare_rune_balance_target = MagicMock()
        task._is_in_dungeon_context = MagicMock(return_value=True)
        task._combat_fast_enabled = MagicMock(return_value=False)
        task._combat_should_use_fast = MagicMock(return_value=False)
        task._combat_fast_count = MagicMock(return_value=0)
        task._uses_server_repeat_combat = MagicMock(return_value=True)
        task._combat_burnout_enabled = MagicMock(return_value=False)
        task._repeat_leif_step = MagicMock(return_value=1)
        task._repeat_combat_leif_count = MagicMock(return_value=1)
        task._repeat_prioritize_stamina = MagicMock(return_value=True)
        task._repeat_gear_mode = MagicMock(return_value="Extract")
        task._combat_supports_fast_combat = MagicMock(return_value=True)
        task._dungeon_navigate = MagicMock(return_value=True)
        task._update_prepare_resource_snapshot = MagicMock(
            return_value={
                "stamina": SimpleNamespace(value=10),
                "leif": SimpleNamespace(value=0),
            }
        )
        task._combat_available_stamina = MagicMock(return_value=10)
        task._run_daily_combat_batch = MagicMock(return_value=True)

        with (
            patch("tasks.dungeon.dungeon.server.is_oversea_server", return_value=False),
            patch("tasks.dungeon.dungeon.should_schedule_mission_reward", return_value=True),
            patch("tasks.dungeon.dungeon.schedule_activity_after_battle") as sched_act_mock,
        ):
            ok = task.run()

        self.assertTrue(ok)
        task._run_daily_combat_batch.assert_called_once()
        task.config.task_call.assert_called_once_with("MissionReward", force_call=False)
        sched_act_mock.assert_called_once_with(task.config)

    def test_r2_p2_2_brief_no_hud_ultimate_animation_does_not_trigger_wide_ocr_false_abort(self):
        """R2-P2-2 regression: after HUD is seen in battle, brief no-HUD frames (ultimate cut-in
        or settlement transition) must NOT run wide OCR and falsely abort on incidental keywords.
        """
        task = _make_stub_combat()
        # Frame sequence:
        # 0: prepare page + COMBAT_START -> clicks start, enters battle
        # 1: battle HUD visible (AUTO_COMBAT_EXIST) -> clears start_pending & no_hud timer
        # 2: ultimate cut-in (no HUD at all) -> MUST NOT call _ocr_zero_spend_popup_text
        # 3: COMBAT_RESULT_CLEAR -> marks battle_result_seen
        # 4: completion_check() -> returns True
        frame = {"idx": 0}

        def _fake_screenshot():
            frame["idx"] += 1
            return task.device.image

        def _fake_is_prepare():
            return frame["idx"] in (0, 4)

        def _fake_appear(btn, interval=0):
            idx = frame["idx"]
            if idx == 0 and btn is COMBAT_START:
                return True
            if idx == 1 and btn is AUTO_COMBAT_EXIST:
                return True
            return bool(idx == 3 and btn is COMBAT_RESULT_CLEAR)

        task.device.screenshot = MagicMock(side_effect=_fake_screenshot)
        task.appear = MagicMock(side_effect=_fake_appear)
        task.appear_then_click = MagicMock(return_value=False)
        task._raise_if_package_full = MagicMock()
        task._is_prepare_page = MagicMock(side_effect=_fake_is_prepare)
        task._ensure_fast_combat_state = MagicMock(return_value=True)
        task._combat_stamina_cost_status = MagicMock(return_value=(0, "non_stamina"))
        task._combat_stamina_click_allowed = MagicMock(return_value=True)
        task._record_combat_stamina_spend = MagicMock()
        task._detect_auto_combat_state = MagicMock(return_value=None)
        task._handle_dungeon_network_error = MagicMock(return_value=False)
        task._ocr_zero_spend_popup_text = MagicMock(return_value="技能消耗灵魂")

        ok = task._run_normal_combat(
            completion_check=lambda: frame["idx"] >= 4,
            skip_first_screenshot=True,
            strict_zero_spend=True,
        )
        self.assertTrue(ok)
        task._ocr_zero_spend_popup_text.assert_not_called()

    def test_schema_defaults_and_i18n_consistency(self):
        # GeneratedConfig defaults
        self.assertIs(GeneratedConfig.Combat_OtherworldCoreBurnEnable, False)
        self.assertEqual(GeneratedConfig.Combat_OtherworldCoreBurnThreshold, 20)
        self.assertEqual(GeneratedConfig.Combat_OtherworldCoreBurnMaxRuns, 10)
        self.assertEqual(GeneratedConfig.Combat_OtherworldCoreBurnMinReserve, 0)
        self.assertEqual(GeneratedConfig.UrgentTasks_ShadowCommissionWarnThreshold, 25)

        # argument.yaml
        argument_yaml = yaml.safe_load(
            (REPO_ROOT / "module/config/argument/argument.yaml").read_text(encoding="utf-8")
        )
        self.assertIs(argument_yaml["Combat"]["OtherworldCoreBurnEnable"], False)
        self.assertEqual(argument_yaml["Combat"]["OtherworldCoreBurnThreshold"], 20)
        self.assertEqual(argument_yaml["Combat"]["OtherworldCoreBurnMaxRuns"], 10)
        self.assertEqual(argument_yaml["Combat"]["OtherworldCoreBurnMinReserve"], 0)
        self.assertEqual(argument_yaml["UrgentTasks"]["ShadowCommissionWarnThreshold"], 25)

        # args.json
        args_json = json.loads(
            (REPO_ROOT / "module/config/argument/args.json").read_text(encoding="utf-8")
        )
        combat_args = args_json["Combat"]["Combat"]
        self.assertIs(combat_args["OtherworldCoreBurnEnable"]["value"], False)
        self.assertEqual(combat_args["OtherworldCoreBurnThreshold"]["value"], 20)
        self.assertEqual(combat_args["OtherworldCoreBurnMaxRuns"]["value"], 10)
        self.assertEqual(combat_args["OtherworldCoreBurnMinReserve"]["value"], 0)
        self.assertEqual(
            args_json["Combat"]["UrgentTasks"]["ShadowCommissionWarnThreshold"]["value"], 25
        )

        # config/template.json
        template_json = json.loads(
            (REPO_ROOT / "config/template.json").read_text(encoding="utf-8")
        )
        self.assertIs(template_json["Combat"]["Combat"]["OtherworldCoreBurnEnable"], False)
        self.assertEqual(template_json["Combat"]["Combat"]["OtherworldCoreBurnThreshold"], 20)
        self.assertEqual(template_json["Combat"]["Combat"]["OtherworldCoreBurnMaxRuns"], 10)
        self.assertEqual(template_json["Combat"]["Combat"]["OtherworldCoreBurnMinReserve"], 0)
        self.assertEqual(
            template_json["Combat"]["UrgentTasks"]["ShadowCommissionWarnThreshold"], 25
        )

        # All 5 i18n languages
        combat_keys = (
            "OtherworldCoreBurnEnable",
            "OtherworldCoreBurnThreshold",
            "OtherworldCoreBurnMaxRuns",
            "OtherworldCoreBurnMinReserve",
        )
        for lang in ("zh-CN", "zh-TW", "en-US", "ja-JP", "es-ES"):
            i18n = json.loads(
                (REPO_ROOT / f"module/config/i18n/{lang}.json").read_text(encoding="utf-8")
            )
            for key in combat_keys:
                self.assertIn(key, i18n["Combat"], msg=f"Missing {key} in {lang}")
            self.assertIn(
                "ShadowCommissionWarnThreshold",
                i18n["UrgentTasks"],
                msg=f"Missing ShadowCommissionWarnThreshold in {lang}",
            )

    def test_b1_normal_session_settled_still_runs_otherworld_core_burn_before_delay(self):
        """B1 regression: settling a regular background repeat session must not bypass
        _run_otherworld_core_burn_if_ready() before _combat_delay_after_settled().
        """
        task = _make_stub_combat()
        task.config.Emulator_PackageName = "com.stove.epic7.google"
        task.config.Combat_HuntBoss = "Wyvern"
        task.config.Combat_OtherworldCoreBurnEnable = True

        active_session = {
            "domain": "Hunt",
            "element": "Fire",
            "grade": "Hell",
            "source": "background",
            "state": "running",
        }
        runtime_state = {"active": True}

        call_order: list[str] = []

        def _burn_side_effect():
            call_order.append("otherworld_burn")
            return 2

        def _delay_side_effect():
            call_order.append("delay_after_settled")

        task._rune_balance_enabled = MagicMock(return_value=False)
        task._new_daily_combat_budget = MagicMock(return_value=SimpleNamespace(active=False))
        task._prepare_background_repeat_check_context = MagicMock()
        task._adopt_existing_background_repeat_combat = MagicMock()
        task._combat_runtime_active = MagicMock(side_effect=lambda: runtime_state["active"])
        task._combat_runtime_session = MagicMock(return_value=active_session)
        task._is_repeat_result_window = MagicMock(return_value=False)
        task.is_in_main = MagicMock(return_value=True)
        task._watch_repeat_combat = MagicMock(return_value="finished")
        task._settle_daily_repeat_budget = MagicMock()
        task._combat_runtime_clear = MagicMock(
            side_effect=lambda: runtime_state.__setitem__("active", False)
        )
        task._urgent_tasks_enabled = MagicMock(return_value=False)
        task._run_otherworld_core_burn_if_ready = MagicMock(side_effect=_burn_side_effect)
        task._rune_balance_after_settled = MagicMock()
        task._schedule_rewards_if_needed = MagicMock()
        task._combat_delay_after_settled = MagicMock(side_effect=_delay_side_effect)

        with patch("tasks.dungeon.dungeon.server.lang", "global_cn"):
            self.assertTrue(task.run(resume_only=False))

        task._run_otherworld_core_burn_if_ready.assert_called_once()
        task._combat_delay_after_settled.assert_called_once()
        self.assertEqual(call_order, ["otherworld_burn", "delay_after_settled"])
        # completed_sessions = 1 (settled normal) + 2 (otherworld burn) = 3
        task._schedule_rewards_if_needed.assert_called_once_with(3, runtime_active=False)
        # Persistent HuntBoss must remain untouched
        self.assertEqual(task.config.Combat_HuntBoss, "Wyvern")

        # When resume_only=True, only settle the background session without starting new core burn.
        runtime_state["active"] = True
        task._run_otherworld_core_burn_if_ready.reset_mock()
        with patch("tasks.dungeon.dungeon.server.lang", "global_cn"):
            self.assertTrue(task.run(resume_only=True))
        task._run_otherworld_core_burn_if_ready.assert_not_called()

    def test_ocr_server_repeat_resources_held_currency_row_fallback_and_fail_closed(self):
        """Origin 8.8 held-currency row fallback reads spectral_core=11 and leif=1396 fail-closed."""
        task = _make_stub_combat()
        task.config.Combat_Domain = "Hunt"
        task.config.Combat_HuntBoss = "Wyvern"
        task.config.Combat_HuntGrade = "Dimensional"
        task._match_repeat_resource_icon = MagicMock(return_value=None)
        task._ocr_lang = MagicMock(return_value="cn")
        task.image_crop = MagicMock(return_value=np.zeros((43, 80, 3), dtype=np.uint8))

        with (
            patch(
                "tasks.dungeon.repeat.OcrWhiteLetterOnComplexBackground.detect_and_ocr",
                return_value=[SimpleNamespace(ocr_text="持有货币")],
            ),
            patch(
                "tasks.dungeon.repeat.OcrResourceBar.ocr_single_line",
                side_effect=["11", "1,396"],
            ),
        ):
            parsed = task._ocr_server_repeat_resources()
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(set(parsed), {"spectral_core", "leif"})
        self.assertEqual(parsed["spectral_core"].value, 11)
        self.assertEqual(parsed["leif"].value, 1396)

        # Fail-closed when label is cost row ("消耗货币") instead of held row ("持有货币").
        with (
            patch(
                "tasks.dungeon.repeat.OcrWhiteLetterOnComplexBackground.detect_and_ocr",
                return_value=[SimpleNamespace(ocr_text="消耗货币 (1次)")],
            ),
            patch(
                "tasks.dungeon.repeat.OcrResourceBar.ocr_single_line",
                side_effect=["1", "2"],
            ) as value_ocr,
        ):
            self.assertIsNone(task._ocr_server_repeat_resources())
            value_ocr.assert_not_called()


if __name__ == "__main__":
    unittest.main()

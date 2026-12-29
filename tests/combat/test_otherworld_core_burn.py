"""Offline unit tests for PR-3: Otherworld Ogre spectral-core burn & Shadow Commission overflow warning."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import yaml

from module.config.config import AzurLaneConfig
from module.config.config_generated import GeneratedConfig
from tasks.dungeon.otherworld_core import (
    check_shadow_commission_overflow,
    plan_otherworld_core_burn,
    temporary_otherworld_core_burn_config,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


class _TrackingConfig:
    """Mimics AzurLaneConfig.__setattr__ persistence trap for bound keys."""

    def __init__(self):
        object.__setattr__(self, "bound", {
            "Combat_Domain": "Combat.Combat.Domain",
            "Combat_HuntBoss": "Combat.Combat.HuntBoss",
            "Combat_RepeatCombatLeifCount": "Combat.Combat.RepeatCombatLeifCount",
            "Combat_RepeatCombatPrioritizeStamina": "Combat.Combat.RepeatCombatPrioritizeStamina",
        })
        object.__setattr__(self, "modified", {})
        object.__setattr__(self, "save_calls", 0)
        object.__setattr__(self, "Combat_Domain", "Hunt")
        object.__setattr__(self, "Combat_HuntBoss", "Wyvern")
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


class OtherworldCoreBurnTests(unittest.TestCase):
    def test_plan_otherworld_core_burn_fail_closed_boundaries(self):
        # Disabled
        res = plan_otherworld_core_burn(
            enabled=False, spectral_core=50, threshold=20, max_runs=10, min_reserve=0
        )
        self.assertFalse(res["should_burn"])
        self.assertEqual(res["planned_runs"], 0)
        self.assertEqual(res["reason"], "disabled")

        # Non-bool truthy enabled must fail closed
        res = plan_otherworld_core_burn(
            enabled=1, spectral_core=50, threshold=20, max_runs=10, min_reserve=0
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
        # Normal exit
        with temporary_otherworld_core_burn_config(cfg, planned_runs=3) as ctx:
            self.assertEqual(ctx["planned_runs"], 3)
            self.assertEqual(cfg.Combat_Domain, "Hunt")
            self.assertEqual(cfg.Combat_HuntBoss, "Ogre")
            # Hard-locked 0 Leif even though original config was 5
            self.assertEqual(cfg.Combat_RepeatCombatLeifCount, 0)
            self.assertFalse(cfg.Combat_RepeatCombatPrioritizeStamina)
            self.assertEqual(cfg.save_calls, 0)
            self.assertEqual(cfg.modified, {})

        self.assertEqual(cfg.Combat_Domain, "Hunt")
        self.assertEqual(cfg.Combat_HuntBoss, "Wyvern")
        self.assertEqual(cfg.Combat_RepeatCombatLeifCount, 5)
        self.assertTrue(cfg.Combat_RepeatCombatPrioritizeStamina)
        self.assertEqual(cfg.save_calls, 0)
        self.assertEqual(cfg.modified, {})

        # Exception exit must still 100% restore and never persist
        with (
            self.assertRaises(RuntimeError),
            temporary_otherworld_core_burn_config(cfg, planned_runs=2),
        ):
            self.assertEqual(cfg.Combat_HuntBoss, "Ogre")
            self.assertEqual(cfg.Combat_RepeatCombatLeifCount, 0)
            raise RuntimeError("simulated mid-battle failure")

        self.assertEqual(cfg.Combat_Domain, "Hunt")
        self.assertEqual(cfg.Combat_HuntBoss, "Wyvern")
        self.assertEqual(cfg.Combat_RepeatCombatLeifCount, 5)
        self.assertTrue(cfg.Combat_RepeatCombatPrioritizeStamina)
        self.assertEqual(cfg.save_calls, 0)
        self.assertEqual(cfg.modified, {})

    def test_temporary_config_override_on_real_azurlane_config_never_calls_save(self):
        cfg = AzurLaneConfig("template", task="Combat")
        object.__setattr__(cfg, "Combat_Domain", "SpiritAltar")
        object.__setattr__(cfg, "Combat_HuntBoss", "Wyvern")
        object.__setattr__(cfg, "Combat_RepeatCombatLeifCount", 5)
        object.__setattr__(cfg, "Combat_RepeatCombatPrioritizeStamina", True)
        cfg.bound.update({
            "Combat_Domain": "Combat.Combat.Domain",
            "Combat_HuntBoss": "Combat.Combat.HuntBoss",
            "Combat_RepeatCombatLeifCount": "Combat.Combat.RepeatCombatLeifCount",
            "Combat_RepeatCombatPrioritizeStamina": "Combat.Combat.RepeatCombatPrioritizeStamina",
        })
        cfg.modified.clear()

        with patch.object(cfg, "save", wraps=cfg.save) as save_mock:
            with temporary_otherworld_core_burn_config(cfg, planned_runs=1):
                self.assertEqual(cfg.Combat_Domain, "Hunt")
                self.assertEqual(cfg.Combat_HuntBoss, "Ogre")
                self.assertEqual(cfg.Combat_RepeatCombatLeifCount, 0)
                self.assertFalse(cfg.Combat_RepeatCombatPrioritizeStamina)
            save_mock.assert_not_called()

        self.assertEqual(cfg.Combat_Domain, "SpiritAltar")
        self.assertEqual(cfg.Combat_HuntBoss, "Wyvern")
        self.assertEqual(cfg.Combat_RepeatCombatLeifCount, 5)
        self.assertTrue(cfg.Combat_RepeatCombatPrioritizeStamina)
        self.assertEqual(cfg.modified, {})

    def test_shadow_commission_warn_threshold_boundaries(self):
        def _make_cfg(value: int, total: int = 30, threshold: int = 25):
            return SimpleNamespace(
                UrgentTasks_ShadowCommissionWarnThreshold=threshold,
                stored=SimpleNamespace(
                    ShadowCommission=SimpleNamespace(value=value, total=total)
                ),
            )

        # 24 -> no warning
        with patch("tasks.dungeon.otherworld_core.logger.warning") as warn_mock:
            res = check_shadow_commission_overflow(
                _make_cfg(24),
                urgent_tasks_enabled=True,
                urgent_tasks_checked=False,
            )
            self.assertFalse(res["warned"])
            self.assertEqual(res["status"], "ok")
            warn_mock.assert_not_called()

        # 25 -> warning emitted with status
        with patch("tasks.dungeon.otherworld_core.logger.warning") as warn_mock:
            res = check_shadow_commission_overflow(
                _make_cfg(25),
                urgent_tasks_enabled=False,
                urgent_tasks_checked=False,
            )
            self.assertTrue(res["warned"])
            self.assertEqual(res["status"], "urgent_tasks_disabled")
            warn_mock.assert_called_once()
            msg = warn_mock.call_args[0][0]
            self.assertIn("25/30", msg)
            self.assertIn("25", msg)

        # 28 with UrgentTasks already checked today
        with patch("tasks.dungeon.otherworld_core.logger.warning") as warn_mock:
            res = check_shadow_commission_overflow(
                _make_cfg(28),
                urgent_tasks_enabled=True,
                urgent_tasks_checked=True,
            )
            self.assertTrue(res["warned"])
            self.assertEqual(res["status"], "urgent_tasks_checked_today")
            warn_mock.assert_called_once()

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


if __name__ == "__main__":
    unittest.main()

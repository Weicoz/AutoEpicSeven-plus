"""Next-03:00 stamina reserve rule: fixed-clock unit and integration tests."""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from module.config import server
from module.config.stored.classes import StoredStamina

server.set_lang("global_cn")

from tasks.base.resource_scheduling import (
    RESOURCE_RECOVERY_SECONDS,
    ResourceCoordinator,
)
from tasks.base.stamina_reserve import (
    DEFAULT_STAMINA_CAP,
    STAMINA_REGEN_MINUTES,
    compute_stamina_reserve_floor,
    evaluate_stamina_spend,
    next_stamina_reset,
    next_stamina_spendable_time,
    stamina_reserve_floor,
    stamina_reserve_settings,
)
from tasks.dungeon.dungeon import Combat
from tests.support.interaction import InteractionReplay, scene
from tests.support.offline import ControlledClock

ROOT = Path(__file__).resolve().parents[2]


def config(stamina_reserve=True, cap=360, **attrs):
    data = {
        "Combat.Combat.StaminaReserveNext0300": stamina_reserve,
        "Combat.Combat.StaminaCap": cap,
    }

    def cross_get(key, default=None):
        return data.get(key, default)

    def cross_set(key, value):
        data[key] = value

    base = SimpleNamespace(
        data=data,
        modified={},
        cross_get=cross_get,
        cross_set=cross_set,
        Emulator_PackageName="com.stove.epic7.google",
        Emulator_GameLanguage="cn",
        Scheduler_ServerUpdate="02:00",
        task=SimpleNamespace(command="Combat"),
    )
    for key, value in attrs.items():
        setattr(base, key, value)
    return base


class FixedClockFloorTests(unittest.TestCase):
    def test_floor_before_and_at_next_0300(self):
        # One minute before 03:00 -> 1 recoverable point missing from cap.
        self.assertEqual(
            compute_stamina_reserve_floor(datetime(2026, 12, 22, 2, 59, 0)),
            359,
        )
        self.assertEqual(
            compute_stamina_reserve_floor(datetime(2026, 12, 22, 2, 55, 0)),
            359,
        )
        # 301 seconds left -> ceil(301/300) = 2 missing points.
        self.assertEqual(
            compute_stamina_reserve_floor(datetime(2026, 12, 22, 2, 54, 59)),
            358,
        )
        # Exactly 03:00 rolls to the NEXT day's 03:00 (24h = 288 points).
        reset = datetime(2026, 12, 22, 3, 0, 0)
        self.assertEqual(
            next_stamina_reset(reset).replace(tzinfo=None),
            datetime(2026, 12, 23, 3, 0, 0),
        )
        self.assertEqual(compute_stamina_reserve_floor(reset), 72)
        self.assertEqual(
            compute_stamina_reserve_floor(datetime(2026, 12, 22, 20, 0, 0)),
            276,
        )

    def test_cross_day_boundary(self):
        # New Year's Eve 23:59:59 -> 3h00m01s before 2027-01-01 03:00.
        self.assertEqual(
            compute_stamina_reserve_floor(datetime(2026, 12, 31, 23, 59, 59)),
            323,
        )
        self.assertEqual(
            compute_stamina_reserve_floor(datetime(2027, 1, 1, 3, 0, 0)),
            72,
        )
        self.assertEqual(
            compute_stamina_reserve_floor(datetime(2027, 1, 1, 2, 0, 0)),
            348,
        )

    def test_cap_override_and_clamp(self):
        now = datetime(2026, 12, 22, 2, 0, 0)  # 12 recoverable points
        self.assertEqual(compute_stamina_reserve_floor(now, cap=360), 348)
        self.assertEqual(compute_stamina_reserve_floor(now, cap=400), 388)
        self.assertEqual(compute_stamina_reserve_floor(now, cap=100), 88)
        # Small cap clamps to zero after 03:00.
        self.assertEqual(
            compute_stamina_reserve_floor(datetime(2026, 12, 22, 3, 0, 0), cap=100),
            0,
        )
        cfg = config(cap=400)
        self.assertEqual(stamina_reserve_settings(cfg), (True, 400))
        self.assertEqual(stamina_reserve_floor(cfg, now), 388)

    def test_rule_disabled_has_zero_floor(self):
        cfg = config(stamina_reserve=False, cap=360)
        self.assertEqual(stamina_reserve_settings(cfg), (False, 360))
        self.assertEqual(
            compute_stamina_reserve_floor(
                datetime(2026, 12, 22, 2, 59, 0), enabled=False
            ),
            0,
        )
        self.assertEqual(stamina_reserve_floor(cfg, datetime(2026, 12, 22, 2, 59, 0)), 0)

    def test_regen_parameter_is_five_minutes_everywhere(self):
        self.assertEqual(STAMINA_REGEN_MINUTES, 5)
        self.assertEqual(RESOURCE_RECOVERY_SECONDS["stamina"], 300)
        self.assertEqual(StoredStamina.RECOVER_SECONDS, 300)


class SpendGateTests(unittest.TestCase):
    def test_floor_greater_or_equal_to_current_blocks_spending(self):
        now = datetime(2026, 12, 22, 3, 0, 0)  # floor=72
        self.assertEqual(compute_stamina_reserve_floor(now), 72)
        for current in (0, 71, 72):
            with self.subTest(current=current):
                decision = evaluate_stamina_spend(current, 20, config(), now)
                self.assertFalse(decision.allowed)
                self.assertEqual(decision.floor, 72)
                self.assertIn(decision.reason, ("floor_not_exceeded", "spend_would_breach_floor"))

    def test_exactly_one_affordable_run_then_stop_at_floor(self):
        now = datetime(2026, 12, 22, 3, 0, 0)  # floor=72
        current = 92
        first = evaluate_stamina_spend(current, 20, config(), now)
        self.assertTrue(first.allowed)
        self.assertEqual(first.remaining, 72)
        self.assertEqual(first.spendable, 20)
        # After the single spend the balance sits on the floor.
        second = evaluate_stamina_spend(first.remaining, 20, config(), now)
        self.assertFalse(second.allowed)
        self.assertEqual(second.reason, "floor_not_exceeded")
        # A single spend of 21 would breach the floor from 92.
        breach = evaluate_stamina_spend(92, 21, config(), now)
        self.assertFalse(breach.allowed)
        self.assertEqual(breach.reason, "spend_would_breach_floor")

    def test_unknown_or_invalid_stamina_is_not_allowed(self):
        now = datetime(2026, 12, 22, 3, 0, 0)
        self.assertFalse(evaluate_stamina_spend(None, 20, config(), now).allowed)
        self.assertFalse(evaluate_stamina_spend("bad", 20, config(), now).allowed)

    def test_bool_cap_and_invalid_cost_or_reserve_fail_closed(self):
        now = datetime(2026, 12, 22, 3, 0, 0)
        self.assertEqual(stamina_reserve_settings(config(cap=True)), (True, 360))
        for bad_cost in ("bad", True, -1, None):
            decision = evaluate_stamina_spend(300, bad_cost, config(), now)
            self.assertFalse(decision.allowed)
            self.assertEqual(decision.reason, "cost_invalid")
        reserve_bad = evaluate_stamina_spend(
            300, 20, config(), now, extra_reserve=True
        )
        self.assertFalse(reserve_bad.allowed)
        self.assertEqual(reserve_bad.reason, "reserve_invalid")
        self.assertIsNone(
            next_stamina_spendable_time(100, "bad", config(), now=now)
        )

    def test_reserve_callers_use_shanghai_clock(self):
        from tasks.automaton_tower import automaton_tower
        from tasks.base.stamina_reserve import local_now as reserve_now
        from tasks.dungeon import (
            burnout,
            daily,
            episode_push,
            repeat,
            side_story_push,
            urgent_tasks,
        )
        from tasks.knights import world_boss, world_boss_resources

        for module in (
            burnout,
            daily,
            episode_push,
            repeat,
            side_story_push,
            urgent_tasks,
            world_boss,
            world_boss_resources,
            automaton_tower,
        ):
            with self.subTest(module=module.__name__):
                self.assertIs(module.local_now, reserve_now)

    def test_cap_override_changes_spendable_budget(self):
        now = datetime(2026, 12, 22, 3, 0, 0)
        # cap=100 -> floor 0; 20 stamina can spend all the way to 0.
        decision = evaluate_stamina_spend(20, 20, config(cap=100), now)
        self.assertTrue(decision.allowed)
        self.assertEqual(decision.floor, 0)
        self.assertEqual(decision.remaining, 0)

    def test_next_spendable_time_waits_for_next_0300_reset(self):
        now = datetime(2026, 12, 21, 20, 0, 0)  # floor=276
        target = next_stamina_spendable_time(
            280, 20, config(), now=now, capacity=360
        )
        self.assertEqual(target, datetime(2026, 12, 22, 3, 0, 0))

    def test_next_spendable_time_recovers_at_five_minutes_per_point(self):
        now = datetime(2026, 12, 21, 20, 0, 0)
        target = next_stamina_spendable_time(
            8,
            80,
            config(stamina_reserve=False),
            now=now,
            capacity=360,
        )
        self.assertEqual(target, now + timedelta(minutes=72 * 5))


class ConfigSourceTests(unittest.TestCase):
    def test_template_and_args_default_enable_next_0300_reserve(self):
        template = json.loads((ROOT / "config/template.json").read_text(encoding="utf-8"))
        self.assertIs(template["Combat"]["Combat"]["StaminaReserveNext0300"], True)
        self.assertEqual(template["Combat"]["Combat"]["StaminaCap"], DEFAULT_STAMINA_CAP)
        args = json.loads(
            (ROOT / "module/config/argument/args.json").read_text(encoding="utf-8")
        )
        self.assertIs(args["Combat"]["Combat"]["StaminaReserveNext0300"]["value"], True)
        self.assertEqual(
            args["Combat"]["Combat"]["StaminaCap"]["value"], DEFAULT_STAMINA_CAP
        )
        from module.config.config_generated import GeneratedConfig

        self.assertIs(GeneratedConfig.Combat_StaminaReserveNext0300, True)
        self.assertEqual(GeneratedConfig.Combat_StaminaCap, DEFAULT_STAMINA_CAP)

    def test_disabling_reserve_hides_cap_option(self):
        from module.config.config_updater import ConfigUpdater

        updater = ConfigUpdater()
        hidden = updater.get_hidden_args(
            {"Combat": {"Combat": {"StaminaReserveNext0300": False}}}
        )
        self.assertIn("Combat.Combat.StaminaCap", hidden)
        shown = updater.get_hidden_args(
            {"Combat": {"Combat": {"StaminaReserveNext0300": True}}}
        )
        self.assertNotIn("Combat.Combat.StaminaCap", shown)


class CombatIntegrationTests(unittest.TestCase):
    def setUp(self):
        server.set_lang("global_cn")
        self.clock = ControlledClock()
        self.clock.__enter__()
        self.addCleanup(self.clock.__exit__, None, None, None)

    def replay(self, frames, *, now, reserve=True, cap=360):
        replay = InteractionReplay(Combat, frames, self.clock)
        task = replay.task
        task.config = config(stamina_reserve=reserve, cap=cap, task=SimpleNamespace(command="Combat"))
        task.config.cross_set("Combat.Scheduler.NextRun", now + timedelta(hours=10))
        task.config.Combat_Domain = "Hunt"
        task.config.Combat_HuntBoss = "Wyvern"
        task.config.Combat_HuntGrade = "Hell"
        task.config.Combat_BurnoutMode = "Daily"
        task.config.stored = SimpleNamespace(
            Stamina=SimpleNamespace(value=0, total=cap),
            Skystone=SimpleNamespace(value=0),
        )
        task._raise_if_package_full = lambda: None
        task._handle_dungeon_additional = lambda: False
        task._handle_dungeon_network_error = lambda **kwargs: False
        task.handle_ui_recovery = lambda: False
        task._is_fast_combat_locked = lambda: False
        task._combat_supports_fast_combat = lambda: True
        task._detect_auto_combat_state = lambda: None
        task._leave_to_main = lambda **kwargs: True
        task._combat_delay_after_settled = lambda: task.config.task_delay(minute=1)
        return replay

    def test_available_stamina_keeps_floor_and_cap_override(self):
        now = datetime(2026, 12, 22, 3, 0, 0)  # floor=72
        task = object.__new__(Combat)
        task.config = config()
        with patch("tasks.dungeon.burnout.local_now", return_value=now):
            self.assertEqual(task._combat_available_stamina(92), 20)
            task.config.cross_set("Combat.Combat.StaminaCap", 100)
            self.assertEqual(task._combat_available_stamina(92), 92)

    def test_fast_start_blocked_at_floor_does_not_click_or_spend(self):
        now = datetime(2026, 12, 22, 3, 0, 0)  # floor=72
        prepare = scene("REPEAT_COMBAT_MENU", "FAST_COMBAT_ON", "COMBAT_START")
        replay = self.replay([prepare] * 5, now=now)
        task = replay.task
        task._combat_stamina_raw = 72
        task._stamina_pending_spend = 20
        with patch("tasks.dungeon.burnout.local_now", return_value=now):
            self.assertFalse(task._run_fast_combat())
        self.assertEqual(replay.clicks("COMBAT_START"), [])
        self.assertTrue(task._combat_stamina_deferred)
        self.assertEqual(task._combat_stamina_raw, 72)

    def test_fast_start_allows_single_run_then_stops_at_floor(self):
        now = datetime(2026, 12, 22, 3, 0, 0)  # floor=72
        prepare = scene("REPEAT_COMBAT_MENU", "FAST_COMBAT_ON", "COMBAT_START")
        frames = (
            [prepare] * 5
            + [scene("FAST_COMBAT_RESULT_CLOSE")] * 3
            + [scene("REPEAT_COMBAT_MENU", "FAST_COMBAT_ON")] * 5
        )
        replay = self.replay(frames, now=now)
        task = replay.task
        task._combat_stamina_raw = 92
        task._stamina_pending_spend = 20
        with patch("tasks.dungeon.burnout.local_now", return_value=now):
            self.assertTrue(task._run_fast_combat())
        self.assertEqual(replay.clicks("COMBAT_START"), [0])
        self.assertEqual(task._combat_stamina_raw, 72)
        # The next prepared batch sees the floor and is refused.
        replay2 = self.replay([prepare] * 5, now=now)
        task2 = replay2.task
        task2._combat_stamina_raw = task._combat_stamina_raw
        task2._stamina_pending_spend = 20
        with patch("tasks.dungeon.burnout.local_now", return_value=now):
            self.assertFalse(task2._run_fast_combat())
        self.assertEqual(replay2.clicks("COMBAT_START"), [])

    def test_normal_start_blocked_when_floor_equals_current(self):
        now = datetime(2026, 12, 22, 3, 0, 0)
        prepare = scene("REPEAT_COMBAT_MENU", "FAST_COMBAT_OFF", "COMBAT_START")
        replay = self.replay([prepare] * 5, now=now)
        task = replay.task
        task._combat_stamina_raw = 72
        with patch("tasks.dungeon.burnout.local_now", return_value=now):
            self.assertFalse(task._run_normal_combat(lambda: False))
        self.assertEqual(replay.actions, [])
        self.assertTrue(task._combat_stamina_deferred)

    def test_normal_start_unknown_cost_fails_closed_and_audits(self):
        now = datetime(2026, 12, 22, 3, 0, 0)
        prepare = scene("REPEAT_COMBAT_MENU", "FAST_COMBAT_OFF", "COMBAT_START")
        replay = self.replay([prepare] * 5, now=now)
        task = replay.task
        task.config.Combat_Domain = "SpiritAltar"
        task.config.Combat_AltarGrade = "MissingGrade"
        task._combat_stamina_raw = 300
        with (
            patch("tasks.dungeon.burnout.local_now", return_value=now),
            patch("tasks.dungeon.burnout.log_stamina_decision") as log,
        ):
            self.assertFalse(task._run_normal_combat(lambda: False))
        self.assertEqual(replay.actions, [])
        self.assertTrue(task._combat_stamina_deferred)
        self.assertTrue(task._combat_stamina_cost_unknown)
        self.assertTrue(
            any(call.args[0].reason == "cost_unknown" for call in log.call_args_list)
        )

    def test_fast_start_unknown_planned_cost_fails_closed_even_legacy(self):
        now = datetime(2026, 12, 22, 3, 0, 0)
        prepare = scene("REPEAT_COMBAT_MENU", "FAST_COMBAT_ON", "COMBAT_START")
        replay = self.replay([prepare] * 5, now=now, reserve=False)
        task = replay.task
        task._combat_stamina_raw = 300
        task._stamina_pending_spend = None
        with patch("tasks.dungeon.burnout.local_now", return_value=now):
            self.assertFalse(task._run_fast_combat())
        self.assertEqual(replay.actions, [])
        self.assertTrue(task._combat_stamina_deferred)
        self.assertTrue(task._combat_stamina_cost_unknown)

    def test_fast_retry_keeps_full_batch_cost_until_settlement(self):
        now = datetime(2026, 12, 22, 3, 0, 0)  # floor=72
        prepare = scene(
            "REPEAT_COMBAT_MENU", "FAST_COMBAT_ON", "COMBAT_START", seconds=0.1
        )
        slow_prepare = scene(
            "REPEAT_COMBAT_MENU", "FAST_COMBAT_ON", "COMBAT_START", seconds=5.0
        )
        replay = self.replay([prepare, slow_prepare, prepare], now=now)
        task = replay.task
        task._combat_stamina_raw = 300
        task._stamina_pending_spend = 200  # 10x fast combat batch
        with patch("tasks.dungeon.burnout.local_now", return_value=now):
            self.assertFalse(task._run_fast_combat())
        self.assertEqual(replay.clicks("COMBAT_START"), [0])
        self.assertTrue(task._combat_stamina_deferred)
        self.assertEqual(task._combat_stamina_raw, 100)
        self.assertIsNone(task._stamina_pending_spend)


class CombatWaitTests(unittest.TestCase):
    def test_burnout_waits_until_reset_instead_of_spinning_before_reset(self):
        now = datetime(2026, 12, 21, 20, 0, 0)  # floor=276
        cfg = config(stamina_reserve=True, cap=360)
        cfg.delay_calls = []
        cfg.task_delay = lambda **kwargs: cfg.delay_calls.append(kwargs)
        cfg.is_task_enabled = lambda name: True

        class FakeCombat(Combat):
            def _combat_burnout_enabled(self):
                return True

            def _combat_burnout_batch_need(self):
                return 20

            def _combat_burnout_refresh_status(self):
                return False

            def _combat_is_farm_task(self):
                return False

            def _uses_server_repeat_combat(self):
                return False

        combat = object.__new__(FakeCombat)
        combat.config = cfg
        with (
            patch("tasks.dungeon.burnout.local_now", return_value=now),
            patch("tasks.base.resource_scheduling.local_now", return_value=now),
        ):
            ResourceCoordinator(cfg).observe(
                {"stamina": _resource_value(280, 360)}, "Main"
            )
            self.assertTrue(combat._combat_burnout_schedule())
        self.assertEqual(cfg.delay_calls[-1]["target"], datetime(2026, 12, 22, 3, 0, 0))


class UrgentTasksReserveIntegrationTests(unittest.TestCase):
    def test_urgent_tasks_stamina_shrinks_by_floor_before_consumption(self):
        from tests.support.history_urgent_tasks_first_clear import Daily

        now = datetime(2026, 12, 22, 3, 0, 0)  # floor=72
        # Daily fixture cost=30. 101 owned - 72 floor = 29 < 30: refuse.
        daily = Daily(pet=False)
        daily.config.cross_set("Combat.Combat.StaminaReserveNext0300", True)
        daily.config.cross_set("Combat.Combat.StaminaCap", 360)
        daily.stamina = 101
        daily.fast_enabled = False
        with patch("tasks.dungeon.urgent_tasks.local_now", return_value=now):
            self.assertEqual(daily._run_urgent_tasks_daily(), (False, 0))
        self.assertEqual(daily.steps, [])
        self.assertTrue(daily._combat_stamina_deferred)

        # 102 owned - 72 floor = 30: one foreground clear is allowed.
        allowed = Daily(pet=False)
        allowed.config.cross_set("Combat.Combat.StaminaReserveNext0300", True)
        allowed.config.cross_set("Combat.Combat.StaminaCap", 360)
        allowed.stamina = 102
        allowed.fast_enabled = False
        with patch("tasks.dungeon.urgent_tasks.local_now", return_value=now):
            self.assertEqual(allowed._run_urgent_tasks_daily(), (True, 5))
        self.assertIn("normal", allowed.steps)

    def test_urgent_repeat_target_zero_marks_deferred(self):
        from tests.support.history_urgent_tasks_first_clear import Daily

        daily = Daily(gray=False, pet=True)
        daily.fast_enabled = False
        daily.stamina = 29
        daily._server_repeat_target_leif_count = lambda stamina: 0
        self.assertEqual(daily._run_urgent_tasks_daily(), (False, 0))
        self.assertTrue(daily._combat_stamina_deferred)

    def test_urgent_repeat_zero_leif_config_falls_back_to_foreground_and_stops_when_low(self):
        from tests.support.history_urgent_tasks_first_clear import Daily

        # Plenty of stamina + RepeatCombatLeifCount=0: skip server repeat, run foreground normal combat.
        daily = Daily(gray=False, pet=True)
        daily.fast_enabled = False
        daily.stamina = 150
        daily._repeat_combat_leif_count = lambda: 0
        daily._combat_burnout_enabled = lambda: False
        daily._repeat_leif_step = lambda: 1
        daily._server_repeat_target_leif_count = lambda stamina: 0
        self.assertEqual(daily._run_urgent_tasks_daily(), (True, 5))
        self.assertNotIn("repeat_prepare", daily.steps)
        self.assertNotIn("repeat", daily.steps)
        self.assertIn("normal", daily.steps)

        # Low stamina (<30) + RepeatCombatLeifCount=0: still defers with 0 repeat & 0 leifs.
        low = Daily(gray=False, pet=True)
        low.fast_enabled = False
        low.stamina = 20
        low._repeat_combat_leif_count = lambda: 0
        low._combat_burnout_enabled = lambda: False
        low._repeat_leif_step = lambda: 1
        low._server_repeat_target_leif_count = lambda stamina: 0
        self.assertEqual(low._run_urgent_tasks_daily(), (False, 0))
        self.assertTrue(low._combat_stamina_deferred)
        self.assertNotIn("repeat_prepare", low.steps)
        self.assertNotIn("normal", low.steps)


class CombatDeferRuleTests(unittest.TestCase):
    def test_small_server_repeat_unit_and_fixed_completion_helpers(self):
        task = object.__new__(Combat)
        self.assertTrue(task._combat_server_repeat_should_defer(None, False))
        self.assertTrue(task._combat_server_repeat_should_defer(0, True))
        self.assertTrue(task._combat_server_repeat_should_defer(40, False))
        self.assertFalse(task._combat_server_repeat_should_defer(40, True))
        self.assertFalse(task._combat_server_repeat_should_defer(80, False))
        task.config = config()
        task._combat_is_farm_task = lambda: False
        task._combat_burnout_enabled = lambda: False
        task._combat_repeat_count = lambda: 5
        self.assertTrue(task._combat_fixed_repeat_completed_by_fast(5))
        self.assertFalse(task._combat_fixed_repeat_completed_by_fast(4))
        task._combat_burnout_enabled = lambda: True
        self.assertFalse(task._combat_fixed_repeat_completed_by_fast(5))

    def test_urgent_domain_override_uses_urgent_need_for_defer(self):
        now = datetime(2026, 12, 22, 3, 0, 0)  # floor=72
        cfg = config()
        calls = []
        cfg.task_delay = lambda **kwargs: calls.append(kwargs)
        task = object.__new__(Combat)
        task.config = cfg
        task._combat_domain_override = "UrgentTasks"
        task._uses_server_repeat_combat = lambda: False
        task._combat_stamina_raw = 101
        with patch("tasks.dungeon.burnout.local_now", return_value=now):
            self.assertTrue(task._combat_delay_for_stamina_reserve())
        # Urgent Tasks cost 30: 101 - 30 = 71 < floor 72, so wait for reset.
        self.assertEqual(calls[-1]["target"], datetime(2026, 12, 23, 3, 0, 0))


def _resource_value(value, total=0):
    from tests.support.resources import resource_values

    return resource_values(stamina=(value, total))["stamina"]


class EpisodeReserveIntegrationTests(unittest.TestCase):
    def test_episode_push_resets_stale_deferred_target(self):
        from tests.support.episode import EpisodeReplay

        now = datetime(2026, 12, 22, 3, 0, 0)
        prepare = "REPEAT_COMBAT_MENU"
        frames = [
            scene(prepare, "COMBAT_START", stamina=(20, 92), seconds=0.1),
            scene(prepare, "COMBAT_START", stamina=(20, 92), seconds=0.1),
            scene(prepare, "COMBAT_START", stamina=(20, 92), seconds=0.1),
            scene("COMBAT_RESULT_CLEAR", seconds=0.1),
            scene(map_ready=True, seconds=0.1),
        ]
        with ControlledClock() as clock:
            replay = EpisodeReplay(frames, clock)
            replay.task.config = config()
            replay.task._stamina_deferred_target = datetime(2030, 1, 1, 3, 0, 0)
            with (
                patch("tasks.dungeon.side_story_push.local_now", return_value=now),
                patch("tasks.dungeon.episode_push.local_now", return_value=now),
            ):
                replay.task._push(limit=1)
            self.assertIsNone(replay.task._stamina_deferred_target)

    def test_main_episode_start_respects_floor_after_three_stable_frames(self):
        from tests.support.episode import EpisodeReplay

        now = datetime(2026, 12, 22, 3, 0, 0)  # floor=72
        prepare = "REPEAT_COMBAT_MENU"
        blocked_frames = [
            scene(prepare, "COMBAT_START", stamina=(20, 91), seconds=0.1)
        ] * 3
        with ControlledClock() as clock:
            replay = EpisodeReplay(blocked_frames, clock)
            replay.task.config = config()
            with (
                patch("tasks.dungeon.side_story_push.local_now", return_value=now),
                patch("tasks.dungeon.episode_push.local_now", return_value=now),
            ):
                self.assertEqual(replay.task._push(), "no_stamina")
            self.assertEqual(replay.clicks("COMBAT_START"), [])

        allowed_frames = [
            scene(prepare, "COMBAT_START", stamina=(20, 92), seconds=0.1),
            scene(prepare, "COMBAT_START", stamina=(20, 92), seconds=0.1),
            scene(prepare, "COMBAT_START", stamina=(20, 92), seconds=0.1),
            scene("COMBAT_RESULT_CLEAR", seconds=0.1),
            scene(map_ready=True, seconds=0.1),
        ]
        with ControlledClock() as clock:
            replay = EpisodeReplay(allowed_frames, clock)
            replay.task.config = config()
            with (
                patch("tasks.dungeon.side_story_push.local_now", return_value=now),
                patch("tasks.dungeon.episode_push.local_now", return_value=now),
            ):
                replay.task._push(limit=1)
            self.assertEqual(replay.clicks("COMBAT_START"), [0])

    def test_side_story_watch_is_blocked_at_floor_and_allowed_above(self):
        from tests.support.episode import EpisodeReplay

        now = datetime(2026, 12, 22, 3, 0, 0)  # floor=72
        blocked_frames = [
            scene("SIDE_STORY_WATCH", story_list=True,
                  story_identity=("第2章", "剧情"),
                  story_cost=(20, 91), seconds=0.1)
        ] * 4
        with ControlledClock() as clock:
            replay = EpisodeReplay(blocked_frames, clock)
            replay.task.config = config()
            with (
                patch("tasks.dungeon.side_story_push.local_now", return_value=now),
                patch("tasks.dungeon.episode_push.local_now", return_value=now),
            ):
                self.assertEqual(replay.task._push_side_story(), "no_stamina")
            self.assertEqual(replay.clicks("SIDE_STORY_WATCH"), [])

        # 92 stamina with cost 20 leaves exactly the floor (72): allowed.
        allowed_frames = [
            scene("SIDE_STORY_WATCH", story_list=True,
                  story_identity=("第2章", "剧情"),
                  story_cost=(20, 92), seconds=0.5),
            scene(fixture="20261029-212346-548", seconds=0.5),
            scene(fixture="20261029-212443-661", seconds=0.5),
        ]
        with ControlledClock() as clock:
            replay = EpisodeReplay(allowed_frames, clock)
            replay.task.config = config()
            with (
                patch("tasks.dungeon.side_story_push.local_now", return_value=now),
                patch("tasks.dungeon.episode_push.local_now", return_value=now),
            ):
                self.assertEqual(replay.task._push_side_story(limit=1), "stage_limit")
            self.assertEqual(replay.clicks("SIDE_STORY_WATCH"), [0])


class AutomatonTowerReserveIntegrationTests(unittest.TestCase):
    def _task(self, clock, stamina, *, floor_reading=None, floor_unknown=False, settings=None):
        from tasks.automaton_tower.stamina import FloorStamina
        from tests.support.automaton_tower import PREPARE, TowerReplay, capture

        replay = TowerReplay([capture(PREPARE, 0.1), capture("2026-11-15_00-21-39-738751", 0.1)], clock)
        task = replay.task
        task.config.cross_set("Combat.Combat.StaminaReserveNext0300", True)
        task.config.cross_set("Combat.Combat.StaminaCap", 360)
        task._tower_stamina = lambda: stamina
        if floor_unknown:
            task._floor_stamina = lambda current: None
        elif floor_reading is not None:
            task._floor_stamina = lambda current: floor_reading
        else:
            task._floor_stamina = lambda current: FloorStamina(20, current) if current is not None else None
        task._detect_dead_hero_slots = list
        task.stamina_settings = settings or SimpleNamespace(enabled=False, reserve_leaves=0)
        task.device.image = replay.image
        return replay, task

    def test_tower_battle_start_blocked_at_floor(self):
        now = datetime(2026, 12, 22, 3, 0, 0)  # floor=72
        with ControlledClock() as clock:
            replay, task = self._task(clock, stamina=72)
            with patch(
                "tasks.automaton_tower.automaton_tower.local_now", return_value=now
            ):
                self.assertEqual(task._run_battle(), "stamina")
            self.assertEqual(replay.clicks("AUTOMATON_TOWER_BATTLE_START"), [])

    def test_tower_battle_start_allowed_above_floor(self):
        now = datetime(2026, 12, 22, 3, 0, 0)  # floor=72
        with ControlledClock() as clock:
            replay, task = self._task(clock, stamina=92)
            with patch(
                "tasks.automaton_tower.automaton_tower.local_now", return_value=now
            ):
                self.assertEqual(task._run_battle(), "clear")
            self.assertEqual(replay.clicks("AUTOMATON_TOWER_BATTLE_START"), [0])

    def test_tower_stamina_stop_uses_reserve_deferred_target(self):
        from tests.support.automaton_tower import TowerReplay, capture

        target = datetime(2026, 12, 22, 3, 0, 0)
        with ControlledClock() as clock:
            replay = TowerReplay([capture(None)], clock)
            task = replay.task
            task.config.Scheduler_ServerUpdate = "18:00"
            task.stamina_missing = 25
            task.stamina_reserve_deferred_at = target
            task._schedule_next_run(success=False, stamina_stop=True)
            task.config.task_delay.assert_called_once_with(target=target)

    def test_tower_unknown_floor_cost_fails_closed_when_reserve_enabled(self):
        now = datetime(2026, 12, 22, 3, 0, 0)  # floor=72
        with ControlledClock() as clock:
            replay, task = self._task(
                clock, stamina=92, floor_unknown=True
            )
            with (
                patch(
                    "tasks.automaton_tower.automaton_tower.local_now",
                    return_value=now,
                ),
                patch(
                    "tasks.automaton_tower.automaton_tower.log_stamina_decision"
                ) as log,
            ):
                self.assertEqual(task._run_battle(), "stamina")
            self.assertEqual(replay.clicks("AUTOMATON_TOWER_BATTLE_START"), [])
            self.assertTrue(
                any(
                    call.args[0].reason == "cost_unknown"
                    for call in log.call_args_list
                )
            )
            self.assertEqual(
                task.stamina_reserve_deferred_at,
                datetime(2026, 12, 23, 3, 0, 0),
            )

    def test_tower_missing_stamina_audits_and_defers_to_next_0300(self):
        from tasks.automaton_tower.stamina import FloorStamina

        now = datetime(2026, 12, 22, 3, 0, 0)  # floor=72
        with ControlledClock() as clock:
            replay, task = self._task(
                clock, stamina=6, floor_reading=FloorStamina(25, 6)
            )
            with (
                patch(
                    "tasks.automaton_tower.automaton_tower.local_now",
                    return_value=now,
                ),
                patch(
                    "tasks.automaton_tower.automaton_tower.log_stamina_decision"
                ) as log,
            ):
                self.assertEqual(task._run_battle(), "stamina")
            self.assertEqual(replay.clicks("AUTOMATON_TOWER_BATTLE_START"), [])
            self.assertTrue(log.called)
            self.assertEqual(
                task.stamina_reserve_deferred_at,
                datetime(2026, 12, 23, 3, 0, 0),
            )

    def test_tower_refill_preview_blocks_dialog_when_floor_unreachable(self):
        from tasks.automaton_tower.stamina import FloorStamina

        now = datetime(2026, 12, 22, 2, 50, 0)  # floor=358
        with ControlledClock() as clock:
            replay, task = self._task(
                clock,
                stamina=6,
                floor_reading=FloorStamina(25, 6),
                settings=SimpleNamespace(enabled=True, reserve_leaves=0),
            )
            with patch(
                "tasks.automaton_tower.automaton_tower.local_now",
                return_value=now,
            ):
                self.assertEqual(task._run_battle(), "stamina")
            self.assertEqual(replay.actions, [])
            self.assertEqual(
                task.stamina_reserve_deferred_at,
                datetime(2026, 12, 23, 3, 0, 0),
            )

    def test_tower_refill_floor_refusal_sets_deferred_without_buying(self):
        from tasks.automaton_tower.stamina import FloorStamina
        from tests.support.automaton_tower import TowerReplay, capture

        now = datetime(2026, 12, 22, 2, 50, 0)  # floor=358
        with ControlledClock() as clock:
            replay = TowerReplay([capture("Scrcpy-20261118-214446-585")], clock)
            task = replay.task
            task.config.cross_set("Combat.Combat.StaminaReserveNext0300", True)
            task.config.cross_set("Combat.Combat.StaminaCap", 360)
            task.stamina_settings = SimpleNamespace(enabled=True, reserve_leaves=0)
            with patch(
                "tasks.automaton_tower.automaton_tower.local_now",
                return_value=now,
            ):
                self.assertFalse(task._refill_stamina(FloorStamina(25, 6)))
            self.assertEqual(replay.actions, [])
            self.assertEqual(
                task.stamina_reserve_deferred_at,
                datetime(2026, 12, 23, 3, 0, 0),
            )


class AuditR1StaminaTypeTzRegressionTests(unittest.TestCase):
    def test_float_cost_inf_cap_and_naive_observed_at_fail_closed(self) -> None:
        from tasks.base import stamina_reserve as reserve

        now = datetime(2026, 12, 22, 20, 20, 0)  # floor=280
        self.assertFalse(evaluate_stamina_spend(300, 20.9, config(), now).allowed)
        self.assertEqual(
            evaluate_stamina_spend(300, 20.9, config(), now).reason, "cost_invalid"
        )
        self.assertTrue(evaluate_stamina_spend(300, 20, config(), now).allowed)
        self.assertFalse(evaluate_stamina_spend(300, float("inf"), config(), now).allowed)
        self.assertFalse(evaluate_stamina_spend(float("inf"), 20, config(), now).allowed)
        self.assertEqual(reserve._normalize_cap(float("inf")), DEFAULT_STAMINA_CAP)
        self.assertEqual(
            compute_stamina_reserve_floor(now, cap=float("inf")),
            compute_stamina_reserve_floor(now, cap=DEFAULT_STAMINA_CAP),
        )

        target = next_stamina_spendable_time(
            360,
            20,
            config(),
            now=None,
            observed_at=datetime(2026, 12, 22, 20, 0, 0),
            capacity=360,
        )
        self.assertIsNotNone(target)
        assert target is not None
        self.assertIsNone(target.tzinfo)
        self.assertTrue(evaluate_stamina_spend(360, 20, config(), target).allowed)

        for dead_name in (
            "stamina_reserve_required",
            "stamina_spendable",
        ):
            self.assertFalse(hasattr(reserve, dead_name))


if __name__ == "__main__":
    unittest.main()

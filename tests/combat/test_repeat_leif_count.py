"""Step-aware Leif budgets and screenshot replay for Dimensional Hunt."""

import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

import numpy as np

from module.config import server
from module.exception import RequestHumanTakeover

server.set_lang("global_cn")

from tasks.dungeon.dungeon import Combat
from tasks.dungeon.repeat import (
    calculate_server_repeat_leif_count,
    plan_server_repeat_counter_action,
)
from tests.support.hunt import HuntReplay, hunt_image
from tests.support.interaction import InteractionReplay, scene
from tests.support.offline import ControlledClock
from tests.support.resources import ResourceConfig

MINIMUM = "20261004-224702-554"
INCREASED = "20261004-224705-176"


class RepeatLeifTests(unittest.TestCase):
    def setUp(self):
        server.set_lang("global_cn")
        self.clock = ControlledClock()
        self.clock.__enter__()
        self.addCleanup(self.clock.__exit__, None, None, None)

    def replay(self, frames=None, **config):
        if frames is None:
            frames = [np.zeros((720, 1280, 3), dtype=np.uint8)]
        replay = HuntReplay(Combat, frames, self.clock)
        replay.task.config.Combat_HuntBoss = "Ogre"
        for key, value in config.items():
            setattr(replay.task.config, key, value)
        return replay

    def test_supplied_counters_and_spectral_core_resource_are_read_correctly(self):
        for fixture, expected in ((MINIMUM, 2), (INCREASED, 4)):
            with self.subTest(fixture=fixture):
                task = self.replay([hunt_image(fixture)]).task
                self.assertEqual(task._ocr_repeat_leif_counter(), (expected, 50))
                resources = task._ocr_server_repeat_resources()
                self.assertEqual(set(resources), {"spectral_core", "leif"})
                self.assertEqual(resources["spectral_core"].value, 4)
                self.assertEqual(resources["leif"].value, 58)

    def test_dimensional_increase_clicks_once_then_confirms_four(self):
        replay = self.replay([hunt_image(MINIMUM), hunt_image(INCREASED)])
        self.assertFalse(replay.task._ensure_repeat_leif_count(4))
        self.assertEqual([(a[1], a[3]) for a in replay.actions], [("REPEAT_COMBAT_TIMES_PLUS", 1)])
        self.assertFalse(hasattr(replay.task, "_repeat_combat_prepared_leif_count"))
        replay.screenshot()
        self.assertTrue(replay.task._ensure_repeat_leif_count(4))
        self.assertEqual(replay.task._repeat_combat_prepared_leif_count, 4)
        self.assertEqual(len(replay.actions), 1)

    def test_default_and_odd_dimensional_budgets_use_reachable_even_counts(self):
        task = self.replay().task
        self.assertEqual(task._repeat_combat_leif_count(), 2)
        for configured, expected in (
            (1, 2),
            (2, 2),
            (3, 2),
            (5, 4),
            (49, 48),
            (50, 50),
            (74, 74),
            (75, 74),
            (99, 98),
            (100, 100),
            (150, 100),
        ):
            with self.subTest(configured=configured):
                task.config.Combat_RepeatCombatLeifCount = configured
                self.assertEqual(task._repeat_combat_leif_count(), expected)

    def test_normal_budget_and_stamina_calculation_keep_50_leif_cap(self):
        task = self.replay(
            Combat_Domain="Hunt",
            Combat_HuntBoss="Wyvern",
            Combat_HuntGrade="Hell",
            Combat_RepeatCombatLeifCount=99,
        ).task
        self.assertEqual(task._repeat_combat_leif_count(), 50)
        task.config.Combat_Domain = "SpiritAltar"
        self.assertEqual(task._repeat_combat_leif_count(), 50)
        # The owned-stamina budget helper is uncapped by default; the selected
        # pet's counter maximum clamps the batch later. An explicit maximum is
        # still supported for callers that pass a known cap.
        self.assertEqual(calculate_server_repeat_leif_count(8000), 100)
        self.assertEqual(calculate_server_repeat_leif_count(8000, maximum=50), 50)

    def test_two_leif_step_applies_to_all_dimensional_hunts_only(self):
        task = self.replay().task
        task.config.Combat_RepeatCombatLeifCount = 5
        task.config.Combat_HuntGrade = "Dimensional"
        for boss in ("Wyvern", "Golem", "Banshee", "Azimanak", "Caides", "Ogre"):
            with self.subTest(boss=boss):
                task.config.Combat_HuntBoss = boss
                self.assertEqual(task._repeat_combat_leif_count(), 4)
        task.config.Combat_HuntBoss = "Wyvern"
        task.config.Combat_HuntGrade = "Hell"
        self.assertEqual(task._repeat_combat_leif_count(), 5)
        task.config.Combat_Domain = "SpiritAltar"
        self.assertEqual(task._repeat_combat_leif_count(), 5)

    def test_odd_request_at_minimum_confirms_two_without_clicking(self):
        replay = self.replay([hunt_image(MINIMUM)])
        for request in (1, 2, 3):
            with self.subTest(request=request):
                self.assertTrue(replay.task._ensure_repeat_leif_count(request))
                self.assertEqual(replay.task._repeat_combat_prepared_leif_count, 2)
        self.assertEqual(replay.actions, [])

    def test_decrease_clicks_once_and_retries_only_after_interval(self):
        replay = self.replay([hunt_image(INCREASED)] * 3 + [hunt_image(MINIMUM)])
        self.assertFalse(replay.task._ensure_repeat_leif_count(2))
        replay.screenshot()
        self.assertFalse(replay.task._ensure_repeat_leif_count(2))
        self.assertEqual(len(replay.actions), 1)
        replay.screenshot()
        self.assertFalse(replay.task._ensure_repeat_leif_count(2))
        replay.screenshot()
        self.assertTrue(replay.task._ensure_repeat_leif_count(2))
        self.assertEqual([(a[0], a[1], a[3]) for a in replay.actions], [
            (0, "REPEAT_COMBAT_TIMES_MINUS", 1),
            (2, "REPEAT_COMBAT_TIMES_MINUS", 1),
        ])

    def test_shortcut_costs_use_clicks_rather_than_leif_difference(self):
        for current, target, expected in ((24, 14, "adjust"), (50, 6, "minimum"), (2, 46, "maximum")):
            with self.subTest(current=current, target=target):
                self.assertEqual(plan_server_repeat_counter_action(current, target, 50, step=2), expected)

    def test_invalid_or_unreachable_counter_never_clicks(self):
        for counter in (
            (0, 50),
            (0, 74),
            (1, 50),
            (1, 74),
            (3, 50),
            (23, 74),
            (52, 50),
            (76, 74),
            (2, 1),
            (2, 0),
            (2, 201),
            (2, 500),
            (2, 999),
        ):
            with self.subTest(mode="Dimensional", counter=counter):
                replay = self.replay([hunt_image(MINIMUM)])
                with patch.object(replay.task, "_ocr_repeat_leif_counter", return_value=counter):
                    self.assertFalse(replay.task._ensure_repeat_leif_count(24))
                self.assertEqual(replay.actions, [])

        for counter in ((0, 50), (51, 50), (1, 101), (1, 500)):
            with self.subTest(mode="Normal", counter=counter):
                replay = self.replay(
                    [hunt_image(MINIMUM)],
                    Combat_HuntBoss="Wyvern",
                    Combat_HuntGrade="Hell",
                )
                with patch.object(replay.task, "_ocr_repeat_leif_counter", return_value=counter):
                    self.assertFalse(replay.task._ensure_repeat_leif_count(10))
                self.assertEqual(replay.actions, [])

    def test_dimensional_high_cap_2_of_74_adjusts_to_24_and_confirms(self):
        replay = self.replay(
            [hunt_image(MINIMUM), hunt_image(MINIMUM)],
            Combat_HuntBoss="Azimanak",
            Combat_HuntGrade="Dimensional",
            Combat_RepeatCombatLeifCount=24,
        )
        self.assertEqual(replay.task._repeat_combat_leif_count(), 24)
        with patch.object(
            replay.task,
            "_ocr_repeat_leif_counter",
            side_effect=[(2, 74), (24, 74)],
        ):
            self.assertFalse(replay.task._ensure_repeat_leif_count(24))
            self.assertEqual(
                [(a[1], a[3]) for a in replay.actions],
                [("REPEAT_COMBAT_TIMES_PLUS", 11)],
            )
            replay.screenshot()
            self.assertTrue(replay.task._ensure_repeat_leif_count(24))
            self.assertEqual(replay.task._repeat_combat_prepared_leif_count, 24)
        self.assertEqual(len(replay.actions), 1)

    def test_dimensional_high_cap_uses_max_shortcut_and_clamps_high_targets(self):
        replay = self.replay(
            [hunt_image(MINIMUM), hunt_image(MINIMUM)],
            Combat_HuntBoss="Azimanak",
            Combat_HuntGrade="Dimensional",
        )
        with patch.object(
            replay.task,
            "_ocr_repeat_leif_counter",
            side_effect=[(2, 74), (74, 74)],
        ):
            self.assertFalse(replay.task._ensure_repeat_leif_count(80))
            self.assertEqual(
                [a[1] for a in replay.actions],
                ["REPEAT_COMBAT_TIMES_MAX"],
            )
            replay.screenshot()
            self.assertTrue(replay.task._ensure_repeat_leif_count(80))
            self.assertEqual(replay.task._repeat_combat_prepared_leif_count, 74)

        for counter, requested, expected in (
            ((24, 100), 24, 24),
            ((74, 75), 76, 74),
            ((100, 100), 100, 100),
            ((100, 200), 100, 100),
        ):
            with self.subTest(counter=counter, requested=requested):
                check = self.replay(
                    Combat_HuntBoss="Azimanak",
                    Combat_HuntGrade="Dimensional",
                )
                with patch.object(check.task, "_ocr_repeat_leif_counter", return_value=counter):
                    self.assertTrue(check.task._ensure_repeat_leif_count(requested))
                self.assertEqual(check.task._repeat_combat_prepared_leif_count, expected)
                self.assertEqual(check.actions, [])

    def test_normal_high_cap_counter_accepts_up_to_100(self):
        replay = self.replay(
            [hunt_image(MINIMUM)],
            Combat_HuntBoss="Wyvern",
            Combat_HuntGrade="Hell",
        )
        with patch.object(replay.task, "_ocr_repeat_leif_counter", return_value=(1, 74)):
            self.assertFalse(replay.task._ensure_repeat_leif_count(10))
        self.assertEqual(
            [(a[1], a[3]) for a in replay.actions],
            [("REPEAT_COMBAT_TIMES_PLUS", 9)],
        )

    def test_pet_limit_comes_from_the_counter_on_each_frame(self):
        replay = self.replay([hunt_image(MINIMUM)], Combat_HuntBoss='Wyvern', Combat_HuntGrade='Hell')
        with patch.object(replay.task, '_ocr_repeat_leif_counter', side_effect=[(1, 100), (4, 100)]):
            self.assertFalse(replay.task._ensure_repeat_leif_count(4))
            self.assertEqual([(a[1], a[3]) for a in replay.actions], [('REPEAT_COMBAT_TIMES_PLUS', 3)])
            self.assertTrue(replay.task._ensure_repeat_leif_count(4))
            self.assertEqual(replay.task._repeat_combat_prepared_leif_count, 4)

    def test_budget_over_fifty_clamps_only_to_the_selected_pet(self):
        task = self.replay(Combat_HuntBoss='Wyvern', Combat_HuntGrade='Hell',
                           Combat_BurnoutMode='Burnout').task
        request = task._server_repeat_target_leif_count(6400)
        self.assertEqual(request, 80)
        for maximum in (25, 50, 75, 100):
            expected = min(maximum, request)
            with patch.object(task, '_ocr_repeat_leif_counter', return_value=(expected, maximum)):
                self.assertTrue(task._ensure_repeat_leif_count(request))
                self.assertEqual(task._repeat_combat_prepared_leif_count, expected)

    def test_game_cap_rounds_down_before_confirming_target(self):
        replay = self.replay()
        with patch.object(replay.task, "_ocr_repeat_leif_counter", return_value=(48, 49)):
            self.assertTrue(replay.task._ensure_repeat_leif_count(50))
        self.assertEqual(replay.task._repeat_combat_prepared_leif_count, 48)
        self.assertEqual(replay.actions, [])

    def test_dimensional_ignores_stamina_burnout_budget_and_reservation(self):
        task = self.replay(Combat_BurnoutMode="Burnout", Combat_RepeatCombatLeifCount=5).task
        self.assertEqual(task._server_repeat_target_leif_count(544), 4)
        self.assertEqual(task._server_repeat_stamina_budget(544, 4, True), (0, 544))
        task.config.Combat_HuntBoss = "Wyvern"
        task.config.Combat_HuntGrade = "Hell"
        self.assertEqual(task._server_repeat_target_leif_count(544), 6)
        self.assertEqual(task._server_repeat_stamina_budget(544, 6, True), (480, 64))

    def test_normal_combat_still_increments_one_leif_per_click(self):
        replay = self.replay([hunt_image(MINIMUM)], Combat_HuntBoss="Wyvern")
        self.assertFalse(replay.task._ensure_repeat_leif_count(4))
        self.assertEqual([(a[1], a[3]) for a in replay.actions], [("REPEAT_COMBAT_TIMES_PLUS", 2)])

    def test_repeat_start_stops_on_equipment_inventory_full(self):
        ready = hunt_image("gear-start-available")
        blocked = hunt_image("equipment-inventory-full")
        for ready_frames in (0, 3):
            with self.subTest(ready_frames=ready_frames):
                replay = HuntReplay(Combat, [ready] * ready_frames + [blocked], self.clock)
                replay.task.config = ResourceConfig()
                replay.task.handle_ui_recovery = lambda: False
                replay.task._repeat_combat_prepare_token = object()

                with self.assertRaises(RequestHumanTakeover):
                    replay.task._run_repeat_combat()

                self.assertEqual(replay.index, ready_frames)
                expected = [(0, "REPEAT_START")] if ready_frames else []
                self.assertEqual([(frame, name) for frame, name, _ in replay.actions], expected)

    def test_dimensional_repeat_start_exempt_from_energy_floor(self):
        now = datetime(2026, 12, 22, 3, 0, 0)  # floor=72
        task = self.replay(
            Combat_BurnoutMode="Daily", Combat_RepeatCombatLeifCount=5
        ).task
        task.config.Combat_StaminaReserveNext0300 = True
        task.config.Combat_StaminaCap = 360
        task._combat_stamina_raw = 0
        task._repeat_combat_prepared_leif_count = 2
        task._repeat_combat_prepared_prioritize_stamina = True
        with patch("tasks.dungeon.burnout.local_now", return_value=now):
            self.assertEqual(task._repeat_combat_stamina_cost(), 0)
            self.assertTrue(task._authorize_repeat_combat_start())

        # Regular Hunt is still blocked when closing stamina would breach floor.
        task.config.Combat_HuntBoss = "Wyvern"
        task.config.Combat_HuntGrade = "Hell"
        task._repeat_combat_prepared_prioritize_stamina = True
        with patch("tasks.dungeon.burnout.local_now", return_value=now):
            self.assertEqual(task._repeat_combat_stamina_cost(), 160)
            self.assertFalse(task._authorize_repeat_combat_start())
            self.assertTrue(task._combat_stamina_deferred)

    def test_zero_and_negative_leif_budget_forbid_consumption_without_clamping_to_one(self):
        from tasks.dungeon import prepare as prepare_mod

        for domain, boss, grade in (
            ("Hunt", "Wyvern", "Hell"),
            ("SpiritAltar", "Wyvern", "Hell"),
            ("Hunt", "Ogre", "Dimensional"),
        ):
            for configured in (0, -1, -5, "0", "-3"):
                with self.subTest(domain=domain, grade=grade, configured=configured):
                    task = self.replay(
                        Combat_Domain=domain,
                        Combat_HuntBoss=boss,
                        Combat_HuntGrade=grade,
                        Combat_RepeatCombatLeifCount=configured,
                    ).task
                    with patch.object(prepare_mod.logger, "warning") as warn:
                        self.assertEqual(task._repeat_combat_leif_count(), 0)
                        self.assertEqual(task._server_repeat_target_leif_count(0), 0)
                        self.assertEqual(task._server_repeat_target_leif_count(40), 0)
                        self.assertEqual(task._server_repeat_target_leif_count(79), 0)
                        self.assertEqual(task._server_repeat_target_leif_count(400), 0)
                    if int(configured) == 0:
                        warn.assert_not_called()
                    else:
                        self.assertTrue(
                            any("clamp to 0" in str(call.args[0]) for call in warn.call_args_list),
                            warn.call_args_list,
                        )
                        self.assertFalse(
                            any("clamp to 1" in str(call.args[0]) for call in warn.call_args_list),
                            warn.call_args_list,
                        )

        # FastCombatCount keeps its minimum of 1 (unrelated to 0-Leif disable).
        fast_task = self.replay(Combat_FastCombatCount=0).task
        self.assertEqual(fast_task._combat_fast_count(), 1)

    def test_non_positive_requested_leif_count_is_rejected_with_zero_clicks(self):
        for requested in (0, -1, -4):
            with self.subTest(requested=requested):
                replay = self.replay([hunt_image(MINIMUM)])
                self.assertFalse(replay.task._ensure_repeat_leif_count(requested))
                self.assertEqual(replay.actions, [])
                self.assertFalse(hasattr(replay.task, "_repeat_combat_prepared_leif_count"))

    def test_zero_leif_budget_in_combat_run_never_buys_leif_when_stamina_low(self):
        from unittest.mock import Mock

        from tasks.dungeon import dungeon as dungeon_mod

        for configured in (0, -5):
            for stamina, fast_enabled in ((0, False), (40, False), (79, False), (10, True)):
                with self.subTest(configured=configured, stamina=stamina, fast_enabled=fast_enabled):
                    task = self.replay().task
                    task.config = ResourceConfig()
                    task.config.Combat_Domain = "Hunt"
                    task.config.Combat_HuntBoss = "Wyvern"
                    task.config.Combat_HuntGrade = "Hell"
                    task.config.Combat_BurnoutMode = "Daily"
                    task.config.Combat_FastCombat = fast_enabled
                    task.config.Combat_RepeatCombatLeifCount = configured
                    task.config.Combat_StaminaReserveNext0300 = True
                    task.config.Combat_StaminaCap = 360
                    task.config.task_delay = Mock()
                    task.config.task_call = Mock()
                    task.device.app_is_running = lambda: True
                    task._prepare_background_repeat_check_context = Mock()
                    task._adopt_existing_background_repeat_combat = Mock()
                    task._combat_runtime_active = lambda: False
                    task._urgent_tasks_enabled = lambda: False
                    task._is_in_dungeon_context = lambda: True
                    task._dungeon_navigate = Mock(return_value=True)
                    task._update_prepare_resource_snapshot = Mock(
                        return_value={
                            "stamina": type("V", (), {"value": stamina})(),
                            "leif": type("V", (), {"value": 1375})(),
                        }
                    )
                    task._prepare_repeat_combat = Mock(side_effect=AssertionError("must not prepare repeat with 0 leifs"))
                    task._run_repeat_combat = Mock(side_effect=AssertionError("must not start repeat with 0 leifs"))
                    task._prepare_fast_combat = Mock(return_value=("no_stamina", 0))
                    task._leave_to_main = Mock(return_value=True)
                    task._combat_runtime_clear = Mock()
                    task._combat_delay_after_settled = Mock()

                    with patch.object(dungeon_mod.logger, "info") as info_log:
                        self.assertTrue(task.run())
                    task._prepare_repeat_combat.assert_not_called()
                    task._run_repeat_combat.assert_not_called()
                    self.assertTrue(
                        any(
                            f"RepeatCombatLeifCount={configured} (<= 0)" in str(call.args[0])
                            for call in info_log.call_args_list
                        ),
                        info_log.call_args_list,
                    )
                    if not fast_enabled:
                        self.assertFalse(task._combat_stamina_deferred)


class RepeatPreparationTests(unittest.TestCase):
    """Synthetic tab/configuration observations retain production click timers."""

    def setUp(self):
        server.set_lang("global_cn")
        self.clock = ControlledClock()
        self.clock.__enter__()
        self.addCleanup(self.clock.__exit__, None, None, None)

    @staticmethod
    def battle(*, priority=True, current=2, duration=600, seconds=0.2):
        return scene(
            "REPEAT_COMBAT_MENU_CHECK", "TAB_AUTO_BATTLE_SETTINGS_CHECK",
            "TAB_AUTO_GEAR_SORT_SETTINGS", "REPEAT_COMBAT_TIMES_PLUS",
            "PRIORITIZE_OWNED_STAMINA_ON" if priority else "PRIORITIZE_OWNED_STAMINA_OFF",
            current=current, duration=duration, seconds=seconds,
        )

    @staticmethod
    def gear(*, mode="Extract", selected=True, otherworld=False, seconds=0.2):
        name = "EXTRACT" if mode == "Extract" else "SELL"
        selection = "SELECTED" if selected else "UNSELECTED"
        return scene(
            "REPEAT_COMBAT_MENU_CHECK", "TAB_AUTO_GEAR_SORT_SETTINGS_CHECK",
            "TAB_AUTO_BATTLE_SETTINGS", "REPEAT_START",
            f"GEAR_{name}_{selection}", "HERO_SPEED_FILTER_ON",
            "LEGENDARY_SPEED_FILTER_ON", "FLAT_MAIN_STAT_EXCEPT_SPEED_ON",
            "EXCLUDE_OTHERWORLD_LEGENDARY_ON" if otherworld else "EXCLUDE_OTHERWORLD_LEGENDARY_OFF",
            seconds=seconds,
        )

    def frames(self, *, mode="Extract", duration_frames=None, initial_gear=False):
        if duration_frames is None:
            duration_frames = [self.battle()]
        return (
            [self.gear(mode=mode)] if initial_gear else
            [scene("REPEAT_COMBAT_MENU", seconds=0.2)]
        ) + [
            self.battle(priority=False), self.battle(priority=False),
            self.battle(current=1), self.battle(current=1), self.battle(),
            *duration_frames,
            self.gear(mode=mode, selected=False), self.gear(mode=mode, selected=False),
            *[self.gear(mode=mode)] * 8,
            self.gear(mode=mode, otherworld=True),
            self.gear(mode=mode, otherworld=True),
            self.gear(mode=mode, otherworld=True, seconds=1.2),
            scene("REPEAT_COMBAT_CHECK", seconds=0.2),
        ]

    def replay(self, frames, *, mode="Extract"):
        replay = InteractionReplay(Combat, frames, self.clock)
        task = replay.task
        task.config = ResourceConfig()
        task.config.Combat_Domain = "Hunt"
        task.config.Combat_HuntGrade = "Hell"
        task.config.Combat_BurnoutMode = "None"
        task.config.Combat_RepeatCombatLeifCount = 2
        task.config.Combat_RepeatCombatGearMode = mode
        task.config.Combat_RepeatCombatExcludeOtherworldLegendary = True
        task.match_color = replay.appear
        task._handle_repeat_count_overlay_additional = lambda: False
        task._raise_if_package_full = lambda: None
        task._handle_dungeon_network_error = lambda **kwargs: False
        task.handle_ui_recovery = lambda: False
        task._ocr_repeat_leif_counter = lambda: (replay.frame.get("current", 0), 50)
        replay.duration_reads = []

        def read_duration():
            self.assertTrue(task._is_repeat_battle_tab())
            self.assertEqual(replay.frame["current"], 2)
            self.assertIn("PRIORITIZE_OWNED_STAMINA_ON", replay.frame["buttons"])
            self.assertEqual(replay.clicks("TAB_AUTO_GEAR_SORT_SETTINGS"), [])
            replay.duration_reads.append(replay.index)
            return timedelta(seconds=replay.frame["duration"])

        def ready_slider(key, target, ocr_button, scan_state):
            # Slider recognition is supplied explicitly; this replay exercises
            # the production tab loop, toggles, counters and action intervals.
            self.assertTrue(task._is_repeat_gear_tab())
            return True

        def multi_click(button, n, **kwargs):
            self.assertEqual(n, 1)
            replay.click(button)

        task._ocr_repeat_remaining_duration = read_duration
        task._ensure_repeat_slider = ready_slider
        replay.multi_click = multi_click
        return replay

    def assert_prepared_and_started(self, replay, duration, *, battle_clicks=0):
        task = replay.task
        self.assertTrue(task._prepare_repeat_combat())
        prepared_frame = replay.index
        self.assertTrue(task._is_repeat_gear_tab())
        self.assertIn("EXCLUDE_OTHERWORLD_LEGENDARY_ON", replay.frame["buttons"])
        self.assertEqual(task._repeat_combat_prepared_leif_count, 2)
        self.assertEqual(task._repeat_combat_estimated_duration, timedelta(seconds=duration))
        self.assertEqual(replay.clicks("REPEAT_START"), [])
        self.assertEqual(len(replay.clicks("TAB_AUTO_BATTLE_SETTINGS")), battle_clicks)
        self.assertEqual(replay.duration_reads[-1], replay.clicks("TAB_AUTO_GEAR_SORT_SETTINGS")[0])
        self.assertTrue(task._run_repeat_combat())
        self.assertEqual(replay.clicks("REPEAT_START")[0], prepared_frame)
        replay.assert_retried(self, "REPEAT_START", task.COMBAT_START_INTERVAL_SECONDS)
        self.assertEqual(replay.index, len(replay.frames) - 1)
        self.assertEqual(len(replay.clicks("TAB_AUTO_BATTLE_SETTINGS")), battle_clicks)
        if duration:
            self.assertIsNotNone(task._repeat_combat_expected_finish_at)
        else:
            self.assertIsNone(task._repeat_combat_expected_finish_at)

    def test_read_duration_before_gear_and_start_on_gear_tab_in_both_clients(self):
        for lang in ("cn", "global_cn"):
            for mode in ("Extract", "Sell"):
                with self.subTest(lang=lang, mode=mode):
                    server.set_lang(lang)
                    replay = self.replay(self.frames(mode=mode), mode=mode)
                    self.assert_prepared_and_started(replay, 600)
                    self.assertEqual(replay.duration_reads, [6])
                    self.assertEqual(replay.clicks("TAB_AUTO_GEAR_SORT_SETTINGS"), [6])
                    self.assertEqual(replay.clicks("PRIORITIZE_OWNED_STAMINA_OFF"), [2])
                    self.assertEqual(replay.clicks("REPEAT_COMBAT_TIMES_PLUS"), [4])
                    clicks = replay.clicks("EXCLUDE_OTHERWORLD_LEGENDARY_OFF")
                    self.assertEqual(len(clicks), 1)
                    self.assertLess(clicks[0], replay.clicks("REPEAT_START")[0])

    def test_duration_retries_on_battle_tab_then_switches_immediately_when_read(self):
        durations = [self.battle(duration=0)] * 3 + [self.battle(duration=120)]
        replay = self.replay(self.frames(duration_frames=durations))
        self.assert_prepared_and_started(replay, 120)
        self.assertEqual(replay.duration_reads, [6, 7, 8, 9])
        self.assertEqual(replay.clicks("TAB_AUTO_GEAR_SORT_SETTINGS"), [9])

    def test_unreadable_duration_keeps_short_polling_and_starts_from_gear(self):
        # The production dual timer needs both >3 seconds and >8 checks;
        # eight unreadable observations must not pretend the timeout fired.
        durations = [self.battle(duration=0, seconds=0.5)] * 9
        replay = self.replay(self.frames(duration_frames=durations))
        self.assert_prepared_and_started(replay, 0)
        self.assertEqual(replay.duration_reads, list(range(6, 15)))
        self.assertEqual(replay.clicks("TAB_AUTO_GEAR_SORT_SETTINGS"), [14])

    def test_entry_on_gear_tab_returns_to_battle_only_before_preparation(self):
        replay = self.replay(self.frames(initial_gear=True))
        self.assert_prepared_and_started(replay, 600, battle_clicks=1)
        self.assertEqual(replay.clicks("TAB_AUTO_BATTLE_SETTINGS"), [0])

    def test_dropped_gear_tab_click_retries_without_reading_duration_again(self):
        durations = [self.battle()] * 7
        replay = self.replay(self.frames(duration_frames=durations))
        self.assert_prepared_and_started(replay, 600)
        self.assertEqual(replay.duration_reads, [6])
        replay.assert_retried(self, "TAB_AUTO_GEAR_SORT_SETTINGS", 1)

    def test_grayed_prioritize_stamina_off_stops_after_bounded_clicks_and_proceeds(self):
        frames = [
            scene("REPEAT_COMBAT_MENU", seconds=0.2),
            # Grayed-out PRIORITIZE_OWNED_STAMINA_OFF never switches to ON.
            *[self.battle(priority=False, current=2, seconds=0.5) for _ in range(12)],
            *[self.gear(mode="Extract", selected=True, otherworld=True, seconds=0.2) for _ in range(10)],
        ]
        replay = self.replay(frames)
        # Duration callback in self.replay asserts PRIORITIZE_OWNED_STAMINA_ON;
        # override to verify we still read duration on the battle tab after bounded skip.
        replay.task._ocr_repeat_remaining_duration = lambda: timedelta(seconds=600)
        self.assertTrue(replay.task._prepare_repeat_combat())
        self.assertEqual(
            len(replay.clicks("PRIORITIZE_OWNED_STAMINA_OFF")),
            replay.task.REPEAT_STAMINA_TOGGLE_MAX_CLICKS,
        )
        replay.assert_retried(self, "PRIORITIZE_OWNED_STAMINA_OFF", 1)
        self.assertEqual(replay.task._repeat_combat_prepared_leif_count, 2)

    def test_grayed_prioritize_stamina_off_fails_closed_for_strict_or_zero_leif(self):
        frames = [
            scene("REPEAT_COMBAT_MENU", seconds=0.2),
            # Grayed-out PRIORITIZE_OWNED_STAMINA_OFF never switches to ON.
            *[self.battle(priority=False, current=1, seconds=0.5) for _ in range(12)],
            *[self.gear(mode="Extract", selected=True, otherworld=True, seconds=0.2) for _ in range(10)],
        ]
        # 1) Explicit prioritize_stamina=True (e.g. owned-stamina-only extra batch): Fail-Closed.
        # 2) Configured RepeatCombatLeifCount<=0 even with explicit leif_count=1: Fail-Closed.
        for configured, prioritize in ((2, True), (0, True), (-2, True), (0, None)):
            with self.subTest(configured=configured, prioritize=prioritize):
                replay = self.replay(frames)
                replay.task.config.Combat_RepeatCombatLeifCount = configured
                replay.task.config.Combat_RepeatCombatPrioritizeStamina = True
                replay.task._ocr_repeat_remaining_duration = lambda: timedelta(seconds=600)
                self.assertFalse(
                    replay.task._prepare_repeat_combat(
                        leif_count=1, prioritize_stamina=prioritize
                    )
                )
                self.assertEqual(
                    len(replay.clicks("PRIORITIZE_OWNED_STAMINA_OFF")),
                    replay.task.REPEAT_STAMINA_TOGGLE_MAX_CLICKS,
                )
                self.assertEqual(replay.task._repeat_combat_prepared_leif_count, 0)
                self.assertEqual(replay.clicks("TAB_AUTO_GEAR_SORT_SETTINGS"), [])

        # 3) Configured RepeatCombatLeifCount<=0 with prioritize_stamina=False: immediate zero-click refusal.
        replay = self.replay(frames)
        replay.task.config.Combat_RepeatCombatLeifCount = 0
        self.assertFalse(
            replay.task._prepare_repeat_combat(leif_count=1, prioritize_stamina=False)
        )
        self.assertEqual(replay.actions, [])
        self.assertEqual(replay.task._repeat_combat_prepared_leif_count, 0)

    def test_zero_leif_count_refuses_prepare_without_clicking_or_buying_leifs(self):
        frames = [
            scene("REPEAT_COMBAT_MENU", seconds=0.2),
            *[self.battle(priority=False, current=1, seconds=0.2) for _ in range(5)],
            *[self.gear(mode="Extract", selected=True, otherworld=True, seconds=0.2) for _ in range(10)],
        ]
        for leif_arg, configured in ((0, 2), (-2, 2), (None, 0)):
            with self.subTest(leif_arg=leif_arg, configured=configured):
                replay = self.replay(frames)
                replay.task.config.Combat_RepeatCombatLeifCount = configured
                replay.task._ocr_repeat_remaining_duration = lambda: timedelta(seconds=600)
                self.assertFalse(replay.task._prepare_repeat_combat(leif_count=leif_arg))
                self.assertEqual(replay.actions, [])
                self.assertEqual(replay.task._repeat_combat_prepared_leif_count, 0)

    def test_prepared_prioritize_stamina_is_persisted_for_gate_cost(self):
        now = datetime(2026, 12, 22, 3, 0, 0)  # floor=72
        replay = self.replay(self.frames(mode="Extract"))
        task = replay.task
        task.config.Combat_RepeatCombatPrioritizeStamina = False
        task.config.cross_set("Combat.Combat.StaminaReserveNext0300", True)
        task.config.cross_set("Combat.Combat.StaminaCap", 360)
        self.assertTrue(task._prepare_repeat_combat(prioritize_stamina=True))
        self.assertTrue(task._repeat_combat_prepared_prioritize_stamina)
        self.assertEqual(task._repeat_combat_stamina_cost(), 2 * 80)
        # Config says leaf-first, but the prepared batch really uses owned stamina.
        task._combat_stamina_raw = 92
        with patch("tasks.dungeon.burnout.local_now", return_value=now):
            self.assertFalse(task._authorize_repeat_combat_start())

        # Config says owned-first, but the prepared batch is leaf-funded: cost 0
        # still requires current > floor and is allowed at 92 > 72.
        task.config.Combat_RepeatCombatPrioritizeStamina = True
        task._repeat_combat_prepared_prioritize_stamina = False
        task._combat_stamina_deferred = False
        task._combat_stamina_raw = 92
        self.assertEqual(task._repeat_combat_stamina_cost(), 0)
        with patch("tasks.dungeon.burnout.local_now", return_value=now):
            self.assertTrue(task._authorize_repeat_combat_start())

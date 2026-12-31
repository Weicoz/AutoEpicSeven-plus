"""Offline coverage for the 2026-12-30 dual currency slider repeat popup."""

import unittest
from datetime import timedelta
from unittest.mock import patch

from module.config import server

server.set_lang("global_cn")

from tasks.dungeon.dungeon import Combat
from tests.support.hunt import MANIFEST, HuntReplay, hunt_image
from tests.support.interaction import InteractionReplay, scene
from tests.support.offline import ControlledClock, fixture_image
from tests.support.resources import ResourceConfig

NEW_DUAL_SLIDER = "20261231-134000-001"
OLD_MINIMUM = "20261004-224702-554"
OLD_INCREASED = "20261004-224705-176"
FAILED = "failed"
PENDING = "pending"
READY = "ready"


class DualSliderRecognitionTests(unittest.TestCase):
    def setUp(self):
        server.set_lang("global_cn")
        self.clock = ControlledClock()
        self.clock.__enter__()
        self.addCleanup(self.clock.__exit__, None, None, None)

    def replay(self, frames, **config):
        replay = HuntReplay(Combat, frames, self.clock)
        replay.task.config.Combat_HuntBoss = "Wyvern"
        replay.task.config.Combat_HuntGrade = "Hell"
        for key, value in config.items():
            setattr(replay.task.config, key, value)
        return replay

    def test_new_dual_slider_screenshot_detects_layout_and_reads_zero_values(self):
        task = self.replay(
            [fixture_image(MANIFEST, NEW_DUAL_SLIDER)]
        ).task
        self.assertTrue(task._is_repeat_dual_slider_layout())
        self.assertTrue(task._repeat_dual_slider_icons_confirmed())
        self.assertEqual(task._ocr_repeat_dual_slider_value("stamina"), 0)
        self.assertEqual(task._ocr_repeat_dual_slider_value("leif"), 0)
        resources = task._ocr_server_repeat_held_currency_row()
        self.assertIsNotNone(resources)
        self.assertEqual(resources["stamina"].value, 199)
        self.assertEqual(resources["leif"].value, 1409)

    def test_legacy_dimensional_screenshots_do_not_trigger_new_layout(self):
        for fixture in (OLD_MINIMUM, OLD_INCREASED):
            with self.subTest(fixture=fixture):
                task = self.replay([hunt_image(fixture)]).task
                self.assertFalse(task._is_repeat_dual_slider_layout())
                self.assertFalse(task._repeat_dual_slider_icons_confirmed())


class DualSliderValueControlTests(unittest.TestCase):
    def setUp(self):
        server.set_lang("global_cn")
        self.clock = ControlledClock()
        self.clock.__enter__()
        self.addCleanup(self.clock.__exit__, None, None, None)
        self.image = fixture_image(MANIFEST, NEW_DUAL_SLIDER)

    def replay(self, frame_count):
        return HuntReplay(Combat, [self.image] * frame_count, self.clock)

    def drive_row(
        self,
        row,
        target,
        values,
        *,
        minus,
        plus,
        zero_required=False,
    ):
        replay = self.replay(len(values) + 1)
        task = replay.task
        state = {}
        actions = []
        with patch.object(
            task, "_ocr_repeat_dual_slider_value", side_effect=values
        ) as ocr:
            for _ in range(len(values)):
                outcome = task._ensure_repeat_dual_slider_value(
                    row,
                    target,
                    minus,
                    plus,
                    state,
                    zero_required=zero_required,
                )
                actions = list(replay.actions)
                if outcome != PENDING:
                    return outcome, actions, ocr.call_count
                replay.screenshot()
        return outcome, actions, ocr.call_count

    def test_stamina_row_observes_step_one_and_batches_remaining_clicks(self):
        from tasks.dungeon.assets.assets_dungeon_repeat_battle import (
            REPEAT_DUAL_STAMINA_MINUS,
            REPEAT_DUAL_STAMINA_PLUS,
        )

        outcome, actions, reads = self.drive_row(
            "stamina",
            160,
            [0, 1, 1, 160],
            minus=REPEAT_DUAL_STAMINA_MINUS,
            plus=REPEAT_DUAL_STAMINA_PLUS,
        )
        self.assertEqual(outcome, READY)
        self.assertEqual(reads, 4)
        self.assertEqual(
            [(a[0], a[1]) for a in actions],
            [(0, "REPEAT_DUAL_STAMINA_PLUS"), (2, "REPEAT_DUAL_STAMINA_PLUS")],
        )
        self.assertEqual(actions[-1][3], 159)

    def test_leaf_row_decrements_nonzero_to_zero_and_confirms_readback(self):
        from tasks.dungeon.assets.assets_dungeon_repeat_battle import (
            REPEAT_DUAL_LEIF_MINUS,
            REPEAT_DUAL_LEIF_PLUS,
        )

        outcome, actions, reads = self.drive_row(
            "leif",
            0,
            [2, 1, 1, 0],
            minus=REPEAT_DUAL_LEIF_MINUS,
            plus=REPEAT_DUAL_LEIF_PLUS,
            zero_required=True,
        )
        self.assertEqual(outcome, READY)
        self.assertEqual(reads, 4)
        self.assertEqual(
            [(a[0], a[1]) for a in actions],
            [(0, "REPEAT_DUAL_LEIF_MINUS"), (2, "REPEAT_DUAL_LEIF_MINUS")],
        )

    def test_leaf_row_stuck_above_zero_fails_closed(self):
        from tasks.dungeon.assets.assets_dungeon_repeat_battle import (
            REPEAT_DUAL_LEIF_MINUS,
            REPEAT_DUAL_LEIF_PLUS,
        )

        outcome, actions, reads = self.drive_row(
            "leif",
            0,
            [3, 3, 3, 3],
            minus=REPEAT_DUAL_LEIF_MINUS,
            plus=REPEAT_DUAL_LEIF_PLUS,
            zero_required=True,
        )
        self.assertEqual(outcome, FAILED)
        self.assertEqual(reads, 4)
        self.assertTrue(actions)
        self.assertTrue(all(a[1] == "REPEAT_DUAL_LEIF_MINUS" for a in actions))

    def test_leaf_row_ocr_failure_fails_closed_without_clicks(self):
        from tasks.dungeon.assets.assets_dungeon_repeat_battle import (
            REPEAT_DUAL_LEIF_MINUS,
            REPEAT_DUAL_LEIF_PLUS,
        )

        outcome, actions, reads = self.drive_row(
            "leif",
            0,
            [None, None, None],
            minus=REPEAT_DUAL_LEIF_MINUS,
            plus=REPEAT_DUAL_LEIF_PLUS,
            zero_required=True,
        )
        self.assertEqual(outcome, FAILED)
        self.assertEqual(reads, 3)
        self.assertEqual(actions, [])


class DualSliderTargetPlanningTests(unittest.TestCase):
    def setUp(self):
        server.set_lang("global_cn")
        self.clock = ControlledClock()
        self.clock.__enter__()
        self.addCleanup(self.clock.__exit__, None, None, None)

    def task(self):
        replay = HuntReplay(
            Combat,
            [fixture_image(MANIFEST, NEW_DUAL_SLIDER)],
            self.clock,
        )
        replay.task.config.Combat_HuntBoss = "Wyvern"
        replay.task.config.Combat_HuntGrade = "Hell"
        return replay.task

    def test_zero_leif_target_never_exceeds_available_stamina(self):
        task = self.task()
        self.assertEqual(
            task._plan_repeat_dual_slider_targets(
                2, True, 2, available_stamina=199
            ),
            (160, 0),
        )
        # 150 available is rounded down to whole 20-stamina Hell runs.
        self.assertEqual(
            task._plan_repeat_dual_slider_targets(
                2, True, 2, available_stamina=150
            ),
            (140, 0),
        )
        self.assertIsNone(
            task._plan_repeat_dual_slider_targets(
                2, True, 2, available_stamina=19
            )
        )
        self.assertIsNone(
            task._plan_repeat_dual_slider_targets(
                0, True, 2, available_stamina=199
            )
        )

    def test_available_stamina_is_derived_from_raw_minus_reserve_floor(self):
        task = self.task()
        task._combat_stamina_raw = 271
        with patch.object(
            task,
            "_combat_stamina_required_reserve",
            return_value=(72, 72, 0),
        ):
            self.assertEqual(
                task._plan_repeat_dual_slider_targets(2, True, 2),
                (160, 0),
            )
            self.assertEqual(
                task._plan_repeat_dual_slider_targets(50, True, 50),
                (180, 0),
            )
        task._combat_stamina_raw = None
        self.assertIsNone(task._plan_repeat_dual_slider_targets(2, True, 2))

    def test_leaf_funded_and_zero_budget_targets_stay_isolated(self):
        task = self.task()
        self.assertEqual(
            task._plan_repeat_dual_slider_targets(2, False, 2),
            (0, 2),
        )
        self.assertEqual(
            task._plan_repeat_dual_slider_targets(
                2, True, 0, available_stamina=199
            ),
            (160, 0),
        )


class DualSliderPreparationTests(unittest.TestCase):
    def setUp(self):
        server.set_lang("global_cn")
        self.clock = ControlledClock()
        self.clock.__enter__()
        self.addCleanup(self.clock.__exit__, None, None, None)

    @staticmethod
    def dual_battle(
        *, stamina=0, leif=0, duration=600, seconds=1.0, readable=True
    ):
        return scene(
            "REPEAT_COMBAT_MENU_CHECK",
            "TAB_AUTO_BATTLE_SETTINGS_CHECK",
            "REPEAT_DUAL_SLIDER_CHECK",
            "REPEAT_DUAL_STAMINA_ICON",
            "REPEAT_DUAL_LEIF_ICON",
            "REPEAT_DUAL_STAMINA_PLUS",
            "REPEAT_DUAL_STAMINA_MINUS",
            "REPEAT_DUAL_LEIF_PLUS",
            "REPEAT_DUAL_LEIF_MINUS",
            "TAB_AUTO_GEAR_SORT_SETTINGS",
            "REPEAT_START",
            stamina_value=stamina if readable else None,
            leif_value=leif if readable else None,
            duration=duration,
            seconds=seconds,
        )

    @staticmethod
    def gear(*, otherworld=False, seconds=1.0):
        return scene(
            "REPEAT_COMBAT_MENU_CHECK",
            "TAB_AUTO_GEAR_SORT_SETTINGS_CHECK",
            "TAB_AUTO_BATTLE_SETTINGS",
            "REPEAT_START",
            "GEAR_EXTRACT_SELECTED",
            "HERO_SPEED_FILTER_ON",
            "LEGENDARY_SPEED_FILTER_ON",
            "FLAT_MAIN_STAT_EXCEPT_SPEED_ON",
            "EXCLUDE_OTHERWORLD_LEGENDARY_ON"
            if otherworld
            else "EXCLUDE_OTHERWORLD_LEGENDARY_OFF",
            seconds=seconds,
        )

    def replay(self, frames, *, domain="Hunt", grade="Hell", **config):
        replay = InteractionReplay(Combat, frames, self.clock)
        task = replay.task
        task.config = ResourceConfig()
        task.config.Combat_Domain = domain
        task.config.Combat_HuntGrade = grade
        task.config.Combat_BurnoutMode = "None"
        task.config.Combat_RepeatCombatLeifCount = 2
        task.config.Combat_RepeatCombatPrioritizeStamina = True
        task.config.Combat_RepeatCombatGearMode = "Extract"
        task.config.Combat_RepeatCombatExcludeOtherworldLegendary = True
        for key, value in config.items():
            setattr(task.config, key, value)
        task.match_color = replay.appear
        task._handle_repeat_count_overlay_additional = lambda: False
        task._raise_if_package_full = lambda: None
        task._handle_dungeon_network_error = lambda **kwargs: False
        task.handle_ui_recovery = lambda: False
        task._ocr_repeat_dual_slider_value = lambda row: replay.frame.get(
            f"{row}_value"
        )
        task._ocr_repeat_remaining_duration = lambda: timedelta(
            seconds=replay.frame.get("duration", 600)
        )
        task._ensure_repeat_slider = lambda *args: True
        task._ocr_repeat_leif_counter = lambda: (0, 0)
        replay.multi_clicks = []

        def multi_click(button, n, **kwargs):
            replay.multi_clicks.append((replay.index, button.name, n))
            replay.clock.advance(0.1 * n)

        replay.multi_click = multi_click
        return replay

    def test_prepare_sets_stamina_slider_confirms_zero_leif_and_starts(self):
        frames = [
            self.dual_battle(),  # frame 0: open + battle tab + layout detection
            self.dual_battle(),  # frame 1: read 0/0, click stamina +1
            self.dual_battle(stamina=1, leif=0),  # frame 2: learn step=1, batch +159
            self.dual_battle(stamina=160, leif=0),  # frame 3: readback matches target
            self.dual_battle(duration=600),  # frame 4: duration then gear tab
            *[self.gear() for _ in range(6)],
            self.gear(otherworld=True),
            scene("REPEAT_COMBAT_CHECK", seconds=1.0),
        ]
        replay = self.replay(frames)
        task = replay.task
        self.assertTrue(task._prepare_repeat_combat(available_stamina=200))
        self.assertEqual(task._repeat_combat_prepared_dual_stamina, 160)
        self.assertEqual(task._repeat_combat_prepared_dual_leif, 0)
        self.assertTrue(task._repeat_combat_dual_slider_layout)
        self.assertTrue(task._repeat_combat_dual_slider_verified)
        self.assertEqual(task._repeat_combat_stamina_cost(), 160)
        self.assertEqual(replay.clicks("REPEAT_START"), [])
        self.assertEqual(
            replay.multi_clicks,
            [(2, "REPEAT_DUAL_STAMINA_PLUS", 159)],
        )
        self.assertTrue(task._run_repeat_combat())
        self.assertEqual(replay.clicks("REPEAT_START"), [11])

    def test_prepare_nonzero_stuck_leif_fails_closed_without_start_click(self):
        frames = [self.dual_battle(leif=3) for _ in range(6)]
        replay = self.replay(frames)
        task = replay.task
        self.assertFalse(task._prepare_repeat_combat(available_stamina=200))
        self.assertFalse(task._repeat_combat_dual_slider_verified)
        self.assertEqual(task._repeat_combat_prepared_leif_count, 0)
        self.assertEqual(replay.clicks("REPEAT_START"), [])

    def test_prepare_ocr_failure_fails_closed_without_start_click(self):
        frames = [self.dual_battle(readable=False) for _ in range(6)]
        replay = self.replay(frames)
        task = replay.task
        self.assertFalse(task._prepare_repeat_combat(available_stamina=200))
        self.assertFalse(task._repeat_combat_dual_slider_verified)
        self.assertEqual(replay.clicks("REPEAT_START"), [])

    def test_prepare_dual_layout_on_dimensional_hunt_fails_closed(self):
        replay = self.replay(
            [self.dual_battle() for _ in range(4)],
            grade="Dimensional",
        )
        self.assertFalse(
            replay.task._prepare_repeat_combat(available_stamina=200)
        )
        self.assertFalse(replay.task._repeat_combat_dual_slider_verified)
        self.assertEqual(replay.actions, [])

    def test_run_repeat_combat_refuses_unverified_dual_layout_start(self):
        replay = self.replay(
            [scene("REPEAT_COMBAT_MENU_CHECK", "REPEAT_START", "REPEAT_DUAL_SLIDER_CHECK")]
        )
        self.assertFalse(replay.task._run_repeat_combat())
        self.assertEqual(replay.clicks("REPEAT_START"), [])

    def test_run_repeat_combat_refuses_nonzero_leif_even_if_verified(self):
        replay = self.replay(
            [scene("REPEAT_COMBAT_MENU_CHECK", "REPEAT_START")]
        )
        task = replay.task
        task._repeat_combat_dual_slider_layout = True
        task._repeat_combat_dual_slider_verified = True
        task._repeat_combat_prepared_dual_stamina = 160
        task._repeat_combat_prepared_dual_leif = 1
        task._repeat_combat_prepared_prioritize_stamina = True
        self.assertFalse(task._run_repeat_combat())
        self.assertEqual(replay.clicks("REPEAT_START"), [])


if __name__ == "__main__":
    unittest.main()

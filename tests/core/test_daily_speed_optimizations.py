"""Positive and adversarial offline regressions for daily-chain speed optimizations."""

from module.config import server as _test_server

_test_server.set_lang("global_cn")

import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from module.config import server
from module.config.deep import deep_get
from tasks.arena.npc_combat import ArenaNpcCombatMixin
from tasks.gacha.assets.assets_gacha import SUMMON_RESULT_BACK
from tasks.gacha.gacha import Gacha
from tasks.mail.mail import Mail, MailRemainingCountState, MailRemainingState
from tasks.mission_reward.daily import DailyMissionMixin
from tasks.mission_reward.planning import DailyBudget, acknowledge_daily_review
from tasks.mission_reward.scheduling import (
    DAILY_COALESCE_MINUTES,
    DAILY_PLAN_PATH,
    daily_snapshot_context,
    schedule_mission_reward_review,
)
from tasks.pets.assets.assets_pets import ADOPTION_CHECK, ADOPTION_ONE_FREE
from tasks.pets.pets import Pets
from tasks.store.assets.assets_store_items import (
    EQUIPMENT_REFORGING_STONE_SELECTION_CHEST,
    MOROGORA,
    POTENTIAL_FRAGMENTS,
)
from tasks.store.current import CurrentStore
from tasks.store.purchase import ItemPurchasePlan, PurchaseResult
from tests.support.arena import ArenaReplay
from tests.support.daily_missions import EXPECTED as DAILY_EXPECTED
from tests.support.daily_planning import DailyPlanningCase
from tests.support.interaction import scene
from tests.support.offline import ControlledClock, fixture_image


class MissionRewardCoalescingTests(DailyPlanningCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.now = self.day + timedelta(hours=2)
        self.next_reset = self.day + timedelta(days=1)
        self.stack.enter_context(
            patch(
                "tasks.mission_reward.scheduling.get_server_next_update",
                side_effect=lambda *args: self.next_reset,
            )
        )
        # MissionReward already ran once today and delayed itself to next reset.
        self.set("MissionReward.Scheduler.NextRun", self.next_reset)
        for task in ("Gacha", "SanctuaryDaily", "Mail", "Store", "Arena", "Combat"):
            self.set(f"{task}.Scheduler.Enable", True)
            self.set(f"{task}.Scheduler.NextRun", self.now - timedelta(minutes=1))

    def _plan_with_points(self, points: int, *, gacha_done=False, flower_done=False, claimed=True):
        rows = []
        for key, (current, total, reward) in DAILY_EXPECTED.items():
            if key == "gacha":
                current = total if gacha_done else 0
            elif key == "flower":
                current = total if flower_done else 0
            rows.append({"key": key, "current": current, "total": total, "points": reward})
        plan = {
            **daily_snapshot_context(self.config),
            "day": self.day.isoformat(),
            "points": points,
            "rewards_claimed": claimed,
            "missions": rows,
        }
        self.set(DAILY_PLAN_PATH, plan)
        return plan

    def test_gacha_and_sanctuary_coalesce_without_mid_chain_cut_in(self):
        self._plan_with_points(25, gacha_done=False, flower_done=False)

        first_outcome = schedule_mission_reward_review(
            self.config, source="Gacha", now=self.now
        )
        self.assertEqual(first_outcome, "deferred")
        self.config.task_call.assert_not_called()
        first_target = self.now + timedelta(minutes=DAILY_COALESCE_MINUTES)
        self.assertEqual(
            deep_get(self.data, "MissionReward.Scheduler.NextRun"),
            first_target,
        )

        # SanctuaryDaily finishes 30s later: must keep the earlier coalesced target.
        second_outcome = schedule_mission_reward_review(
            self.config, source="SanctuaryDaily", now=self.now + timedelta(seconds=30)
        )
        self.assertEqual(second_outcome, "deferred")
        self.config.task_call.assert_not_called()
        self.assertEqual(
            deep_get(self.data, "MissionReward.Scheduler.NextRun"),
            first_target,
        )

    def test_cannot_defer_when_cheap_contributors_could_reach_100(self):
        # 70 + 15(gacha) + 15(flower) == 100 -> must call immediately.
        self._plan_with_points(70, gacha_done=False, flower_done=False)
        outcome = schedule_mission_reward_review(self.config, source="Gacha", now=self.now)
        self.assertEqual(outcome, "called")
        self.config.task_call.assert_called_once_with("MissionReward", force_call=False)

    def test_cannot_defer_without_complete_claimed_plan(self):
        for label, setup in (
            ("missing", lambda: self.set(DAILY_PLAN_PATH, {})),
            ("unclaimed", lambda: self._plan_with_points(25, claimed=False)),
            (
                "partial_missions",
                lambda: self.set(
                    DAILY_PLAN_PATH,
                    {
                        **self._plan_with_points(25),
                        "missions": self._plan_with_points(25)["missions"][:5],
                    },
                ),
            ),
        ):
            with self.subTest(label=label):
                self.config.task_call.reset_mock()
                self.set("MissionReward.Scheduler.NextRun", self.next_reset)
                setup()
                self.assertEqual(
                    schedule_mission_reward_review(self.config, source="Gacha", now=self.now),
                    "called",
                )
                self.config.task_call.assert_called_once_with("MissionReward", force_call=False)

    def test_cannot_defer_near_server_reset_or_when_no_later_task_is_due(self):
        self._plan_with_points(25)

        # Case 1: 2 minutes before reset -> must claim immediately, never cross reset.
        near_reset = self.next_reset - timedelta(minutes=2)
        self.assertEqual(
            schedule_mission_reward_review(self.config, source="Gacha", now=near_reset),
            "called",
        )
        self.config.task_call.assert_called_once_with("MissionReward", force_call=False)

        # Case 2: No later daily task is due now (standalone mid-day Gacha).
        self.config.task_call.reset_mock()
        for task in ("SanctuaryDaily", "Mail", "Store", "PetsGift", "DataUpdate", "Arena", "Combat"):
            self.set(f"{task}.Scheduler.NextRun", self.next_reset)
        self.assertEqual(
            schedule_mission_reward_review(self.config, source="Gacha", now=self.now),
            "called",
        )
        self.config.task_call.assert_called_once_with("MissionReward", force_call=False)

    def test_cannot_push_back_already_due_or_earlier_scheduled_review(self):
        self._plan_with_points(25)

        # Already due now -> call immediately.
        self.set("MissionReward.Scheduler.NextRun", self.now - timedelta(seconds=10))
        self.assertEqual(
            schedule_mission_reward_review(self.config, source="Gacha", now=self.now),
            "called",
        )

        # Scheduled 1 minute ahead (< 4m coalesce) -> preserve the earlier 1m deadline.
        self.config.task_call.reset_mock()
        earlier = self.now + timedelta(minutes=1)
        self.set("MissionReward.Scheduler.NextRun", earlier)
        self.assertEqual(
            schedule_mission_reward_review(self.config, source="Gacha", now=self.now),
            "deferred",
        )
        self.assertEqual(deep_get(self.data, "MissionReward.Scheduler.NextRun"), earlier)

    def test_deferred_review_blocks_extra_overbudget_spending_until_acknowledged(self):
        self._plan_with_points(55, gacha_done=False, flower_done=True)
        self.assertEqual(
            schedule_mission_reward_review(self.config, source="Gacha", now=self.now),
            "deferred",
        )

        # Normal fixed allowance (remaining > 0) still runs without interruption.
        normal_budget = DailyBudget(self.config, "Arena", {"arena": 5})
        decision_normal = normal_budget.choose("arena", affordable=5)
        self.assertEqual((decision_normal.reason, decision_normal.count, decision_normal.extra), ("run", 5, False))

        # When fixed allowance is 0 and no future task can complete, deferred_review
        # forces a fresh MissionReward scan instead of authorizing extra=True spending.
        self.set("Combat.Scheduler.Enable", False)
        self.set("Gacha.Scheduler.NextRun", self.next_reset)
        self.set("SanctuaryDaily.Scheduler.NextRun", self.next_reset)
        exhausted_budget = DailyBudget(self.config, "Arena", {"arena": 0})
        decision_extra = exhausted_budget.choose("arena", affordable=5)
        self.assertEqual((decision_extra.reason, decision_extra.count, decision_extra.extra), ("review", 0, False))

        # After MissionReward completes its fresh scan, acknowledge_daily_review clears the lock.
        acknowledge_daily_review(self.config)
        decision_after = exhausted_budget.choose("arena", affordable=5)
        self.assertEqual((decision_after.reason, decision_after.count, decision_after.extra), ("run", 5, True))


class DailyMissionTitleBracketOcrTests(unittest.TestCase):
    def test_single_side_bracket_titles_parse_while_unbracketed_description_is_rejected(self):
        previous_lang = server.lang
        self.addCleanup(server.set_lang, previous_lang)
        server.set_lang("global_cn")

        task = object.__new__(DailyMissionMixin)
        task.config = SimpleNamespace(Emulator_GameLanguage="cn")
        task.device = SimpleNamespace(image=np.zeros((720, 1280, 3), dtype=np.uint8))
        task.match_template_color = lambda *_args, **_kwargs: True

        def box_result(text, x1, y1, x2, y2):
            return SimpleNamespace(ocr_text=text, box=(x1, y1, x2, y2))

        # Real-log OCR glitch: "【每日 使用行动力!" dropped closing "】".
        # Also include unbracketed "每日登录" description which must NOT be treated as a title.
        fake_results = [
            box_result("【每日 使用行动力!", 340, 220, 520, 250),
            box_result("0/150", 510, 298, 590, 326),
            box_result("20", 925, 286, 955, 314),
            box_result("每日】强化装备", 340, 360, 500, 390),
            box_result("0/1", 510, 438, 590, 466),
            box_result("10", 925, 426, 955, 454),
            box_result("每日登录", 340, 500, 440, 530),
            box_result("1/1", 510, 578, 590, 606),
            box_result("25", 925, 566, 955, 594),
        ]
        with patch("tasks.mission_reward.daily.Ocr") as ocr_cls:
            ocr_cls.return_value.detect_and_ocr.return_value = fake_results
            missions = task._read_daily_missions()

        self.assertIsNotNone(missions)
        self.assertEqual(
            [(m.key, m.current, m.total, m.points) for m in missions],
            [("stamina_150", 0, 150, 20), ("equipment", 0, 1, 10)],
        )


class ArenaFastBattleOcrOptimizationTests(unittest.TestCase):
    def setUp(self):
        previous_lang = server.lang
        self.addCleanup(server.set_lang, previous_lang)
        server.set_lang("global_cn")
        self.clock = ControlledClock()
        self.clock.__enter__()
        self.addCleanup(self.clock.__exit__, None, None, None)

    def test_pixel_signal_guard_distinguishes_real_capture_from_blank_counter(self):
        manifest = Path(__file__).resolve().parents[1] / "fixtures/arena/manifest.json"
        real_on = fixture_image(manifest, "20261015-165606-908")
        self.assertTrue(ArenaNpcCombatMixin._fast_battle_times_has_signal(real_on))

        blank = np.full((720, 1280, 3), 30, dtype=np.uint8)
        self.assertFalse(ArenaNpcCombatMixin._fast_battle_times_has_signal(blank))

    def test_fast_battle_off_with_blank_counter_skips_pretoggle_ocr_then_checks_on_frame(self):
        off_scene = scene("BATTLE_START", "FAST_BATTLE_OFF", fast_times=(0, 0, 0))
        on_scene = scene("BATTLE_START", "FAST_BATTLE_ON", fast_times=(10, 0, 10))
        replay = ArenaReplay(
            [off_scene, off_scene, on_scene, scene("FAST_BATTLE_RESULT_CONFIRM"), scene(home_ready=True)],
            self.clock,
        )
        ocr_mock = Mock(side_effect=replay.fast_times)
        replay.task._ocr_fast_battle_times = ocr_mock
        # Simulate real blank counter pixels while FAST_BATTLE_OFF is displayed.
        replay.task._fast_battle_times_has_signal = Mock(
            side_effect=lambda _img: "FAST_BATTLE_ON" in replay.frame["buttons"]
        )

        self.assertEqual(replay.task._npc_combat_once(True), "completed")
        # Zero invalid OCR calls on FAST_BATTLE_OFF; exactly 1 valid OCR call on FAST_BATTLE_ON.
        self.assertEqual(ocr_mock.call_count, 1)
        self.assertEqual(replay.clicks("FAST_BATTLE_OFF"), [1])
        self.assertEqual(replay.clicks("BATTLE_START"), [2])

    def test_fast_battle_off_skipped_ocr_still_catches_zero_remaining_after_toggle_on(self):
        off_scene = scene("BATTLE_START", "FAST_BATTLE_OFF", fast_times=(0, 0, 0))
        on_zero = scene("BATTLE_START", "FAST_BATTLE_ON", fast_times=(0, 10, 10))
        off_normal = scene("BATTLE_START", "FAST_BATTLE_OFF", fast_times=(0, 0, 0))
        replay = ArenaReplay(
            [
                off_scene,
                off_scene,
                on_zero,
                off_normal,
                scene("AUTO_BATTLE_RESULT_CONFIRM"),
                scene(home_ready=True),
            ],
            self.clock,
        )
        ocr_mock = Mock(side_effect=replay.fast_times)
        replay.task._ocr_fast_battle_times = ocr_mock
        replay.task._fast_battle_times_has_signal = Mock(return_value=False)

        self.assertEqual(replay.task._npc_combat_once(True), "completed")
        self.assertEqual(ocr_mock.call_count, 1)
        # Toggled ON -> saw 0/10 -> disabled back to OFF -> started normal battle.
        self.assertEqual(replay.clicks("FAST_BATTLE_OFF"), [1])
        self.assertEqual(replay.clicks("FAST_BATTLE_ON"), [2])
        self.assertEqual(replay.clicks("BATTLE_START"), [3])
        self.assertEqual(replay.clicks("AUTO_BATTLE_RESULT_CONFIRM"), [4])

    def test_multi_round_fast_battle_caches_ocr_above_floor_and_rechecks_near_zero(self):
        # Starting at 4/10: Round 1 OCR=4/10, Round 2 cached(3/10 > 2),
        # Round 3 cached=2 <= floor(2) -> re-runs live OCR!
        r1 = scene("BATTLE_START", "FAST_BATTLE_ON", flags=(5, 5), fresh_flags=(5, 5), fast_times=(4, 6, 10))
        r2 = scene("BATTLE_START", "FAST_BATTLE_ON", flags=(4, 5), fast_times=(3, 7, 10))
        r3 = scene("BATTLE_START", "FAST_BATTLE_ON", flags=(3, 5), fast_times=(2, 8, 10))
        res = scene("FAST_BATTLE_RESULT_CONFIRM")
        home = scene(home_ready=True)
        replay = ArenaReplay(
            [r1, r1, res, home, r2, r2, res, home, r3, r3, res, home],
            self.clock,
        )
        replay.task.config.Arena_NPCCombatCount = 3
        ocr_mock = Mock(side_effect=replay.fast_times)
        replay.task._ocr_fast_battle_times = ocr_mock

        self.assertTrue(replay.task._run_npc_combat())
        self.assertEqual(replay.task._arena_npc_completed_rounds, 3)
        # Round 1 + Round 3 ran live OCR; Round 2 was safely served from cache.
        self.assertEqual(ocr_mock.call_count, 2)

    def test_fast_battle_locked_overrides_cached_remaining_immediately(self):
        r1 = scene("BATTLE_START", "FAST_BATTLE_ON", flags=(5, 5), fresh_flags=(5, 5), fast_times=(8, 2, 10))
        locked = scene("BATTLE_START", "FAST_BATTLE_LOCKED", flags=(4, 5))
        replay = ArenaReplay(
            [
                r1, r1, scene("FAST_BATTLE_RESULT_CONFIRM"), scene(home_ready=True),
                locked, locked, scene("AUTO_BATTLE_RESULT_CONFIRM"), scene(home_ready=True),
            ],
            self.clock,
        )
        replay.task.config.Arena_NPCCombatCount = 2
        ocr_mock = Mock(side_effect=replay.fast_times)
        replay.task._ocr_fast_battle_times = ocr_mock

        self.assertTrue(replay.task._run_npc_combat())
        self.assertEqual(ocr_mock.call_count, 1)
        self.assertEqual(replay.clicks("AUTO_BATTLE_RESULT_CONFIRM"), [6])


class DailyHotPathOptimizationTests(unittest.TestCase):
    def setUp(self):
        previous_lang = server.lang
        self.addCleanup(server.set_lang, previous_lang)
        server.set_lang("global_cn")

    def test_store_inheritance_skips_tab_reset_when_no_horizontal_scroll_occurred(self):
        store = CurrentStore.__new__(CurrentStore)
        store.device = SimpleNamespace(image=np.zeros((720, 1280, 3), dtype=np.uint8), screenshot=Mock())
        store.ui_additional = lambda: False
        store.handle_network_error = lambda: False
        store._build_inheritance_store_items = Mock(
            return_value=[
                ItemPurchasePlan("fragments", POTENTIAL_FRAGMENTS),
                ItemPurchasePlan("chest", EQUIPMENT_REFORGING_STONE_SELECTION_CHEST),
                ItemPurchasePlan("morogora", MOROGORA),
            ]
        )
        store._wait_purchase_cooldown_before_switch = Mock()
        store._goto_inheritance_stone_store = Mock()
        store._reset_inheritance_store_view = Mock()
        store._inheritance_store_view_complete = Mock(return_value=False)
        store._item_ready_for_purchase = Mock(return_value=True)
        store._has_item = Mock(return_value=False)
        store._scroll_inheritance_store_once = Mock()
        store._wait_inheritance_scroll_settle = Mock()
        store._purchase_item = Mock(return_value=PurchaseResult(True, 1))
        store._record_purchase_result = Mock()
        store._record_purchase_time = Mock()
        store._wait_store_ready_after_purchase = Mock(return_value=True)

        with patch(
            "tasks.store.current.INHERITANCE_STONE_STORE_CHECK.match_template_color",
            return_value=True,
        ):
            self.assertTrue(store._run_inheritance_store())

        # All 3 items bought with 0 tab bounces and only 1 initial switch cooldown!
        self.assertEqual(store._purchase_item.call_count, 3)
        store._goto_inheritance_stone_store.assert_called_once()
        store._reset_inheritance_store_view.assert_not_called()
        store._wait_purchase_cooldown_before_switch.assert_called_once()

    def test_store_inheritance_still_resets_tab_after_horizontal_scroll(self):
        store = CurrentStore.__new__(CurrentStore)
        store.device = SimpleNamespace(image=np.zeros((720, 1280, 3), dtype=np.uint8), screenshot=Mock())
        store.ui_additional = lambda: False
        store.handle_network_error = lambda: False
        store._build_inheritance_store_items = Mock(
            return_value=[
                ItemPurchasePlan("fragments", POTENTIAL_FRAGMENTS),
                ItemPurchasePlan("chest", EQUIPMENT_REFORGING_STONE_SELECTION_CHEST),
            ]
        )
        store._wait_purchase_cooldown_before_switch = Mock()
        store._goto_inheritance_stone_store = Mock()
        store._reset_inheritance_store_view = Mock()
        store._inheritance_store_view_complete = Mock(return_value=False)
        # First item requires 1 scroll before becoming ready; second item is immediately ready.
        ready_seq = iter([False, True, True])
        store._item_ready_for_purchase = Mock(side_effect=lambda _item: next(ready_seq))
        store._has_item = Mock(return_value=False)
        store._scroll_inheritance_store_once = Mock()
        store._wait_inheritance_scroll_settle = Mock(return_value=True)
        store._purchase_item = Mock(return_value=PurchaseResult(True, 1))
        store._record_purchase_result = Mock()
        store._record_purchase_time = Mock()
        store._wait_store_ready_after_purchase = Mock(return_value=True)

        with ControlledClock() as clock, patch(
            "tasks.store.current.INHERITANCE_STONE_STORE_CHECK.match_template_color",
            return_value=True,
        ):
            store.device.screenshot.side_effect = lambda: clock.advance(1.2)
            self.assertTrue(store._run_inheritance_store())

        store._scroll_inheritance_store_once.assert_called_once()
        store._reset_inheritance_store_view.assert_called_once()

    def test_mail_reuses_settled_post_claim_observation_without_duplicate_ocr(self):
        mail = Mail.__new__(Mail)
        mail.device = SimpleNamespace(
            app_is_running=lambda: True,
            screenshot=Mock(),
            click_record_clear=Mock(),
        )
        mail.config = SimpleNamespace(task_delay=Mock(), Mail_CollectWithin="1d")
        mail._skip_goto_link_recognition = lambda: False
        mail._enter_mail = lambda skip_first_screenshot=False: True
        mail._receive_available = lambda interval=0: True
        mail._ensure_remaining_time_ascending = lambda skip_first_screenshot=True: True
        mail._clear_remaining_observation = Mock()
        mail.ui_goto = Mock()
        mail._schedule_after_ineligible = Mock()

        top_1d = MailRemainingState("1天", "1天", unit="d", value=1, valid=True)
        top_2d = MailRemainingState("2天", "2天", unit="d", value=2, valid=True)
        count_27 = MailRemainingCountState("27/100", "27/100", value=27, valid=True)
        count_26 = MailRemainingCountState("26/100", "26/100", value=26, valid=True)
        count_25 = MailRemainingCountState("25/100", "25/100", value=25, valid=True)

        mail._ocr_top_remaining_state = Mock(side_effect=[top_1d, top_1d, top_2d])
        mail._ocr_remaining_mail_count_state = Mock(side_effect=[count_27, count_26, count_25])

        def fake_claim(state, skip_first_screenshot=True, before_count=None):
            if before_count is None:
                before_count = mail._ocr_remaining_mail_count_state()
            self.assertTrue(mail._mail_claim_result(before_state=state, before_count=before_count))
            return True

        mail._claim_top_mail = Mock(side_effect=fake_claim)

        self.assertTrue(mail.run())
        # Claimed 2 mails, stopped on 3rd (2天) using settled OCR from mail #2:
        # 1 initial screenshot (no extra post-claim screenshots), 3 time OCRs (vs 5 before),
        # 3 count OCRs (vs 4 before).
        self.assertEqual(mail._claim_top_mail.call_count, 2)
        self.assertEqual(mail.device.screenshot.call_count, 1)
        self.assertEqual(mail._ocr_top_remaining_state.call_count, 3)
        self.assertEqual(mail._ocr_remaining_mail_count_state.call_count, 3)
        mail._schedule_after_ineligible.assert_called_once_with(top_2d)

    def test_gacha_summon_flow_uses_faster_interval_and_restores_immediately_on_back(self):
        intervals = []
        state = SimpleNamespace(value="result")

        class _Device:
            image = object()

            @staticmethod
            def screenshot():
                pass

            @staticmethod
            def screenshot_interval_set(*args):
                intervals.append(args)

            @staticmethod
            def click(_button):
                state.value = "gacha"

        gacha = object.__new__(Gacha)
        gacha.device = _Device()
        gacha._draw_count = 1
        gacha._save_result = lambda tag: None
        gacha.appear = lambda button: state.value == "result" and button is SUMMON_RESULT_BACK
        gacha.interval_is_reached = lambda *_args, **_kwargs: True
        gacha.interval_reset = lambda *_args, **_kwargs: None
        gacha.ui_page_appear = lambda _page: state.value == "gacha"
        gacha.ui_additional = lambda: False
        gacha.handle_network_error = lambda: False

        gacha._handle_summon_flow()
        self.assertEqual(intervals[0], (0.5,))
        self.assertIn((), intervals[1:])

    def test_pets_skip_first_screenshot_reuses_fresh_entry_frame(self):
        pets = object.__new__(Pets)
        pets.device = SimpleNamespace(image=object(), screenshot=Mock(), click=Mock())
        pets.appear = lambda button, **_kw: button is ADOPTION_CHECK
        pets.appear_then_click = lambda button, **_kw: button is ADOPTION_ONE_FREE
        pets.ui_additional = lambda: False
        pets.handle_network_error = lambda: False
        pets._pack_full_checked = True
        pets._pack_full_retry = 0

        self.assertTrue(pets._enter_adoption(skip_first_screenshot=True))
        self.assertTrue(pets._adopt_one_free(skip_first_screenshot=True))
        pets.device.screenshot.assert_not_called()


if __name__ == "__main__":
    unittest.main()

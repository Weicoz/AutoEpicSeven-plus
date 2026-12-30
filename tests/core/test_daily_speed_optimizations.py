"""Positive and adversarial offline regressions for daily-chain speed optimizations."""

from module.config import server as _test_server

_test_server.set_lang("global_cn")

import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from module.config import server
from module.config.deep import deep_get
from tasks.arena.npc_combat import ArenaNpcCombatMixin
from tasks.gacha.assets.assets_gacha import SUMMON_FREE_CONTINUE, SUMMON_RESULT_BACK
from tasks.gacha.gacha import Gacha
from tasks.gacha.result import TenPullResultCollector
from tasks.knights.shop import (
    BUY_CONFIRM_MULTI,
    BUY_CONFIRM_SINGLE,
    CURRENCIES,
    SKYSTONE_ICON,
    KnightsShop,
    PurchaseAttempt,
    parse_amount,
    parse_balance_amount,
    parse_single_popup_remaining,
)
from tasks.knights.shop import (
    ITEMS as KNIGHTS_SHOP_ITEMS,
)
from tasks.mail.mail import Mail, MailRemainingCountState, MailRemainingState
from tasks.mission_reward.daily import DailyMissionMixin
from tasks.mission_reward.planning import DailyBudget, acknowledge_daily_review
from tasks.mission_reward.scheduling import (
    DAILY_COALESCE_MINUTES,
    DAILY_PLAN_PATH,
    daily_snapshot_context,
    schedule_mission_reward_review,
)
from tasks.pets.assets.assets_pets import (
    ADOPTION_CHECK,
    ADOPTION_ONE_FREE,
    ADOPTION_RESULT,
)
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

    def test_cannot_defer_near_server_reset_with_safety_margin_and_hoarding(self):
        self._plan_with_points(25)

        # Default hoarding=0 -> 4m coalesce + 10m min reset buffer = 14m required.
        # At 12 minutes before reset -> MUST call immediately, never risk reset loss.
        twelve_min_before = self.next_reset - timedelta(minutes=12)
        self.assertEqual(
            schedule_mission_reward_review(self.config, source="Gacha", now=twelve_min_before),
            "called",
        )
        self.config.task_call.assert_called_once_with("MissionReward", force_call=False)

        # With TaskHoardingDuration=15 -> buffer is max(10, 15+5)=20m, total=24m.
        # At 20 minutes before reset -> MUST call immediately!
        self.config.task_call.reset_mock()
        self.set("Alas.Optimization.TaskHoardingDuration", 15)
        twenty_min_before = self.next_reset - timedelta(minutes=20)
        self.assertEqual(
            schedule_mission_reward_review(self.config, source="Gacha", now=twenty_min_before),
            "called",
        )
        self.config.task_call.assert_called_once_with("MissionReward", force_call=False)

        # At 30 minutes before reset with hoarding=15 -> 30 > 24m -> safe to defer!
        self.config.task_call.reset_mock()
        thirty_min_before = self.next_reset - timedelta(minutes=30)
        self.assertEqual(
            schedule_mission_reward_review(self.config, source="Gacha", now=thirty_min_before),
            "deferred",
        )
        self.config.task_call.assert_not_called()

    def test_explicit_now_computes_next_reset_on_same_clock_without_patch(self):
        from tasks.mission_reward import scheduling as sched_mod

        self._plan_with_points(25)
        self.set("Alas.Optimization.TaskHoardingDuration", 0)
        # Restore real unpatched get_server_next_update and verify `now` alone
        # governs the reset boundary (server update = 03:00, offset = 0).
        with patch.object(
            sched_mod, "get_server_next_update", sched_mod._utils_get_server_next_update
        ), patch.object(sched_mod, "server_time_offset", return_value=timedelta()):
            # 02:50 is 10m before 03:00 reset (< 4m + 10m) -> must call immediately.
            near_now = datetime(2026, 10, 18, 2, 50, 0)
            self.set("MissionReward.Scheduler.NextRun", datetime(2026, 10, 18, 3, 0, 0))
            self.assertEqual(
                schedule_mission_reward_review(self.config, source="Gacha", now=near_now),
                "called",
            )
            # 01:00 is 2h before 03:00 reset -> safe to defer.
            self.config.task_call.reset_mock()
            early_now = datetime(2026, 10, 18, 1, 0, 0)
            self.assertEqual(
                schedule_mission_reward_review(self.config, source="Gacha", now=early_now),
                "deferred",
            )

    def test_production_now_none_passes_current_now_to_next_server_update(self):
        from tasks.mission_reward import scheduling as sched_mod

        self._plan_with_points(25)
        self.set("Alas.Optimization.TaskHoardingDuration", 0)
        observed_refs: list[datetime | None] = []
        real_next_update_at = sched_mod._next_server_update_at

        def spy_next_update(daily_trigger, reference_now):
            observed_refs.append(reference_now)
            return real_next_update_at(daily_trigger, reference_now)

        # Even with now=None (production path), _next_server_update_at MUST receive
        # the single-source current_now instead of None, and must not re-read system clock.
        with patch.object(
            sched_mod, "get_server_next_update", sched_mod._utils_get_server_next_update
        ), patch.object(
            sched_mod, "_utils_get_server_next_update", side_effect=AssertionError("second clock read forbidden")
        ), patch.object(
            sched_mod, "server_time_offset", return_value=timedelta()
        ), patch.object(
            sched_mod, "_next_server_update_at", side_effect=spy_next_update
        ):
            # Force _utils_get_server_next_update identity match for unpatched path.
            sched_mod.get_server_next_update = sched_mod._utils_get_server_next_update
            schedule_mission_reward_review(self.config, source="Gacha")

        self.assertEqual(len(observed_refs), 1)
        self.assertIsInstance(observed_refs[0], datetime)
        self.assertEqual(observed_refs[0].microsecond, 0)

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

    def test_out_of_range_ocr_counter_is_never_cached(self):
        # 11/10 is OCR digit noise (remaining > total) -> must not be cached for Round 2.
        r1 = scene("BATTLE_START", "FAST_BATTLE_ON", flags=(5, 5), fresh_flags=(5, 5), fast_times=(11, -1, 10))
        r2 = scene("BATTLE_START", "FAST_BATTLE_ON", flags=(4, 5), fast_times=(0, 10, 10))
        off_normal = scene("BATTLE_START", "FAST_BATTLE_OFF", flags=(4, 5))
        replay = ArenaReplay(
            [
                r1, r1, scene("FAST_BATTLE_RESULT_CONFIRM"), scene(home_ready=True),
                r2, r2, off_normal, scene("AUTO_BATTLE_RESULT_CONFIRM"), scene(home_ready=True),
            ],
            self.clock,
        )
        replay.task.config.Arena_NPCCombatCount = 2
        ocr_mock = Mock(side_effect=replay.fast_times)
        replay.task._ocr_fast_battle_times = ocr_mock

        self.assertTrue(replay.task._run_npc_combat())
        # Round 1 saw invalid 11/10 (not cached), so Round 2 ran live OCR and caught 0/10!
        self.assertEqual(ocr_mock.call_count, 2)
        self.assertEqual(replay.clicks("AUTO_BATTLE_RESULT_CONFIRM"), [7])

    def test_popup_cancel_rollback_clears_fast_times_cache_and_rechecks_ocr(self):
        prep_cached = scene("BATTLE_START", "FAST_BATTLE_ON", flags=(5, 5), fresh_flags=(5, 5), fast_times=(9, 1, 10))
        popup_frame = scene("POPUP_CANCEL", flags=(5, 5), fresh_flags=(5, 5))
        prep_zero = scene("BATTLE_START", "FAST_BATTLE_ON", flags=(5, 5), fast_times=(0, 10, 10))
        prep_off = scene("BATTLE_START", "FAST_BATTLE_OFF", flags=(5, 5))
        replay = ArenaReplay(
            [
                prep_cached, prep_cached,
                popup_frame, popup_frame,
                prep_zero, prep_off,
                scene("AUTO_BATTLE_RESULT_CONFIRM"), scene(home_ready=True),
            ],
            self.clock,
        )
        ocr_mock = Mock(side_effect=replay.fast_times)
        replay.task._ocr_fast_battle_times = ocr_mock
        replay.task.handle_popup_cancel = lambda interval=1: "POPUP_CANCEL" in replay.frame["buttons"]

        self.assertEqual(replay.task._npc_combat_once(True), "completed")
        # Initial OCR (9/10) + post-cancel recheck OCR (0/10) -> safely fell back to normal battle.
        self.assertEqual(ocr_mock.call_count, 2)
        self.assertEqual(replay.clicks("AUTO_BATTLE_RESULT_CONFIRM"), [6])

    def test_battle_start_retry_rechecks_fast_times_and_degrades_on_zero(self):
        prep_ok = scene("BATTLE_START", "FAST_BATTLE_ON", flags=(5, 5), fast_times=(9, 1, 10))
        prep_stale_zero = scene("BATTLE_START", "FAST_BATTLE_ON", flags=(5, 5), fast_times=(0, 10, 10), seconds=7)
        prep_off = scene("BATTLE_START", "FAST_BATTLE_OFF", flags=(5, 5))
        replay = ArenaReplay(
            [
                prep_ok, prep_ok,
                prep_stale_zero,
                prep_stale_zero,
                prep_off,
                scene("AUTO_BATTLE_RESULT_CONFIRM"), scene(home_ready=True),
            ],
            self.clock,
        )
        ocr_mock = Mock(side_effect=replay.fast_times)
        replay.task._ocr_fast_battle_times = ocr_mock

        self.assertEqual(replay.task._npc_combat_once(True), "completed")
        self.assertEqual(ocr_mock.call_count, 2)
        self.assertEqual(replay.clicks("FAST_BATTLE_ON"), [3])
        self.assertEqual(replay.clicks("AUTO_BATTLE_RESULT_CONFIRM"), [5])

    def test_persistent_fast_battle_off_with_dark_counter_degrades_after_bounded_toggles(self):
        # Adversarial: dark/dim 0/10 counter skipped by pixel precheck AND clicking
        # FAST_BATTLE_OFF never switches to FAST_BATTLE_ON. Must not loop forever.
        off_stuck = scene("BATTLE_START", "FAST_BATTLE_OFF", fast_times=(0, 10, 10), seconds=1.0)
        replay = ArenaReplay(
            [off_stuck] * 10 + [scene("AUTO_BATTLE_RESULT_CONFIRM"), scene(home_ready=True)],
            self.clock,
        )
        ocr_mock = Mock(side_effect=replay.fast_times)
        replay.task._ocr_fast_battle_times = ocr_mock
        replay.task._fast_battle_times_has_signal = Mock(return_value=False)

        self.assertEqual(replay.task._npc_combat_once(True), "completed")
        self.assertEqual(
            len(replay.clicks("FAST_BATTLE_OFF")),
            ArenaNpcCombatMixin.ARENA_NPC_FAST_OFF_TOGGLE_MAX_ATTEMPTS,
        )
        # Fallback OCR ran once before degrading to normal battle.
        self.assertEqual(ocr_mock.call_count, 1)
        self.assertEqual(len(replay.clicks("BATTLE_START")), 1)
        self.assertEqual(len(replay.clicks("AUTO_BATTLE_RESULT_CONFIRM")), 1)

    def test_battle_start_retry_returns_to_prepare_when_fast_battle_reverts_to_off(self):
        # Fast battle was ON when BATTLE_START was clicked, but on start-retry timeout
        # the toggle reverted to FAST_BATTLE_OFF with 0/10 remaining. Must return to
        # PREPARE, degrade to normal battle, and run normal AUTO_FIGHT check (click AUTO_FIGHT).
        prep_on = scene("BATTLE_START", "FAST_BATTLE_ON", flags=(5, 5), fast_times=(9, 1, 10))
        retry_off_zero = scene("BATTLE_START", "FAST_BATTLE_OFF", flags=(5, 5), fast_times=(0, 10, 10), seconds=7)
        prep_off_zero = scene("BATTLE_START", "FAST_BATTLE_OFF", flags=(5, 5), fast_times=(0, 10, 10))
        battle_manual = scene("OPPONENT", seconds=3.5)
        replay = ArenaReplay(
            [
                prep_on,
                prep_on,
                retry_off_zero,
                prep_off_zero,
                battle_manual,
                battle_manual,
                battle_manual,
                battle_manual,
                scene("AUTO_BATTLE_RESULT_CONFIRM"),
                scene(home_ready=True),
            ],
            self.clock,
        )
        ocr_mock = Mock(side_effect=replay.fast_times)
        replay.task._ocr_fast_battle_times = ocr_mock

        self.assertEqual(replay.task._npc_combat_once(True), "completed")
        self.assertEqual(ocr_mock.call_count, 2)
        # Returned to PREPARE -> degraded to normal battle -> clicked AUTO_FIGHT when OPPONENT appeared!
        self.assertGreaterEqual(len(replay.clicks("AUTO_FIGHT")), 1)
        self.assertEqual(len(replay.clicks("AUTO_BATTLE_RESULT_CONFIRM")), 1)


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
        store._purchase_item = Mock(return_value=PurchaseResult(True, 1))
        store._record_purchase_result = Mock()
        store._record_purchase_time = Mock()
        store._wait_store_ready_after_purchase = Mock(return_value=True)

        with patch(
            "tasks.store.current.INHERITANCE_STONE_STORE_CHECK.match_template_color",
            return_value=True,
        ), patch(
            "tasks.store.current.read_transmit_balance",
            return_value=1000,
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
        # The merged locator requires a settled shelf observation before a
        # timed scroll and two stable active frames after it.
        store._inheritance_scroll_positions = Mock(return_value={MOROGORA: 300})
        # First item requires 1 scroll before becoming ready; second item is immediately ready.
        ready_seq = iter([False, True, True, True])
        store._item_ready_for_purchase = Mock(side_effect=lambda _item: next(ready_seq))
        store._has_item = Mock(return_value=False)
        store._scroll_inheritance_store_once = Mock()
        store._purchase_item = Mock(return_value=PurchaseResult(True, 1))
        store._record_purchase_result = Mock()
        store._record_purchase_time = Mock()
        store._wait_store_ready_after_purchase = Mock(return_value=True)

        with ControlledClock() as clock, patch(
            "tasks.store.current.INHERITANCE_STONE_STORE_CHECK.match_template_color",
            return_value=True,
        ), patch(
            "tasks.store.current.read_transmit_balance",
            return_value=1000,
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

    def test_mail_discards_invalid_or_transitional_settled_observation_and_re_reads(self):
        # Adversarial cases:
        # 1) after_state.valid=False -> must discard cache and re-read fresh screenshot
        # 2) after_count.valid=False -> must discard cache and re-read fresh screenshot
        # 3) receive_available=False with after_count>0 (transitional UI frame) -> must NOT drop remaining mails!
        # 4) receive_available=False with after_count==0 -> must still re-read fresh screenshot to confirm empty!
        # 5) receive_available=True with after_count==0 (contradictory OCR) -> must discard cache and re-read!
        top_1d = MailRemainingState("1天", "1天", unit="d", value=1, valid=True)
        top_bad = MailRemainingState("", "", valid=False)
        top_2d = MailRemainingState("2天", "2天", unit="d", value=2, valid=True)
        cnt_10 = MailRemainingCountState("10/100", "10/100", value=10, valid=True)
        cnt_9 = MailRemainingCountState("9/100", "9/100", value=9, valid=True)
        cnt_0 = MailRemainingCountState("0/100", "0/100", value=0, valid=True)
        cnt_bad = MailRemainingCountState("", "", valid=False)

        self.assertFalse(Mail._is_reusable_settled_observation(top_1d, cnt_0, False))
        self.assertFalse(Mail._is_reusable_settled_observation(top_1d, cnt_0, True))
        self.assertFalse(Mail._is_reusable_settled_observation(top_1d, cnt_9, False))
        self.assertTrue(Mail._is_reusable_settled_observation(top_1d, cnt_9, True))

        cases = (
            ("invalid_top_time", top_bad, cnt_9, True),
            ("invalid_count", top_2d, cnt_bad, True),
            ("transitional_no_receive_with_positive_count", top_1d, cnt_9, False),
            ("no_receive_zero_count_requires_fresh_confirm", top_1d, cnt_0, False),
            ("contradictory_receive_true_zero_count", top_1d, cnt_0, True),
        )
        for label, bad_state, bad_count, bad_recv in cases:
            with self.subTest(label=label):
                mail = Mail.__new__(Mail)
                mail.device = SimpleNamespace(
                    app_is_running=lambda: True,
                    screenshot=Mock(),
                    click_record_clear=Mock(),
                )
                mail.config = SimpleNamespace(task_delay=Mock(), Mail_CollectWithin="1d")
                mail._skip_goto_link_recognition = lambda: False
                mail._enter_mail = lambda skip_first_screenshot=False: True
                mail._ensure_remaining_time_ascending = lambda skip_first_screenshot=True: True
                mail._clear_remaining_observation = Mock()
                mail.ui_goto = Mock()
                mail._schedule_after_ineligible = Mock()
                mail._schedule_after_no_receive = Mock()

                recv_seq = iter([True, True, bad_recv, True])
                mail._receive_available = lambda interval=0, seq=recv_seq: next(seq)
                time_seq = iter([top_1d, bad_state, top_2d])
                mail._ocr_top_remaining_state = Mock(side_effect=lambda seq=time_seq: next(seq))
                count_seq = iter([cnt_10, bad_count])
                mail._ocr_remaining_mail_count_state = Mock(side_effect=lambda seq=count_seq: next(seq))

                def fake_claim(state, skip_first_screenshot=True, before_count=None, m=mail):
                    bc = before_count or m._ocr_remaining_mail_count_state()
                    res = m._mail_claim_result(before_state=state, before_count=bc)
                    self.assertTrue(res)
                    self.assertIsNone(m._settled_mail_observation)
                    return True

                mail._claim_top_mail = Mock(side_effect=fake_claim)

                self.assertTrue(mail.run())
                # Took 2 fresh screenshots (initial + post-discard fallback) and did NOT drop remaining mails.
                self.assertEqual(mail.device.screenshot.call_count, 2)
                mail._schedule_after_no_receive.assert_not_called()
                mail._schedule_after_ineligible.assert_called_once_with(top_2d)

    def test_gacha_ten_pull_collector_enforces_dwell_time_and_keeps_interval_on_continue(self):
        # At 0.5s sampling, 3 frames + 1.0s dwell must not finish on frame 2 (0.5s).
        clean = np.zeros((720, 1280, 3), dtype=np.uint8)
        with ControlledClock() as clock:
            collector = TenPullResultCollector(clean_confirm_frames=3, clean_confirm_seconds=1.0)
            self.assertFalse(collector.observe(clean))  # frame 1, t=0.0
            clock.advance(0.5)
            self.assertFalse(collector.observe(clean))  # frame 2, t=0.5 (< 3 frames and < 1.0s)
            clock.advance(0.5)
            self.assertTrue(collector.observe(clean))   # frame 3, t=1.0 (>= 3 frames and >= 1.0s)

        # Multi-pull with free_continue must NOT restore default screenshot interval prematurely.
        intervals = []
        frames = iter(["continue", "continue_mid", "final", "gacha"])
        cur = ["continue"]

        class _Device:
            image = object()

            @staticmethod
            def screenshot():
                cur[0] = next(frames)

            @staticmethod
            def screenshot_interval_set(*args):
                intervals.append(args)

            @staticmethod
            def click(_button):
                pass

        gacha = object.__new__(Gacha)
        gacha.device = _Device()
        gacha.config = SimpleNamespace(
            GachaResult_SaveScreenshot=False,
            GachaResult_OcrResult=False,
            Emulator_PackageName="OVERSEA-Play",
            Emulator_GameLanguage="cn",
            Emulator_ServerRegion="Asia",
        )
        gacha._draw_count = 1
        gacha._save_result = lambda tag: None
        gacha._read_remaining_free_summons = lambda _img: 1
        gacha.appear = lambda button: (
            (cur[0] == "continue" and button in (SUMMON_RESULT_BACK, SUMMON_FREE_CONTINUE))
            or (cur[0] == "final" and button is SUMMON_RESULT_BACK)
        )
        gacha.interval_is_reached = lambda *_args, **_kwargs: True
        gacha.interval_reset = lambda *_args, **_kwargs: None
        gacha.ui_page_appear = lambda _page: cur[0] == "gacha"
        gacha.ui_additional = lambda: False
        gacha.handle_network_error = lambda: False

        gacha._handle_summon_flow()
        # First call sets 0.5s; restore () only happens on final back click + finally, never on continue.
        self.assertEqual(intervals[0], (0.5,))
        self.assertEqual(intervals.count(()), 2)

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

    def test_pets_adoption_retries_swallowed_click_and_blocks_premature_x_close(self):
        # Swallowed first click: ADOPTION_ONE_FREE stays visible for 2 frames before disappearing.
        frames = iter([
            {ADOPTION_CHECK, ADOPTION_ONE_FREE},
            {ADOPTION_CHECK, ADOPTION_ONE_FREE},
            {ADOPTION_RESULT},
        ])
        cur = [None]
        clicks = []
        pets = object.__new__(Pets)
        pets.device = SimpleNamespace(
            image=object(),
            screenshot=Mock(side_effect=lambda: cur.__setitem__(0, next(frames))),
            click=Mock(),
        )
        pets.appear = lambda button, **_kw: button in (cur[0] or set())

        def appear_then_click(button, **_kw):
            if button in (cur[0] or set()):
                clicks.append(button.name)
                return True
            return False

        pets.appear_then_click = appear_then_click
        pets.ui_additional = lambda: False
        pets.handle_network_error = lambda: False
        pets._pack_full_checked = True
        pets._pack_full_retry = 0

        self.assertTrue(pets._adopt_one_free(skip_first_screenshot=False))
        # Must click twice until ADOPTION_ONE_FREE actually disappears!
        self.assertEqual(clicks, ["ADOPTION_ONE_FREE", "ADOPTION_ONE_FREE"])

        # In _wait_adoption_result, ADOPTION_CHECK still visible before result must NOT
        # trigger handle_ad_buff_x_close OR ui_additional (which itself calls handle_ad_buff_x_close).
        wait_frames = iter([
            {ADOPTION_CHECK},
            set(),
            {ADOPTION_RESULT},
            {"page_pets"},
        ])
        wcur = [None]
        x_closes = []
        ui_additional_frames = []
        pets.device.screenshot = Mock(side_effect=lambda: wcur.__setitem__(0, next(wait_frames)))
        pets.appear = lambda button, **_kw: (
            "page_pets" in (wcur[0] or set()) if button.name == "PETS_CHECK" else button in (wcur[0] or set())
        )
        pets._save_result = Mock()

        def fake_x_close(interval=0):
            frame_snapshot = set(wcur[0] or set())
            x_closes.append(frame_snapshot)
            return ADOPTION_RESULT in frame_snapshot

        def spy_ui_additional():
            frame_snapshot = set(wcur[0] or set())
            ui_additional_frames.append(frame_snapshot)
            if ADOPTION_CHECK in frame_snapshot:
                raise AssertionError("ui_additional() must NOT run while ADOPTION_CHECK is visible")
            return False

        pets.handle_ad_buff_x_close = fake_x_close
        pets.ui_additional = spy_ui_additional
        self.assertTrue(pets._wait_adoption_result())
        # Neither X close nor ui_additional ever fired on the ADOPTION_CHECK frame before result_saved,
        # while ui_additional still ran normally once ADOPTION_CHECK disappeared.
        self.assertTrue(all(ADOPTION_CHECK not in seen for seen in x_closes))
        self.assertEqual(ui_additional_frames, [set()])
        pets._save_result.assert_called_once_with(tag="adoption")


class KnightsShopSinglePopupMultiStockTests(unittest.TestCase):
    def setUp(self):
        previous_lang = server.lang
        self.addCleanup(server.set_lang, previous_lang)
        server.set_lang("global_cn")
        self.gold_stone = next(
            item for item in KNIGHTS_SHOP_ITEMS if item.option == "KnightsShopMonthly_GoldTransmitStone"
        )

    @staticmethod
    def _make_single_popup_image(
        *,
        green_rgb=(23, 55, 28),
        offset=(0, 0),
        icon_rgb=(63, 50, 29),
        paste_skystone=False,
    ):
        image = np.full((720, 1280, 3), 24, dtype=np.uint8)
        dx, dy = offset
        image[495 + dy : 525 + dy, 845 + dx : 885 + dx] = green_rgb
        image[492 + dy : 528 + dy, 630 + dx : 666 + dx] = icon_rgb
        if paste_skystone:
            tpl = next(iter(SKYSTONE_ICON.iter_buttons())).image
            h, w = tpl.shape[:2]
            image[490 + dy : 490 + dy + h, 635 + dx : 635 + dx + w] = tpl
        return image

    def test_single_popup_green_fill_distinguishes_active_from_gray_and_cool_gray_for_all_stocks(self):
        single_item = KNIGHTS_SHOP_ITEMS[0]

        def make_task(image, *, multi_visible=False, remaining_text="剩余可购买次数：2次", price_text="300"):
            task = KnightsShop.__new__(KnightsShop)
            task.config = SimpleNamespace(Emulator_GameLanguage="cn")
            task.device = SimpleNamespace(image=image)
            task.appear = lambda asset, **_kw: (
                asset is BUY_CONFIRM_SINGLE
                or (multi_visible and asset is BUY_CONFIRM_MULTI)
            )
            task._text = Mock(
                side_effect=lambda _area, name: (
                    remaining_text if name == "GuildShopSingleRemaining" else price_text
                )
            )
            return task

        # Active green fill passes for BOTH before==1 (zero OCR!) and before==2 (real pixel check, no patch).
        active_img = self._make_single_popup_image(green_rgb=(23, 55, 28))
        task_one = make_task(active_img)
        task_one._text = Mock(side_effect=AssertionError("before==1 must use zero OCR"))
        with patch("tasks.knights.shop.Ocr", side_effect=AssertionError("before==1 must use zero OCR")):
            self.assertEqual(
                task_one._popup_evidence(PurchaseAttempt(single_item, 1, 1), BUY_CONFIRM_SINGLE, False),
                (1, 1),
            )
        task_two = make_task(active_img)
        self.assertEqual(
            task_two._popup_evidence(PurchaseAttempt(self.gold_stone, 2, 2), BUY_CONFIRM_SINGLE, False),
            (1, 2),
        )

        # Confirm button offset shifts green fill & currency icon sampling cleanly.
        shifted_confirm = SimpleNamespace(button_offset=(45, -35))
        shifted_img = self._make_single_popup_image(green_rgb=(23, 55, 28), offset=(45, -35))
        task_shifted = make_task(shifted_img)
        task_shifted.appear = lambda asset, **_kw: asset is shifted_confirm
        self.assertEqual(
            task_shifted._popup_evidence(PurchaseAttempt(single_item, 1, 1), shifted_confirm, False),
            (1, 1),
        )
        self.assertEqual(
            task_shifted._popup_evidence(PurchaseAttempt(self.gold_stone, 2, 2), shifted_confirm, False),
            (1, 2),
        )
        # Unshifted image with shifted confirm offset must fail.
        task_unshifted = make_task(active_img)
        task_unshifted.appear = lambda asset, **_kw: asset is shifted_confirm
        self.assertIsNone(
            task_unshifted._popup_evidence(PurchaseAttempt(single_item, 1, 1), shifted_confirm, False)
        )

        # Desaturated pure gray, cool gray, and black disabled buttons MUST fail for BOTH before==1 and before==2!
        for label, rgb in (
            ("desaturated_gray", (42, 42, 42)),
            ("cool_gray", (39, 41, 45)),
            ("black_blank", (0, 0, 0)),
        ):
            with self.subTest(disabled_color=label):
                img = self._make_single_popup_image(green_rgb=rgb)
                t = make_task(img)
                self.assertIsNone(
                    t._popup_evidence(PurchaseAttempt(single_item, 1, 1), BUY_CONFIRM_SINGLE, False)
                )
                self.assertIsNone(
                    t._popup_evidence(PurchaseAttempt(self.gold_stone, 2, 2), BUY_CONFIRM_SINGLE, False)
                )

    def test_single_popup_remaining_regex_and_currency_skystone_guards(self):
        # Strict Chinese-anchored remaining-count parser.
        self.assertEqual(parse_single_popup_remaining("剩余可购买次数：2次"), 2)
        self.assertEqual(parse_single_popup_remaining("剩余可购买次数: 10 次"), 10)
        self.assertEqual(parse_single_popup_remaining("剩余购买次数2次"), 2)
        for bad in ("", "300", "2", "等级2", "购买2次", "剩余0次", "剩余15次", "剩余2个"):
            with self.subTest(bad_remaining=bad):
                self.assertIsNone(parse_single_popup_remaining(bad))

        single_item = KNIGHTS_SHOP_ITEMS[0]

        def run_evidence(image, *, attempt=None, multi_visible=False, rem="剩余可购买次数：2次", price="300"):
            task = KnightsShop.__new__(KnightsShop)
            task.config = SimpleNamespace(Emulator_GameLanguage="cn")
            task.device = SimpleNamespace(image=image)
            task.appear = lambda asset, **_kw: (
                asset is BUY_CONFIRM_SINGLE
                or (multi_visible and asset is BUY_CONFIRM_MULTI)
            )
            task._text = Mock(
                side_effect=lambda _area, name: (
                    rem if name == "GuildShopSingleRemaining" else price
                )
            )
            return task._popup_evidence(
                attempt or PurchaseAttempt(self.gold_stone, 2, 2), BUY_CONFIRM_SINGLE, False
            )

        # Rejects bare/unanchored remaining OCR, wrong price, wrong remaining, or BUY_CONFIRM_MULTI conflict.
        active_img = self._make_single_popup_image()
        self.assertIsNone(run_evidence(active_img, rem="2"))
        self.assertIsNone(run_evidence(active_img, rem="等级2"))
        self.assertIsNone(run_evidence(active_img, rem="剩余可购买次数：1次"))
        self.assertIsNone(run_evidence(active_img, price="600"))
        self.assertIsNone(run_evidence(active_img, multi_visible=True))

        # Rejects SKYSTONE_ICON template match AND vivid cyan skystone icon pixels for BOTH before==1 and before==2.
        skystone_tpl_img = self._make_single_popup_image(paste_skystone=True)
        self.assertIsNone(run_evidence(skystone_tpl_img, attempt=PurchaseAttempt(single_item, 1, 1)))
        self.assertIsNone(run_evidence(skystone_tpl_img, attempt=PurchaseAttempt(self.gold_stone, 2, 2)))

        skystone_cyan_img = self._make_single_popup_image(icon_rgb=(55, 165, 225))
        self.assertIsNone(run_evidence(skystone_cyan_img, attempt=PurchaseAttempt(single_item, 1, 1)))
        self.assertIsNone(run_evidence(skystone_cyan_img, attempt=PurchaseAttempt(self.gold_stone, 2, 2)))

        # Warm guild currencies (crest, proof, armband) pass cleanly.
        for rgb in ((113, 65, 43), (125, 104, 46), (74, 75, 42)):
            self.assertEqual(run_evidence(self._make_single_popup_image(icon_rgb=rgb)), (1, 2))

    def test_execute_shop_completes_two_unit_single_popup_target_step_by_step(self):
        from tests.knights.test_shop import popup_frame, replay_task, shop_frame

        frames = [
            # Initial shop view: GoldTransmitStone remaining=2, price=300
            shop_frame(remaining=2, price=300, balance=12980),
            shop_frame(remaining=2, price=300, balance=12980),
            # Single-buy popup for 1st unit (2/2 -> 1/2)
            popup_frame(current=1, total=2, multi=False),
            popup_frame(current=1, total=2, multi=False),
            popup_frame(current=1, total=2, multi=False),
            # Back on shop: stock dropped to 1/2 (2 consecutive frames settle unit #1,
            # then 2 frames + action click card for unit #2)
            shop_frame(remaining=1, price=300, balance=12680),
            shop_frame(remaining=1, price=300, balance=12680),
            shop_frame(remaining=1, price=300, balance=12680),
            shop_frame(remaining=1, price=300, balance=12680),
            shop_frame(remaining=1, price=300, balance=12680),
            # Single-buy popup for 2nd unit (1/2 -> 0/2)
            popup_frame(current=1, total=1, multi=False),
            popup_frame(current=1, total=1, multi=False),
            popup_frame(current=1, total=1, multi=False),
            # Back on shop: stock dropped to 0/2 -> completes target=2!
            shop_frame(remaining=0, price=300, balance=12380, active=False),
            shop_frame(remaining=0, price=300, balance=12380, active=False),
            shop_frame(remaining=0, price=300, balance=12380, active=False),
            shop_frame(remaining=0, price=300, balance=12380, active=False),
        ]
        with ControlledClock() as clock:
            task = replay_task(frames, clock)
            task.config.Emulator_PackageName = "OVERSEA-Play"
            task.config.Scheduler_ServerUpdate = "18:00"
            task.config.KnightsShopRuntime_Purchases = {}
            self.assertTrue(task._execute_shop([(self.gold_stone, 2)]))

        buy_clicks = [a for a in task.device.actions if a[1] == "BUY_CONFIRM_SINGLE"]
        price_clicks = [a for a in task.device.actions if a[1] == "PRICE"]
        self.assertEqual(len(price_clicks), 2)
        self.assertEqual(len(buy_clicks), 2)
        self.assertEqual(
            task.config.KnightsShopRuntime_Purchases[self.gold_stone.option]["purchased"],
            2,
        )

    def test_balance_parser_normalizes_isolated_zero_glyphs_without_weakening_parse_amount(self):
        for zero_like in ("0", " 0 ", "o", "O", " o ", "〇", "０"):
            with self.subTest(zero_like=zero_like):
                self.assertEqual(parse_balance_amount(zero_like), 0)
        self.assertEqual(parse_balance_amount("12,180"), 12180)
        self.assertEqual(parse_balance_amount("138,798"), 138798)

        # Garbage or mixed alphanumeric strings must NEVER become a positive balance.
        for bad in ("", "。", "1o0", "o1", "Oo", "OO", "0o", "10,50", "-1", "1.5", "余额20", "abc"):
            with self.subTest(bad=bad):
                self.assertIsNone(parse_balance_amount(bad))

        # General parse_amount stays strictly numeric.
        self.assertIsNone(parse_amount("o"))
        self.assertIsNone(parse_amount("O"))

    def test_balance_zero_o_and_unreadable_balance_skip_allow_scrolling_to_later_items(self):
        from tests.knights.test_shop import popup_frame, replay_task, shop_frame

        equip_reset = next(
            item for item in KNIGHTS_SHOP_ITEMS if item.option == "KnightsShopMonthly_EquipmentResetStone"
        )
        mystic = next(
            item for item in KNIGHTS_SHOP_ITEMS if item.option == "KnightsShopWeekly_MysticMedals"
        )

        # Case 1: armband balance OCR emits 'o' (normalized to 0 -> immediate insufficient currency skip),
        # then shop scrolls to page 2 and buys MysticMedals.
        p1 = shop_frame(view=1, left=True)
        p1["cards"] = {equip_reset.option: (1, True, 120)}
        p2 = shop_frame(view=2, left=False)
        p2["cards"] = {mystic.option: (1, True, 200)}
        p2_done = shop_frame(view=2, left=False)
        p2_done["cards"] = {mystic.option: (0, False, None)}
        frames = [p1] * 4 + [p2] * 3 + [popup_frame(1, 1, multi=False)] * 4 + [p2_done] * 4
        with ControlledClock() as clock:
            task = replay_task(frames, clock)
            task.config.Emulator_PackageName = "OVERSEA-Play"
            task.config.Scheduler_ServerUpdate = "18:00"
            task.config.KnightsShopRuntime_Purchases = {}
            task._balance = lambda item: parse_balance_amount("o" if item.currency == "armband" else "12,180")
            self.assertTrue(task._execute_shop([(equip_reset, 1), (mystic, 1)]))
        self.assertIn("swipe", [a[1] for a in task.device.actions])
        self.assertIn("BUY_CONFIRM_SINGLE", [a[1] for a in task.device.actions])
        self.assertEqual(task.config.KnightsShopRuntime_Purchases[mystic.option]["purchased"], 1)
        self.assertNotIn(equip_reset.option, task.config.KnightsShopRuntime_Purchases)

        # Case 2: persistently unreadable armband balance (None) skips after bounded settled frames
        # WITHOUT recording completion, then scrolls to buy MysticMedals on page 2.
        frames_unreadable = (
            [p1] * (KnightsShop.UNREADABLE_BALANCE_SKIP_FRAMES + 4)
            + [p2] * 3
            + [popup_frame(1, 1, multi=False)] * 4
            + [p2_done] * 4
        )
        with ControlledClock() as clock:
            task = replay_task(frames_unreadable, clock)
            task.config.Emulator_PackageName = "OVERSEA-Play"
            task.config.Scheduler_ServerUpdate = "18:00"
            task.config.KnightsShopRuntime_Purchases = {}
            task._balance = lambda item: None if item.currency == "armband" else 12180
            self.assertTrue(task._execute_shop([(equip_reset, 1), (mystic, 1)]))
        self.assertIn("swipe", [a[1] for a in task.device.actions])
        self.assertEqual(task.config.KnightsShopRuntime_Purchases[mystic.option]["purchased"], 1)
        self.assertNotIn(equip_reset.option, task.config.KnightsShopRuntime_Purchases)

        # Case 3: transient 3-frame unreadable balance recovers on frame 4 and buys normally.
        p1_done = shop_frame(view=1, left=True)
        p1_done["cards"] = {equip_reset.option: (0, False, None)}
        transient_frames = [p1] * 8 + [popup_frame(1, 1, multi=False)] * 4 + [p1_done] * 4
        with ControlledClock() as clock:
            task = replay_task(transient_frames, clock)
            task.config.Emulator_PackageName = "OVERSEA-Play"
            task.config.Scheduler_ServerUpdate = "18:00"
            task.config.KnightsShopRuntime_Purchases = {}
            bal_seq = iter([None, None, None, 500, 500, 500, 500])
            task._balance = lambda _item: next(bal_seq, 500)
            self.assertTrue(task._execute_shop([(equip_reset, 1)]))
        self.assertEqual(task.config.KnightsShopRuntime_Purchases[equip_reset.option]["purchased"], 1)

    def test_unreadable_card_price_bounded_skip_unblocks_next_page_without_recording_completion(self):
        from tests.knights.test_shop import popup_frame, replay_task, shop_frame

        acc_reset = next(
            item for item in KNIGHTS_SHOP_ITEMS if item.option == "KnightsShopMonthly_AccessoryResetStone"
        )
        mystic = next(
            item for item in KNIGHTS_SHOP_ITEMS if item.option == "KnightsShopWeekly_MysticMedals"
        )

        p1 = shop_frame(view=1, left=True)
        p1["cards"] = {acc_reset.option: (1, True, None)}
        p2 = shop_frame(view=2, left=False)
        p2["cards"] = {mystic.option: (1, True, 200)}
        p2_done = shop_frame(view=2, left=False)
        p2_done["cards"] = {mystic.option: (0, False, None)}
        frames = (
            [p1] * (KnightsShop.UNREADABLE_PRICE_SKIP_FRAMES + 4)
            + [p2] * 3
            + [popup_frame(1, 1, multi=False)] * 4
            + [p2_done] * 4
        )
        with ControlledClock() as clock:
            task = replay_task(frames, clock)
            task.config.Emulator_PackageName = "OVERSEA-Play"
            task.config.Scheduler_ServerUpdate = "18:00"
            task.config.KnightsShopRuntime_Purchases = {}
            self.assertTrue(task._execute_shop([(acc_reset, 1), (mystic, 1)]))
        self.assertIn("swipe", [a[1] for a in task.device.actions])
        self.assertEqual(task.config.KnightsShopRuntime_Purchases[mystic.option]["purchased"], 1)
        self.assertNotIn(acc_reset.option, task.config.KnightsShopRuntime_Purchases)

    def test_card_currency_icon_matches_subpixel_shifted_armband_and_enforces_exclusivity(self):
        import cv2

        price_area = (323, 601, 482, 630)
        armband_tpl = next(iter(CURRENCIES["armband"].iter_buttons())).image
        crest_tpl = next(iter(CURRENCIES["crest"].iter_buttons())).image
        ah, aw = armband_tpl.shape[:2]
        ch, cw = crest_tpl.shape[:2]

        # Simulate subpixel horizontal shift + slight blur matching real AccessoryResetStone (~0.80 score).
        shifted = cv2.warpAffine(
            armband_tpl,
            np.array([[1.0, 0.0, 0.5], [0.0, 1.0, 0.5]], dtype=np.float32),
            (aw, ah),
            flags=cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_REPLICATE,
        )
        img = np.full((720, 1280, 3), (25, 60, 34), dtype=np.uint8)
        img[603 : 603 + ah, 370 : 370 + aw] = shifted

        task = KnightsShop.__new__(KnightsShop)
        task.device = SimpleNamespace(image=img)
        self.assertIsNotNone(task._card_currency_icon_area("armband", price_area))
        self.assertIsNone(task._card_currency_icon_area("crest", price_area))
        self.assertIsNone(task._card_currency_icon_area("proof", price_area))

        # Ambiguous dual-currency price bar must be rejected by cross-currency exclusivity.
        ambiguous = img.copy()
        ambiguous[604 : 604 + ch, 420 : 420 + cw] = crest_tpl
        task.device = SimpleNamespace(image=ambiguous)
        self.assertIsNone(task._card_currency_icon_area("armband", price_area))
        self.assertIsNone(task._card_currency_icon_area("crest", price_area))


if __name__ == "__main__":
    unittest.main()

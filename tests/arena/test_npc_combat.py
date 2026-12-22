"""NPC round regressions: stale controls do not undo a pending battle."""

import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from module.config import server
from module.config.config import TaskEnd
from module.config.config_generated import GeneratedConfig
from module.exception import SessionInterrupted, SessionRecoveryFailed
from module.session import recover_session, session_recovery_scope
from tasks.arena.unequipped_popup import (
    ARENA_UNEQUIPPED_POPUP_CONFIRM_DEFAULT,
    ARENA_UNEQUIPPED_POPUP_DONT_SHOW_DEFAULT,
    contains_forbidden_spending_text,
    find_cancel_button_area,
    find_dont_show_button_area,
    find_popup_confirm_button_area,
    is_unequipped_hero_popup_text,
)
from tests.support.arena import ArenaReplay
from tests.support.interaction import scene
from tests.support.offline import ControlledClock


class NpcCombatReplayTests(unittest.TestCase):
    def setUp(self):
        server.set_lang('global_cn')
        self.clock = ControlledClock()
        self.clock.__enter__()
        self.addCleanup(self.clock.__exit__, None, None, None)

    def disconnect_replay(self, frames, count):
        replay = ArenaReplay(frames, self.clock)
        replay.task.config.Arena_NPCCombatCount = count

        def network_error():
            if replay.frame.get("disconnect"):
                raise SessionInterrupted("network")
            return False

        def enter_arena(skip_first_screenshot):
            self.assertFalse(skip_first_screenshot)
            replay.screenshot()
            self.assertTrue(replay.home_ready())
            return "entered"

        replay.task.handle_network_error = network_error
        replay.task.arena_goto = Mock(side_effect=enter_arena)
        return replay

    @patch("tasks.arena.npc_combat.recover_session")
    def test_disconnect_after_start_stops_unconfirmed_batch(self, recover):
        prepare = scene("BATTLE_START", "FAST_BATTLE_ON", fresh_flags=(3, 5))
        for failed_login in (False, True):
            with self.subTest(failed_login=failed_login):
                r = self.disconnect_replay([
                    prepare, prepare, scene(disconnect=True, home_ready=True),
                    scene(home_ready=True, fresh_flags=(2, 5)),
                ], count=3)
                r.task.config.Arena_NPCCombat = True
                r.task._update_arena_dashboard_snapshot = Mock()
                recover.reset_mock()
                if failed_login:
                    recover.side_effect = SessionRecoveryFailed("login failed")
                    with self.assertRaises(SessionRecoveryFailed):
                        r.task.run()
                else:
                    self.assertFalse(r.task.run())
                recover.assert_called_once_with(r.task.config, r)
                self.assertEqual(r.actions, [(1, "BATTLE_START")])
                self.assertEqual(r.task._arena_npc_completed_rounds, 0)
                self.assertEqual(r.flags.value, 3 if failed_login else 2)
                r.task._consume_stored_arena_flags.assert_not_called()
                r.task.config.task_delay.assert_called_once_with(server_update=True)

        # A completed first round would normally wake MissionReward. The next
        # start loses the session and login postpones both tasks for maintenance.
        r = self.disconnect_replay([
            prepare, prepare, scene("FAST_BATTLE_RESULT_CONFIRM"), scene(home_ready=True),
            prepare, prepare, scene(disconnect=True),
        ], count=3)
        config = r.task.config
        config.Arena_NPCCombat = True
        r.task._update_arena_dashboard_snapshot = Mock()
        next_arena = datetime.now() + timedelta(hours=2)
        next_reward = next_arena + timedelta(seconds=1)

        def maintenance():
            config.cross_set("Arena.Scheduler.NextRun", next_arena)
            config.cross_set("MissionReward.Scheduler.NextRun", next_reward)
            raise TaskEnd("server under maintenance")

        recover.side_effect = recover_session
        with patch("tasks.login.login.Login") as login, session_recovery_scope(), patch(
            "tasks.arena.arena.should_schedule_mission_reward", return_value=True,
        ):
            login.return_value.handle_app_login.side_effect = maintenance
            with self.assertRaises(SessionRecoveryFailed) as error:
                r.task.run()
        self.assertIsInstance(error.exception.__cause__, TaskEnd)
        self.assertEqual(r.clicks("BATTLE_START"), [1, 5])
        self.assertEqual(r.task._arena_npc_completed_rounds, 1)
        config.task_delay.assert_not_called()
        config.task_call.assert_not_called()
        self.assertEqual(config.cross_get("Arena.Scheduler.NextRun"), next_arena)
        self.assertEqual(config.cross_get("MissionReward.Scheduler.NextRun"), next_reward)

    @patch("tasks.arena.npc_combat.recover_session")
    def test_disconnect_after_result_preserves_completed_rounds_and_live_balance(self, recover):
        prepare = scene("BATTLE_START", "FAST_BATTLE_ON", fresh_flags=(5, 5))
        result, home = scene("FAST_BATTLE_RESULT_CONFIRM"), scene(home_ready=True)
        r = self.disconnect_replay([
            prepare, prepare, result, home, prepare, prepare, result,
            scene(disconnect=True), scene(home_ready=True, fresh_flags=(3, 5)),
            prepare, prepare, result, home,
        ], count=3)
        self.assertTrue(r.task._run_npc_combat())
        recover.assert_called_once_with(r.task.config, r)
        self.assertEqual(r.clicks("BATTLE_START"), [1, 5, 10])
        self.assertEqual(r.task._arena_npc_completed_rounds, 3)
        self.assertEqual(r.task._consume_stored_arena_flags.call_count, 2)
        self.assertEqual(r.flags.value, 2)

    @patch("tasks.arena.npc_combat.recover_session")
    def test_disconnect_before_start_resumes_from_verified_arena(self, recover):
        prepare = scene("BATTLE_START", "FAST_BATTLE_ON", fresh_flags=(3, 5))
        result, home = scene("FAST_BATTLE_RESULT_CONFIRM"), scene(home_ready=True)
        r = self.disconnect_replay([
            prepare, prepare, result, home, scene(disconnect=True),
            scene(home_ready=True, fresh_flags=(1, 5)), prepare, prepare, result, home,
        ], count=3)
        self.assertTrue(r.task._run_npc_combat())
        recover.assert_called_once_with(r.task.config, r)
        self.assertEqual(r.clicks("BATTLE_START"), [1, 7])
        self.assertEqual(r.task._arena_npc_completed_rounds, 2)
        self.assertEqual(r.flags.value, 0)

    def test_captured_zero_flags_override_stale_positive_at_task_start(self):
        for mode in ('Daily', 'Burnout'):
            with self.subTest(mode=mode):
                r = ArenaReplay([
                    scene(fixture='20261021-001015-030', flags=(9, 5)),
                ], self.clock)
                r.task.config.Arena_BurnoutMode = mode
                r.task.config.Arena_NPCCombatCount = 5
                self.assertTrue(r.task._run_npc_combat())
                self.assertEqual((r.flags.value, r.flags.total), (0, 5))
                self.assertEqual(r.task._ocr_arena_flag_status.call_count, 1)
                self.assertEqual(r.actions, [])
                self.assertEqual(r.task._arena_npc_completed_rounds, 0)
                r.task._consume_stored_arena_flags.assert_not_called()

    def test_first_preparation_zero_flags_never_start_battle(self):
        home = scene('NPC_OPPONENT', 'CHALLENGE', challenge_ready=True,
                     flags=(9, 5), fresh_flags=(2, 5))
        empty = scene(fixture='20261021-001015-030')
        r = ArenaReplay([home, home, empty, empty], self.clock)
        r.task.config.Arena_NPCCombatCount = 5
        self.assertTrue(r.task._run_npc_combat())
        self.assertEqual(r.actions, [(1, 'CHALLENGE')])
        self.assertEqual(r.task._ocr_arena_flag_status.call_count, 2)
        self.assertEqual(r.flags.value, 0)
        self.assertEqual(r.task._arena_npc_completed_rounds, 0)
        r.task._consume_stored_arena_flags.assert_not_called()

    def test_unknown_flag_checks_do_not_reuse_cached_balance(self):
        for fail_at_entry in (True, False):
            with self.subTest(fail_at_entry=fail_at_entry):
                home = scene('NPC_OPPONENT', 'CHALLENGE', challenge_ready=True,
                             flags=(9, 5), fresh_flags=None if fail_at_entry else (2, 5))
                unknown = scene('BATTLE_START', 'FAST_BATTLE_ON', fresh_flags=None)
                r = ArenaReplay([home, home, unknown, unknown], self.clock)
                self.assertFalse(r.task._run_npc_combat())
                self.assertEqual(r.clicks('BATTLE_START'), [])
                self.assertEqual(r.task._ocr_arena_flag_status.call_count, 1 if fail_at_entry else 2)
                self.assertEqual(r.flags.value, 9 if fail_at_entry else 2)
                self.assertEqual(r.task._arena_npc_completed_rounds, 0)
                r.task._consume_stored_arena_flags.assert_not_called()

    def test_fresh_positive_flags_override_stale_zero(self):
        prepare = scene('BATTLE_START', 'FAST_BATTLE_ON', flags=(0, 5), fresh_flags=(2, 5))
        r = ArenaReplay([prepare, prepare, scene('FAST_BATTLE_RESULT_CONFIRM'),
                         scene(home_ready=True)], self.clock)
        r.task.config.Arena_NPCCombatCount = 1
        self.assertTrue(r.task._run_npc_combat())
        self.assertEqual(r.actions, [(1, 'BATTLE_START'), (2, 'FAST_BATTLE_RESULT_CONFIRM')])
        self.assertEqual(r.task._ocr_arena_flag_status.call_count, 2)
        self.assertEqual(r.task._arena_npc_completed_rounds, 1)
        self.assertEqual(r.flags.value, 1)

    def test_only_first_preparation_reads_flags_during_toggles_and_later_rounds(self):
        off = scene('BATTLE_START', 'FAST_BATTLE_OFF', fresh_flags=(3, 5))
        on = scene('BATTLE_START', 'FAST_BATTLE_ON', fresh_flags=(3, 5))
        later = scene('BATTLE_START', 'FAST_BATTLE_ON', fresh_flags=None)
        result, home = scene('FAST_BATTLE_RESULT_CONFIRM'), scene(home_ready=True)
        r = ArenaReplay([off] * 5 + [on, result, home, later, later, result, home], self.clock)
        r.task.config.Arena_NPCCombatCount = 2
        self.assertTrue(r.task._run_npc_combat())
        self.assertEqual(r.task._ocr_arena_flag_status.call_count, 2)
        self.assertEqual(r.clicks('BATTLE_START'), [5, 9])
        self.assertEqual(r.task._arena_npc_completed_rounds, 2)
        self.assertEqual(r.task._consume_stored_arena_flags.call_count, 2)
        self.assertEqual(r.flags.value, 1)

    def test_first_preparation_lower_balance_limits_remaining_rounds(self):
        for mode in ('Daily', 'Burnout'):
            with self.subTest(mode=mode):
                initial = scene('BATTLE_START', 'FAST_BATTLE_ON', fresh_flags=(3, 5))
                prepare = scene('BATTLE_START', 'FAST_BATTLE_ON', fresh_flags=(1, 5))
                r = ArenaReplay([initial, prepare, scene('FAST_BATTLE_RESULT_CONFIRM'),
                                 scene(home_ready=True)], self.clock)
                r.task.config.Arena_BurnoutMode = mode
                r.task.config.Arena_NPCCombatCount = 3
                self.assertTrue(r.task._run_npc_combat())
                self.assertEqual(r.clicks('BATTLE_START'), [1])
                self.assertEqual(r.task._ocr_arena_flag_status.call_count, 2)
                self.assertEqual(r.task._arena_npc_completed_rounds, 1)
                self.assertEqual(r.flags.value, 0)

    def test_each_task_invocation_rechecks_first_preparation(self):
        prepare = scene('BATTLE_START', 'FAST_BATTLE_ON', fresh_flags=(1, 5))
        home = scene('NPC_OPPONENT', 'CHALLENGE', home_ready=True,
                     challenge_ready=True, fresh_flags=(2, 5))
        next_prepare = scene('BATTLE_START', 'FAST_BATTLE_ON', fresh_flags=(2, 5))
        result = scene('FAST_BATTLE_RESULT_CONFIRM')
        r = ArenaReplay([prepare, prepare, result, home, home,
                         next_prepare, next_prepare, result, scene(home_ready=True)], self.clock)
        r.task.config.Arena_NPCCombatCount = 1
        self.assertTrue(r.task._run_npc_combat())
        self.assertEqual(r.flags.value, 0)
        self.assertTrue(r.task._run_npc_combat())
        self.assertEqual(r.task._ocr_arena_flag_status.call_count, 4)
        self.assertEqual(r.task._arena_npc_completed_rounds, 1)
        self.assertEqual(r.flags.value, 1)
        self.assertEqual(r.clicks('BATTLE_START'), [1, 6])

    def test_captured_fast_round_survives_start_timeout_and_repeated_result(self):
        # The user captures supply all recognition pixels. Repeated observations
        # and the seven-second start delay deliberately reproduce the log's race;
        # they do not claim the manual screenshot timestamps are an input trace.
        r = ArenaReplay([
            scene(fixture='20261015-165556-841'),
            scene(fixture='20261015-165556-841'),
            scene(fixture='20261015-165601-001'),
            scene(fixture='20261015-165601-001'),
            scene(fixture='20261015-165606-908'),
            scene(fixture='20261015-165606-908'),
            scene(fixture='20261015-165612-396', seconds=7),
            scene(fixture='20261015-165612-968'),
            scene(fixture='20261015-165613-439'),
            *[scene(fixture='20261015-165615-527')] * 4,
            *[scene(fixture='20261015-165616-798')] * 2,
            scene(fixture='20261015-165618-643'),
        ], self.clock)
        r.task.config.Arena_NPCCombatCount = 1
        self.assertTrue(r.task._run_npc_combat())
        self.assertEqual(r.clicks('NPC_OPPONENT'), [1])
        self.assertEqual(r.clicks('CHALLENGE'), [2])
        self.assertEqual(r.clicks('BATTLE_START'), [5, 6])
        self.assertEqual(r.clicks('FAST_BATTLE_RESULT_CONFIRM'), [9, 11, 13])
        self.assertEqual(len(r.actions), 7)
        self.assertEqual(r.task._arena_npc_completed_rounds, 1)
        r.task._consume_stored_arena_flags.assert_called_once_with(1)
        self.assertEqual(r.index, 15)

    def test_start_retry_keeps_result_handling_when_challenge_appears_next(self):
        prepare = scene('BATTLE_START', 'FAST_BATTLE_ON')
        r = ArenaReplay([
            prepare, prepare,
            scene('BATTLE_START', 'FAST_BATTLE_ON', seconds=7),
            scene('CHALLENGE'), scene('CHALLENGE'),
            scene('FAST_BATTLE_RESULT_CONFIRM'),
            scene(home_ready=True),
        ], self.clock)
        self.assertEqual(r.task._npc_combat_once(True), 'completed')
        self.assertEqual(r.clicks('BATTLE_START'), [1, 2])
        self.assertEqual(r.clicks('FAST_BATTLE_RESULT_CONFIRM'), [5])
        self.assertEqual(r.clicks('CHALLENGE'), [])
        self.assertEqual(r.index, 6)

    def test_background_npc_and_challenge_never_select_another_opponent(self):
        prepare = scene('BATTLE_START', 'FAST_BATTLE_ON')
        background = scene('NPC_OPPONENT', 'CHALLENGE', challenge_ready=True)
        r = ArenaReplay([prepare, prepare] + [background] * 14 + [
            scene('FAST_BATTLE_RESULT_CONFIRM'), scene(home_ready=True),
        ], self.clock)
        self.assertEqual(r.task._npc_combat_once(True), 'completed')
        self.assertEqual(r.actions, [(1, 'BATTLE_START'), (16, 'FAST_BATTLE_RESULT_CONFIRM')])
        self.assertEqual(r.index, 17)

    def test_start_click_retries_only_after_pending_interval(self):
        prepare = scene('BATTLE_START', 'FAST_BATTLE_ON')
        r = ArenaReplay([prepare] * 20 + [scene('FAST_BATTLE_RESULT_CONFIRM'),
                                       scene(home_ready=True)], self.clock)
        self.assertEqual(r.task._npc_combat_once(True), 'completed')
        r.assert_retried(self, 'BATTLE_START', 6)
        self.assertEqual(len(r.clicks('BATTLE_START')), 2)
        self.assertEqual(r.clicks('FAST_BATTLE_RESULT_CONFIRM'), [20])

    def test_result_retries_until_home_without_starting_again(self):
        prepare = scene('BATTLE_START', 'FAST_BATTLE_ON')
        result = scene('FAST_BATTLE_RESULT_CONFIRM')
        r = ArenaReplay([prepare, prepare] + [result] * 10 + [
            scene('BATTLE_START', 'FAST_BATTLE_ON', seconds=8),
            scene('CHALLENGE'), scene(home_ready=True),
        ], self.clock)
        self.assertEqual(r.task._npc_combat_once(True), 'completed')
        r.assert_retried(self, 'FAST_BATTLE_RESULT_CONFIRM', 0.8)
        self.assertEqual(r.clicks('BATTLE_START'), [1])
        self.assertEqual(r.clicks('CHALLENGE'), [])
        self.assertEqual(r.index, 14)

    def test_return_home_can_complete_when_result_frame_was_missed(self):
        prepare = scene('BATTLE_START', 'FAST_BATTLE_ON')
        r = ArenaReplay([prepare, prepare, scene('CHALLENGE'), scene(home_ready=True)], self.clock)
        self.assertEqual(r.task._npc_combat_once(True), 'completed')
        self.assertEqual(r.actions, [(1, 'BATTLE_START')])
        self.assertEqual(r.index, 3)

    def test_normal_battle_auto_toggle_and_result_keep_round_state(self):
        prepare = scene('BATTLE_START', 'FAST_BATTLE_OFF')
        fighting = scene('OPPONENT', 'AUTO_FIGHT_EXIST')
        r = ArenaReplay([prepare, prepare] + [fighting] * 12 + [
            scene('AUTO_FIGHT_EXIST'), scene('AUTO_BATTLE_RESULT_CONFIRM'),
            scene(home_ready=True),
        ], self.clock)
        self.assertEqual(r.task._npc_combat_once(False), 'completed')
        r.assert_retried(self, 'AUTO_FIGHT', 2)
        self.assertEqual(r.clicks('BATTLE_START'), [1])
        self.assertEqual(r.clicks('AUTO_BATTLE_RESULT_CONFIRM'), [15])
        self.assertEqual(r.clicks('FAST_BATTLE_ON'), [])

    def test_fast_lock_and_zero_remaining_fall_back_to_normal(self):
        for button, counter in [('FAST_BATTLE_LOCKED', (0, 10, 10)),
                                ('FAST_BATTLE_OFF', (0, 10, 10))]:
            with self.subTest(button=button):
                prepare = scene('BATTLE_START', button, fast_times=counter)
                r = ArenaReplay([prepare, prepare, scene('AUTO_BATTLE_RESULT_CONFIRM'),
                                 scene(home_ready=True)], self.clock)
                self.assertEqual(r.task._npc_combat_once(True), 'completed')
                self.assertEqual(r.actions, [(1, 'BATTLE_START'), (2, 'AUTO_BATTLE_RESULT_CONFIRM')])

    def test_repeated_result_counts_and_consumes_one_round(self):
        prepare = scene('BATTLE_START', 'FAST_BATTLE_ON')
        r = ArenaReplay([prepare, prepare] + [scene('FAST_BATTLE_RESULT_CONFIRM')] * 8
                        + [scene(home_ready=True)], self.clock)
        r.task.config.Arena_NPCCombatCount = 1
        self.assertTrue(r.task._run_npc_combat())
        self.assertEqual(r.task._arena_npc_completed_rounds, 1)
        r.task._consume_stored_arena_flags.assert_called_once_with(1)
        self.assertEqual(r.clicks('BATTLE_START'), [1])
        self.assertEqual(r.index, 10)


class ArenaUnequippedHeroPopupTests(unittest.TestCase):
    def setUp(self):
        server.set_lang('global_cn')
        self.clock = ControlledClock()
        self.clock.__enter__()
        self.addCleanup(self.clock.__exit__, None, None, None)

    @staticmethod
    def ocr_box(text, box):
        return SimpleNamespace(ocr_text=text, box=box)

    def _wire_popup_replay(self, frames, *, ignore_popup=None):
        replay = ArenaReplay(frames, self.clock)
        task = replay.task
        if ignore_popup is not None:
            task.config.Arena_IgnoreUngearedHeroPopup = ignore_popup
        task.handle_popup_cancel = lambda interval=2: task.appear_then_click(
            __import__('tasks.base.assets.assets_base_popup', fromlist=['POPUP_CANCEL']).POPUP_CANCEL,
            interval=interval,
        )
        task._ocr_arena_popup_boxes = lambda: replay.frame.get('ocr_boxes', [])
        return replay

    def test_ignore_ungeared_hero_popup_default_is_false_and_preserves_safe_stop(self):
        self.assertIs(GeneratedConfig.Arena_IgnoreUngearedHeroPopup, False)
        popup_boxes = [
            self.ocr_box('未配戴装备的英雄', (513, 137, 769, 172)),
            self.ocr_box('队伍内包含未配戴装备的英雄。', (440, 260, 840, 290)),
            self.ocr_box('点击不再显示按钮，今日内将不再显示弹窗，并开始战斗。', (360, 360, 920, 395)),
            self.ocr_box('取消', (390, 540, 460, 570)),
            self.ocr_box('确认', (604, 540, 674, 572)),
            self.ocr_box('不再显示', (815, 540, 895, 572)),
        ]
        prepare = scene('BATTLE_START', 'FAST_BATTLE_ON')
        # 3-button popup stays visible until timeout when switch is default False.
        popup = scene(ocr_boxes=popup_boxes, seconds=0.5)
        replay = self._wire_popup_replay([prepare, prepare] + [popup] * 365, ignore_popup=None)
        replay.guards = False
        self.assertFalse(replay.task._arena_ignore_ungeared_hero_popup_enabled())
        self.assertEqual(replay.task._npc_combat_once(True), 'failed')
        self.assertEqual(replay.clicks('ARENA_UNEQUIPPED_POPUP_DONT_SHOW'), [])
        self.assertEqual(replay.clicks('ARENA_UNEQUIPPED_POPUP_CONFIRM'), [])
        self.assertEqual(replay.clicks('POPUP_CONFIRM'), [])

    def test_ignore_ungeared_hero_popup_false_keeps_original_cancel_path_for_two_button_popup(self):
        popup_boxes = [
            self.ocr_box('存在未佩戴装备的英雄', (430, 260, 820, 292)),
            self.ocr_box('确认', (725, 460, 775, 488)),
        ]
        prepare = scene('BATTLE_START', 'FAST_BATTLE_ON', flags=(1, 5), fresh_flags=(0, 5))
        popup = scene(
            'POPUP_CANCEL', 'POPUP_CONFIRM',
            ocr_boxes=popup_boxes,
            flags=(0, 5), fresh_flags=(0, 5),
        )
        replay = self._wire_popup_replay(
            [prepare, prepare, popup, scene(flags=(0, 5), fresh_flags=(0, 5))],
            ignore_popup=False,
        )
        self.assertEqual(replay.task._npc_combat_once(True), 'exhausted')
        self.assertEqual(replay.clicks('POPUP_CONFIRM'), [])
        self.assertEqual(replay.clicks('ARENA_UNEQUIPPED_POPUP_DONT_SHOW'), [])
        self.assertEqual(replay.clicks('POPUP_CANCEL'), [2])

    def test_popup_text_classifier_matches_unequipped_variants_and_rejects_spending(self):
        positive_cases = (
            ['存在未配戴装备的英雄', '确定要开始战斗吗？', '今日不再显示'],
            ['队伍中有未佩戴装备的英雄，是否继续战斗？', '不再提示'],
            ['隊伍中存在未配戴裝備的英雄', '今日不再顯示'],
            ['There is a Hero with unequipped gear. Proceed?', 'Do not show again today'],
            ['Your team has a hero without equipment.', "Don't show again"],
        )
        for texts in positive_cases:
            with self.subTest(positive=texts):
                self.assertFalse(contains_forbidden_spending_text(texts))
                self.assertTrue(is_unequipped_hero_popup_text(texts))

        spending_cases = (
            ['竞技场旗帜不足，是否消耗30天空石购买？'],
            ['是否使用天空石补充旗帜？'],
            ['前往商店购买旗帜'],
            ['消耗钻石补充体力'],
            ['消耗红宝石补充旗帜'],
            ['使用紅寶石購買旗幟'],
            ['使用生命之叶补充'],
            ['使用友情点数购买'],
            ['競技場旗幟不足，要使用天空石購買嗎？'],
            ['Not enough flags. Buy with 30 Skystones?'],
            ['Refill Arena Flags from Shop using Diamonds'],
            ['Spend 30 Ruby to continue'],
            ['Spend 30 Rubies to continue'],
            ['Use 30 Gems to refill'],
            # Adversarial mixed text must still be rejected by spending exclusion.
            ['存在未佩戴装备的英雄，消耗天空石购买'],
            ['未配戴装备的英雄', '红宝石'],
            ['Hero with unequipped gear', 'gem'],
            ['未配戴装备', '商店', '补充'],
        )
        for texts in spending_cases:
            with self.subTest(spending=texts):
                self.assertTrue(contains_forbidden_spending_text(texts))
                self.assertFalse(is_unequipped_hero_popup_text(texts))

        unknown_cases = (
            [],
            ['网络连接异常，请重试'],
            ['是否确认退出竞技场？'],
            ['Confirm action?'],
        )
        for texts in unknown_cases:
            with self.subTest(unknown=texts):
                self.assertFalse(is_unequipped_hero_popup_text(texts))

    def test_three_button_locators_match_live_layout_and_ignore_body_hint(self):
        # Exact live 1280x720 capture layout from global_cn Origin 8.8.
        boxes = [
            self.ocr_box('未配戴装备的英雄', (513, 137, 769, 172)),
            self.ocr_box('队伍内包含未配戴装备的英雄。', (440, 260, 840, 290)),
            self.ocr_box('确定要用这个队伍开始战斗吗？', (440, 300, 840, 330)),
            self.ocr_box('点击不再显示按钮，今日内将不再显示弹窗，并开始战斗。', (360, 360, 920, 395)),
            self.ocr_box('取消', (390, 540, 460, 570)),
            self.ocr_box('确认', (604, 540, 674, 572)),
            self.ocr_box('不再显示', (815, 540, 895, 572)),
        ]
        dont_show = find_dont_show_button_area(boxes)
        self.assertEqual(dont_show, (815, 540, 895, 572))

        confirm = find_popup_confirm_button_area(boxes)
        self.assertEqual(confirm, (604, 540, 674, 572))

        # Body hint mentioning '不再显示' above the button row must not be picked as button.
        hint_only = [self.ocr_box('不再显示', (500, 360, 600, 395))]
        self.assertIsNone(find_dont_show_button_area(hint_only))
        # Left-side confirm-like text must never be treated as the confirm button.
        self.assertIsNone(
            find_popup_confirm_button_area([self.ocr_box('确认', (400, 540, 460, 570))])
        )

    def test_arena_unequipped_three_button_popup_clicks_dont_show_once_to_start(self):
        # 3-button layout does NOT match 2-button POPUP_CANCEL / POPUP_CONFIRM templates.
        popup_boxes = [
            self.ocr_box('未配戴装备的英雄', (513, 137, 769, 172)),
            self.ocr_box('队伍内包含未配戴装备的英雄。', (440, 260, 840, 290)),
            self.ocr_box('点击不再显示按钮，今日内将不再显示弹窗，并开始战斗。', (360, 360, 920, 395)),
            self.ocr_box('取消', (390, 540, 460, 570)),
            self.ocr_box('确认', (604, 540, 674, 572)),
            self.ocr_box('不再显示', (815, 540, 895, 572)),
        ]
        prepare = scene('BATTLE_START', 'FAST_BATTLE_ON')
        popup = scene(ocr_boxes=popup_boxes, seconds=1.1)
        replay = self._wire_popup_replay([
            prepare,
            prepare,
            popup,  # probe triggers -> single click on 不再显示 (855, 556)
            scene('FAST_BATTLE_RESULT_CONFIRM'),
            scene(home_ready=True),
        ], ignore_popup=True)
        self.assertEqual(replay.task._npc_combat_once(True), 'completed')
        self.assertEqual(replay.clicks('BATTLE_START'), [1])
        self.assertEqual(replay.clicks('ARENA_UNEQUIPPED_POPUP_DONT_SHOW'), [2])
        self.assertEqual(replay.clicks('ARENA_UNEQUIPPED_POPUP_CONFIRM'), [])
        self.assertEqual(replay.clicks('POPUP_CONFIRM'), [])
        self.assertEqual(replay.clicks('POPUP_CANCEL'), [])
        self.assertEqual(replay.clicks('FAST_BATTLE_RESULT_CONFIRM'), [3])

    def test_arena_unequipped_popup_uses_default_dont_show_when_hint_present(self):
        popup_boxes = [
            self.ocr_box('未配戴装备的英雄', (513, 137, 769, 172)),
            self.ocr_box('点击不再显示按钮，今日内将不再显示弹窗，并开始战斗。', (360, 360, 920, 395)),
            self.ocr_box('取消', (390, 540, 460, 570)),
            self.ocr_box('确认', (604, 540, 674, 572)),
        ]
        prepare = scene('BATTLE_START', 'FAST_BATTLE_ON')
        popup = scene(ocr_boxes=popup_boxes, seconds=1.1)
        clicked_buttons = []
        replay = self._wire_popup_replay([
            prepare,
            prepare,
            popup,
            scene('FAST_BATTLE_RESULT_CONFIRM'),
            scene(home_ready=True),
        ], ignore_popup=True)
        orig_click = replay.click

        def capture_click(button):
            clicked_buttons.append(button)
            orig_click(button)

        replay.click = capture_click
        self.assertEqual(replay.task._npc_combat_once(True), 'completed')
        dont_show_btns = [b for b in clicked_buttons if b.name == 'ARENA_UNEQUIPPED_POPUP_DONT_SHOW']
        self.assertEqual(len(dont_show_btns), 1)
        self.assertEqual(dont_show_btns[0].area, ARENA_UNEQUIPPED_POPUP_DONT_SHOW_DEFAULT)

    def test_arena_unequipped_popup_falls_back_to_confirm_when_no_dont_show(self):
        popup_boxes = [
            self.ocr_box('There is a Hero with unequipped gear.', (390, 265, 890, 295)),
            self.ocr_box('Cancel', (490, 462, 570, 492)),
            self.ocr_box('Confirm', (710, 462, 795, 492)),
        ]
        prepare = scene('BATTLE_START', 'FAST_BATTLE_ON')
        en_popup = scene(ocr_boxes=popup_boxes, seconds=1.1)
        replay = self._wire_popup_replay([
            prepare,
            prepare,
            en_popup,  # no 不再显示 -> fallback to OCR Confirm
            scene('FAST_BATTLE_RESULT_CONFIRM'),
            scene(home_ready=True),
        ], ignore_popup=True)
        self.assertEqual(replay.task._npc_combat_once(True), 'completed')
        self.assertEqual(replay.clicks('ARENA_UNEQUIPPED_POPUP_DONT_SHOW'), [])
        self.assertEqual(replay.clicks('ARENA_UNEQUIPPED_POPUP_CONFIRM'), [2])
        self.assertEqual(replay.clicks('POPUP_CANCEL'), [])

    def test_arena_unequipped_popup_falls_back_to_default_confirm_639_556_when_ocr_misses_buttons(self):
        popup_boxes = [
            self.ocr_box('未配戴装备的英雄', (513, 137, 769, 172)),
            self.ocr_box('队伍内包含未配戴装备的英雄。', (440, 260, 840, 290)),
        ]
        prepare = scene('BATTLE_START', 'FAST_BATTLE_ON')
        popup = scene(ocr_boxes=popup_boxes, seconds=1.1)
        clicked_buttons = []
        replay = self._wire_popup_replay([
            prepare,
            prepare,
            popup,
            scene('FAST_BATTLE_RESULT_CONFIRM'),
            scene(home_ready=True),
        ], ignore_popup=True)
        orig_click = replay.click

        def capture_click(button):
            clicked_buttons.append(button)
            orig_click(button)

        replay.click = capture_click
        self.assertEqual(replay.task._npc_combat_once(True), 'completed')
        confirm_btns = [b for b in clicked_buttons if b.name == 'ARENA_UNEQUIPPED_POPUP_CONFIRM']
        self.assertEqual(len(confirm_btns), 1)
        self.assertEqual(confirm_btns[0].area, ARENA_UNEQUIPPED_POPUP_CONFIRM_DEFAULT)

    def test_arena_unequipped_popup_waiting_interval_suppresses_cancel(self):
        popup_boxes = [
            self.ocr_box('存在未佩戴装备的英雄', (430, 260, 820, 292)),
            self.ocr_box('确认', (725, 460, 775, 488)),
        ]
        prepare = scene('BATTLE_START', 'FAST_BATTLE_ON')
        popup = scene('POPUP_CANCEL', 'POPUP_CONFIRM', ocr_boxes=popup_boxes, seconds=0.4)
        replay = self._wire_popup_replay([
            prepare,
            prepare,
            popup,  # clicks POPUP_CONFIRM
            popup,  # 0.4s later: waiting on interval, must NOT fall through to POPUP_CANCEL
            scene('FAST_BATTLE_RESULT_CONFIRM'),
            scene(home_ready=True),
        ], ignore_popup=True)
        self.assertEqual(replay.task._npc_combat_once(True), 'completed')
        self.assertEqual(replay.clicks('POPUP_CONFIRM'), [2])
        self.assertEqual(replay.clicks('POPUP_CANCEL'), [])

    def test_arena_skystone_purchase_popup_is_strictly_rejected_and_cancelled(self):
        spending_variants = (
            '竞技场旗帜不足，消耗30天空石购买？',
            '是否前往商店使用钻石补充旗帜？',
            'Not enough flags. Purchase 5 flags for 30 Skystones?',
            '未佩戴装备的英雄，消耗天空石购买',
        )
        for text in spending_variants:
            with self.subTest(text=text):
                spending_boxes = [
                    self.ocr_box(text, (390, 270, 890, 305)),
                    self.ocr_box('不再显示', (815, 540, 895, 572)),
                ]
                prepare = scene('BATTLE_START', 'FAST_BATTLE_ON', flags=(1, 5), fresh_flags=(0, 5))
                spending_popup = scene(
                    'POPUP_CANCEL', 'POPUP_CONFIRM',
                    ocr_boxes=spending_boxes,
                    flags=(0, 5), fresh_flags=(0, 5),
                )
                replay = self._wire_popup_replay([
                    prepare,
                    prepare,
                    spending_popup,
                    scene(flags=(0, 5), fresh_flags=(0, 5)),
                    scene(flags=(0, 5), fresh_flags=(0, 5)),
                ], ignore_popup=True)
                self.assertEqual(replay.task._npc_combat_once(True), 'exhausted')
                self.assertEqual(replay.clicks('POPUP_CONFIRM'), [])
                self.assertEqual(replay.clicks('ARENA_UNEQUIPPED_POPUP_CONFIRM'), [])
                self.assertEqual(replay.clicks('ARENA_UNEQUIPPED_POPUP_DONT_SHOW'), [])
                self.assertEqual(replay.clicks('POPUP_CANCEL'), [2])

    def test_arena_unequipped_popup_stops_after_bounded_retries(self):
        popup_boxes = [
            self.ocr_box('未配戴装备的英雄', (513, 137, 769, 172)),
            self.ocr_box('不再显示', (815, 540, 895, 572)),
        ]
        prepare = scene('BATTLE_START', 'FAST_BATTLE_ON')
        stuck_popup = scene(ocr_boxes=popup_boxes, seconds=1.2)
        replay = self._wire_popup_replay([prepare, prepare] + [stuck_popup] * 8, ignore_popup=True)
        self.assertEqual(replay.task._npc_combat_once(True), 'failed')
        self.assertEqual(
            len(replay.clicks('ARENA_UNEQUIPPED_POPUP_DONT_SHOW')),
            replay.task.ARENA_UNEQUIPPED_POPUP_MAX_CLICKS,
        )
        self.assertEqual(replay.clicks('POPUP_CANCEL'), [])

    def test_arena_three_button_popup_over_visible_prepare_controls_still_probes_and_clicks_dont_show(self):
        # Under the dimmed modal overlay, BATTLE_START and FAST_BATTLE_ON stay
        # luma-matchable underneath; the probe must still fire and never click
        # BATTLE_START behind the popup.
        popup_boxes = [
            self.ocr_box('未配戴装备的英雄', (513, 137, 769, 172)),
            self.ocr_box('队伍内包含未配戴装备的英雄。', (440, 260, 840, 290)),
            self.ocr_box('点击不再显示按钮，今日内将不再显示弹窗，并开始战斗。', (360, 360, 920, 395)),
            self.ocr_box('取消', (390, 540, 460, 570)),
            self.ocr_box('确认', (604, 540, 674, 572)),
            self.ocr_box('不再显示', (815, 540, 895, 572)),
        ]
        prepare = scene('BATTLE_START', 'FAST_BATTLE_ON')
        popup_with_prepare_underneath = scene(
            'BATTLE_START', 'FAST_BATTLE_ON',
            ocr_boxes=popup_boxes,
            seconds=1.1,
        )
        replay = self._wire_popup_replay([
            prepare,
            prepare,
            popup_with_prepare_underneath,
            scene('FAST_BATTLE_RESULT_CONFIRM'),
            scene(home_ready=True),
        ], ignore_popup=True)
        self.assertEqual(replay.task._npc_combat_once(True), 'completed')
        self.assertEqual(replay.clicks('BATTLE_START'), [1])
        self.assertEqual(replay.clicks('ARENA_UNEQUIPPED_POPUP_DONT_SHOW'), [2])
        self.assertEqual(replay.clicks('POPUP_CANCEL'), [])

    def test_arena_unequipped_popup_shared_throttle_blocks_rapid_candidate_switch(self):
        # Within 1.0s, OCR jitter switching candidate target from 不再显示 to
        # POPUP_CONFIRM (template) must share the same throttle key and wait
        # instead of double-clicking immediately.
        dont_show_boxes = [
            self.ocr_box('未配戴装备的英雄', (513, 137, 769, 172)),
            self.ocr_box('不再显示', (815, 540, 895, 572)),
        ]
        confirm_only_boxes = [
            self.ocr_box('未配戴装备的英雄', (513, 137, 769, 172)),
            self.ocr_box('确认', (725, 460, 775, 488)),
        ]
        prepare = scene('BATTLE_START', 'FAST_BATTLE_ON')
        frame_dont_show = scene(
            'POPUP_CANCEL', 'POPUP_CONFIRM',
            ocr_boxes=dont_show_boxes,
            seconds=0.5,
        )
        frame_jitter_confirm = scene(
            'POPUP_CANCEL', 'POPUP_CONFIRM',
            ocr_boxes=confirm_only_boxes,
            seconds=0.4,
        )
        frame_after_interval = scene(
            'POPUP_CANCEL', 'POPUP_CONFIRM',
            ocr_boxes=confirm_only_boxes,
            seconds=0.7,
        )
        replay = self._wire_popup_replay([
            prepare,
            prepare,
            frame_dont_show,       # clicks ARENA_UNEQUIPPED_POPUP_DONT_SHOW
            frame_jitter_confirm,  # +0.4s (< 1.0s): POPUP_CONFIRM candidate must wait
            frame_after_interval,  # +1.1s (>= 1.0s): shared interval elapsed -> clicks POPUP_CONFIRM
            scene('FAST_BATTLE_RESULT_CONFIRM'),
            scene(home_ready=True),
        ], ignore_popup=True)
        self.assertEqual(replay.task._npc_combat_once(True), 'completed')
        self.assertEqual(replay.clicks('ARENA_UNEQUIPPED_POPUP_DONT_SHOW'), [2])
        self.assertEqual(replay.clicks('POPUP_CONFIRM'), [4])
        self.assertEqual(replay.clicks('ARENA_UNEQUIPPED_POPUP_CONFIRM'), [])
        self.assertEqual(replay.clicks('POPUP_CANCEL'), [])

    def test_find_cancel_button_area_uses_bottom_row_only(self):
        boxes = [
            self.ocr_box('购买旗帜', (576, 143, 704, 180)),
            self.ocr_box('取消', (510, 537, 556, 564)),
            self.ocr_box('购买', (724, 537, 770, 563)),
        ]
        self.assertEqual(find_cancel_button_area(boxes), (510, 537, 556, 564))
        self.assertIsNone(find_cancel_button_area(boxes[:1] + boxes[2:]))
        self.assertIsNone(find_cancel_button_area([
            self.ocr_box('取消', (500, 360, 540, 390)),
            self.ocr_box('提示：点击取消关闭', (390, 540, 460, 570)),
        ]))

    def test_purchase_flag_popup_uses_ocr_cancel_without_start_retry(self):
        popup_boxes = [
            self.ocr_box('购买旗帜', (576, 143, 704, 180)),
            self.ocr_box('取消', (510, 537, 556, 564)),
            self.ocr_box('购买', (724, 537, 770, 563)),
        ]
        prepare = scene('BATTLE_START', 'FAST_BATTLE_ON', flags=(1, 5), fresh_flags=(0, 5))
        popup = scene(
            'BATTLE_START', 'FAST_BATTLE_ON',
            ocr_boxes=popup_boxes,
            flags=(0, 5), fresh_flags=(0, 5),
            seconds=1.2,
        )
        closed = scene(ocr_boxes=[], flags=(0, 5), fresh_flags=(0, 5))
        replay = self._wire_popup_replay(
            [prepare, prepare, popup, closed, closed], ignore_popup=True,
        )
        clicked_buttons = []
        orig_click = replay.click

        def capture_click(button):
            clicked_buttons.append(button)
            orig_click(button)

        replay.click = capture_click
        self.assertEqual(replay.task._npc_combat_once(True), 'exhausted')
        self.assertEqual(replay.clicks('BATTLE_START'), [1])
        self.assertEqual(replay.clicks('ARENA_POPUP_CANCEL_OCR'), [2])
        self.assertEqual(replay.clicks('POPUP_CONFIRM'), [])
        self.assertEqual(replay.clicks('POPUP_CANCEL'), [])
        self.assertEqual(replay.clicks('ARENA_UNEQUIPPED_POPUP_CONFIRM'), [])
        self.assertEqual(replay.clicks('ARENA_UNEQUIPPED_POPUP_DONT_SHOW'), [])
        cancel_buttons = [b for b in clicked_buttons if b.name == 'ARENA_POPUP_CANCEL_OCR']
        self.assertEqual(len(cancel_buttons), 1)
        self.assertEqual(cancel_buttons[0].area, (510, 537, 556, 564))

    def test_purchase_flag_popup_blocks_start_retry_when_probe_disabled(self):
        popup_boxes = [
            self.ocr_box('购买旗帜', (576, 143, 704, 180)),
            self.ocr_box('取消', (510, 537, 556, 564)),
            self.ocr_box('购买', (724, 537, 770, 563)),
        ]
        prepare = scene('BATTLE_START', 'FAST_BATTLE_ON', flags=(1, 5), fresh_flags=(0, 5))
        popup = scene(
            'BATTLE_START', 'FAST_BATTLE_ON',
            ocr_boxes=popup_boxes,
            flags=(0, 5), fresh_flags=(0, 5),
            seconds=1.2,
        )
        closed = scene(ocr_boxes=[], flags=(0, 5), fresh_flags=(0, 5))
        replay = self._wire_popup_replay(
            [prepare, prepare] + [popup] * 5 + [closed] * 3, ignore_popup=False,
        )
        self.assertEqual(replay.task._npc_combat_once(True), 'exhausted')
        self.assertEqual(replay.clicks('BATTLE_START'), [1])
        self.assertEqual(replay.clicks('ARENA_POPUP_CANCEL_OCR'), [6])
        self.assertEqual(replay.clicks('POPUP_CONFIRM'), [])
        self.assertEqual(replay.clicks('POPUP_CANCEL'), [])

    def test_spending_popup_without_safe_cancel_stops_without_clicking(self):
        popup_boxes = [
            self.ocr_box('购买旗帜', (576, 143, 704, 180)),
            self.ocr_box('购买', (724, 537, 770, 563)),
        ]
        prepare = scene('BATTLE_START', 'FAST_BATTLE_ON', flags=(1, 5), fresh_flags=(0, 5))
        popup = scene(
            'BATTLE_START', 'FAST_BATTLE_ON',
            ocr_boxes=popup_boxes,
            flags=(0, 5), fresh_flags=(0, 5),
            seconds=1.2,
        )
        replay = self._wire_popup_replay(
            [prepare, prepare, popup, popup], ignore_popup=True,
        )
        self.assertEqual(replay.task._npc_combat_once(True), 'failed')
        self.assertEqual(replay.clicks('BATTLE_START'), [1])
        self.assertEqual(replay.clicks('ARENA_POPUP_CANCEL_OCR'), [])
        self.assertEqual(replay.clicks('POPUP_CONFIRM'), [])
        self.assertEqual(replay.clicks('ARENA_UNEQUIPPED_POPUP_CONFIRM'), [])

    def test_blocked_probe_reuses_full_ocr_boxes_without_second_detection(self):
        popup_boxes = [
            self.ocr_box('确认', (560, 143, 720, 180)),
            self.ocr_box('将消耗30天空石补充旗帜', (430, 310, 850, 350)),
            self.ocr_box('取消', (510, 537, 556, 564)),
            self.ocr_box('购买', (724, 537, 770, 563)),
        ]
        prepare = scene('BATTLE_START', 'FAST_BATTLE_ON', flags=(1, 5), fresh_flags=(0, 5))
        popup = scene(
            'BATTLE_START', 'FAST_BATTLE_ON',
            ocr_boxes=popup_boxes,
            flags=(0, 5), fresh_flags=(0, 5),
            seconds=1.2,
        )
        closed = scene(ocr_boxes=[], flags=(0, 5), fresh_flags=(0, 5))
        replay = self._wire_popup_replay(
            [prepare, prepare, popup, closed, closed], ignore_popup=True,
        )
        ocr = Mock(side_effect=[popup_boxes, []])
        replay.task._ocr_arena_popup_boxes = ocr
        self.assertEqual(replay.task._npc_combat_once(True), 'exhausted')
        self.assertEqual(ocr.call_count, 2)
        self.assertEqual(replay.clicks('BATTLE_START'), [1])
        self.assertEqual(replay.clicks('ARENA_POPUP_CANCEL_OCR'), [2])

    def test_ndarray_body_spending_popup_blocks_retry_without_probe(self):
        canvas = np.zeros((720, 1280, 3), dtype=np.uint8)
        popup_boxes = [
            self.ocr_box('确认', (560, 143, 720, 180)),
            self.ocr_box('将消耗30天空石补充旗帜', (430, 310, 850, 350)),
            self.ocr_box('取消', (510, 537, 556, 564)),
            self.ocr_box('购买', (724, 537, 770, 563)),
        ]
        prepare = scene(
            'BATTLE_START', 'FAST_BATTLE_ON',
            image=canvas, flags=(1, 5), fresh_flags=(0, 5),
        )
        popup = scene(
            'BATTLE_START', 'FAST_BATTLE_ON',
            image=canvas, ocr_boxes=popup_boxes,
            flags=(0, 5), fresh_flags=(0, 5),
            seconds=1.2,
        )
        closed = scene(
            image=canvas, ocr_boxes=[], flags=(0, 5), fresh_flags=(0, 5),
        )
        replay = self._wire_popup_replay(
            [prepare, prepare] + [popup] * 5 + [closed] * 3,
            ignore_popup=False,
        )
        # Exercise the production ndarray OCR path instead of the replay stub.
        del replay.task._ocr_arena_popup_boxes
        calls = []

        class FakeOcr:
            def __init__(self, button, lang=None, name=None):
                self.name = name

            def detect_and_ocr(self, image):
                calls.append((self.name, image.shape, image.dtype))
                return list(replay.frame.get('ocr_boxes', []))

        with patch('tasks.arena.unequipped_popup.Ocr', FakeOcr):
            self.assertEqual(replay.task._npc_combat_once(True), 'exhausted')
        self.assertTrue(calls)
        self.assertTrue(all(name == 'ArenaUnequippedPopup' for name, _, _ in calls))
        self.assertEqual(replay.clicks('BATTLE_START'), [1])
        self.assertEqual(replay.clicks('ARENA_POPUP_CANCEL_OCR'), [6])
        self.assertEqual(replay.clicks('POPUP_CONFIRM'), [])
        self.assertEqual(replay.clicks('ARENA_UNEQUIPPED_POPUP_CONFIRM'), [])

    def test_cancelled_popup_unconfirmed_returns_failed(self):
        popup_boxes = [
            self.ocr_box('购买旗帜', (576, 143, 704, 180)),
            self.ocr_box('取消', (510, 537, 556, 564)),
            self.ocr_box('购买', (724, 537, 770, 563)),
        ]
        prepare = scene('BATTLE_START', 'FAST_BATTLE_ON', flags=(1, 5), fresh_flags=(0, 5))
        popup = scene(
            'BATTLE_START', 'FAST_BATTLE_ON',
            ocr_boxes=popup_boxes,
            flags=(0, 5), fresh_flags=(0, 5),
            seconds=1.2,
        )
        replay = self._wire_popup_replay(
            [prepare, prepare, popup, popup, popup], ignore_popup=True,
        )
        self.assertEqual(replay.task._npc_combat_once(True), 'failed')
        self.assertEqual(replay.clicks('BATTLE_START'), [1])
        self.assertEqual(replay.clicks('ARENA_POPUP_CANCEL_OCR'), [2, 3])
        self.assertEqual(replay.clicks('POPUP_CONFIRM'), [])
        self.assertEqual(replay.clicks('ARENA_UNEQUIPPED_POPUP_CONFIRM'), [])

    def test_cancelled_popup_closes_after_supplemental_cancel(self):
        popup_boxes = [
            self.ocr_box('购买旗帜', (576, 143, 704, 180)),
            self.ocr_box('取消', (510, 537, 556, 564)),
            self.ocr_box('购买', (724, 537, 770, 563)),
        ]
        prepare = scene('BATTLE_START', 'FAST_BATTLE_ON', flags=(1, 5), fresh_flags=(0, 5))
        popup = scene(
            'BATTLE_START', 'FAST_BATTLE_ON',
            ocr_boxes=popup_boxes,
            flags=(0, 5), fresh_flags=(0, 5),
            seconds=1.2,
        )
        closed = scene(ocr_boxes=[], flags=(0, 5), fresh_flags=(0, 5))
        replay = self._wire_popup_replay(
            [prepare, prepare, popup, popup, closed, closed], ignore_popup=True,
        )
        self.assertEqual(replay.task._npc_combat_once(True), 'exhausted')
        self.assertEqual(replay.clicks('BATTLE_START'), [1])
        self.assertEqual(replay.clicks('ARENA_POPUP_CANCEL_OCR'), [2, 3])

    def test_cancelled_popup_positive_flags_is_reported_as_failed(self):
        popup_boxes = [
            self.ocr_box('购买旗帜', (576, 143, 704, 180)),
            self.ocr_box('取消', (510, 537, 556, 564)),
            self.ocr_box('购买', (724, 537, 770, 563)),
        ]
        prepare = scene('BATTLE_START', 'FAST_BATTLE_ON', flags=(1, 5), fresh_flags=(1, 5))
        popup = scene(
            'BATTLE_START', 'FAST_BATTLE_ON',
            ocr_boxes=popup_boxes,
            flags=(1, 5), fresh_flags=(1, 5),
            seconds=1.2,
        )
        closed = scene(ocr_boxes=[], flags=(2, 5), fresh_flags=(2, 5))
        replay = self._wire_popup_replay(
            [prepare, prepare, popup, closed, closed], ignore_popup=True,
        )
        self.assertEqual(replay.task._npc_combat_once(True), 'failed')
        self.assertEqual(replay.clicks('BATTLE_START'), [1])
        self.assertEqual(replay.clicks('ARENA_POPUP_CANCEL_OCR'), [2])
        self.assertEqual(replay.flags.value, 2)

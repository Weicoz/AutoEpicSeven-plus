"""Offline unit tests for PR-4: Arena regular player-opponent zero-skystone flag clearing."""

from __future__ import annotations

import contextlib
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import cv2
import numpy as np
import yaml

from module.config.config_generated import GeneratedConfig
from tasks.arena.arena import Arena
from tasks.arena.assets.assets_arena import (
    AUTO_BATTLE_RESULT_CONFIRM,
    BATTLE_START,
    CHALLENGE,
    NPC_OPPONENT,
)
from tasks.arena.player_combat import (
    PLAYER_COMBAT_MAX_FREE_REFRESHES,
    PLAYER_REFRESH_BUTTON,
    PlayerOpponentCandidate,
    classify_battle_result_text,
    count_defense_heroes_in_row,
    is_free_refresh_text,
    parse_arena_points,
    parse_opponent_row_text,
    scan_player_opponents_from_image,
    select_player_opponent,
)
from tasks.base.assets.assets_base_popup import POPUP_CANCEL, POPUP_CONFIRM
from tests.support.resources import ResourceConfig

REPO_ROOT = Path(__file__).resolve().parents[2]
CAPTURE_08B_PATH = Path(
    "C:/Users/weico/AppData/Roaming/orca/chat-scratch/"
    "edc0d942022754f902d578c7f0cb4146/pr0_captures/08b_arena_player.png"
)


class _FlagStore:
    def __init__(self, value: int, total: int):
        self.value = value
        self.total = total

    def set(self, value: int, total: int) -> None:
        self.value = value
        self.total = total


def _make_stub_arena(flags: int = 5, flag_total: int = 5) -> Arena:
    task = Arena.__new__(Arena)
    cfg = ResourceConfig()
    cfg.Arena_NPCCombat = False
    cfg.Arena_PlayerCombat = True
    cfg.Arena_PlayerCombatStrategy = "easy_only"
    cfg.Arena_PlayerCombatMaxBattles = 5
    cfg.Arena_PlayerCombatMaxLosses = 2
    cfg.Arena_PlayerCombatFreeRefreshOnly = True
    cfg.Arena_IgnoreUngearedHeroPopup = False
    cfg.stored = SimpleNamespace(ArenaFlag=_FlagStore(flags, flag_total))
    cfg.multi_set = contextlib.nullcontext
    cfg.task_call = MagicMock()
    cfg.task_delay = MagicMock()
    task.config = cfg
    task.device = SimpleNamespace(
        image=np.zeros((720, 1280, 3), dtype=np.uint8),
        screenshot=MagicMock(return_value=np.zeros((720, 1280, 3), dtype=np.uint8)),
        click=MagicMock(),
        sleep=MagicMock(),
        click_record_clear=MagicMock(),
        click_record_remove=MagicMock(),
        stuck_record_add=MagicMock(),
        stuck_record_clear=MagicMock(),
        app_is_running=MagicMock(return_value=True),
    )
    task.interval_timer = {}
    task._arena_entry_status = "entered"
    task._ocr_lang = MagicMock(return_value="cn")
    return task


class ArenaPlayerCombatPureRuleTests(unittest.TestCase):
    def test_select_player_opponent_easy_only_priorities_and_full_team_skip(self):
        # Tier 1: solo (1 hero) beats duo (2 heroes) and low-point 4-hero team
        c_full_low = PlayerOpponentCandidate(0, "full_low", 2100, 4, False)
        c_duo = PlayerOpponentCandidate(1, "duo", 2400, 2, False)
        c_solo = PlayerOpponentCandidate(2, "solo", 2550, 1, False)
        picked = select_player_opponent(
            [c_full_low, c_duo, c_solo], strategy="easy_only", player_points=2424
        )
        self.assertEqual(picked, c_solo)

        # Tier 1 tie-break: among 2-hero teams pick lower points
        c_duo_hi = PlayerOpponentCandidate(0, "duo_hi", 2500, 2, False)
        c_duo_lo = PlayerOpponentCandidate(1, "duo_lo", 2300, 2, False)
        self.assertEqual(
            select_player_opponent([c_duo_hi, c_duo_lo], strategy="easy_only", player_points=2424),
            c_duo_lo,
        )

        # Tier 2: 3-hero incomplete or clearly low points (<= player_points - 150)
        c_three = PlayerOpponentCandidate(0, "three", 2480, 3, False)
        c_four_high = PlayerOpponentCandidate(1, "four_hi", 2500, 4, False)
        c_four_very_low = PlayerOpponentCandidate(2, "four_low", 2200, 4, False)
        self.assertEqual(
            select_player_opponent(
                [c_three, c_four_high, c_four_very_low],
                strategy="easy_only",
                player_points=2424,
            ),
            c_four_very_low,
        )
        # Without clearly lower points, 3-hero team is still picked over 4-hero high
        self.assertEqual(
            select_player_opponent([c_three, c_four_high], strategy="easy_only", player_points=2424),
            c_three,
        )

        # All 4-hero high-point teams -> easy_only MUST return None (triggers free refresh check)
        full_strong = [
            PlayerOpponentCandidate(0, "s0", 2400, 4, False),
            PlayerOpponentCandidate(1, "s1", 2500, 4, False),
            PlayerOpponentCandidate(2, "s2", 2600, 4, False),
        ]
        self.assertIsNone(
            select_player_opponent(full_strong, strategy="easy_only", player_points=2424)
        )
        # Unknown player_points with all 4-hero teams -> fail-closed None
        self.assertIsNone(
            select_player_opponent(full_strong, strategy="easy_only", player_points=None)
        )

    def test_select_player_opponent_skips_defeated_and_any_picks_lowest(self):
        candidates = [
            PlayerOpponentCandidate(0, "solo_defeated", 2100, 1, defeated=True),
            PlayerOpponentCandidate(1, "strong_hi", 2600, 4, defeated=False),
            PlayerOpponentCandidate(2, "strong_lo", 2380, 4, defeated=False),
        ]
        # easy_only skips defeated solo and rejects remaining 4-hero high teams
        self.assertIsNone(
            select_player_opponent(candidates, strategy="easy_only", player_points=2424)
        )
        # any skips defeated solo and picks lowest-point remaining opponent
        self.assertEqual(
            select_player_opponent(candidates, strategy="any", player_points=2424),
            candidates[2],
        )

    def test_is_free_refresh_text_strict_whitelist_fail_closed(self):
        # Allowed exact free labels
        for ok in (["免费"], ["免費"], ["FREE"], [" free "], "免费"):
            with self.subTest(ok=ok):
                self.assertTrue(is_free_refresh_text(ok))

        # Rejected: digits, timers, mixed free+cost, empty, currency/spending words, ambiguous
        rejected = (
            [""],
            [],
            ["   "],
            ["50"],
            ["100"],
            ["03:21"],
            ["03：21"],
            ["免费50"],
            ["免费 100"],
            ["Free 50"],
            ["天空石"],
            ["金币"],
            ["消耗50天空石"],
            ["购买"],
            ["2分钟"],
            ["30秒"],
            ["刷新"],
            ["付费刷新"],
            ["免费", "50"],
        )
        for bad in rejected:
            with self.subTest(bad=bad):
                self.assertFalse(is_free_refresh_text(bad))

    def test_points_and_result_parsers(self):
        self.assertEqual(parse_arena_points("积分2,197"), 2197)
        self.assertEqual(parse_arena_points("2,424 / 2,600"), 2424)
        self.assertIsNone(parse_arena_points(""))

        name, pts, defeated = parse_opponent_row_text(["epic7#hctaib", "积分2,508"])
        self.assertEqual(name, "epic7#hctaib")
        self.assertEqual(pts, 2508)
        self.assertFalse(defeated)

        _, _, defeated_flag = parse_opponent_row_text(["LolStyles", "已战胜"])
        self.assertTrue(defeated_flag)

        self.assertEqual(classify_battle_result_text(["胜利"]), "win")
        self.assertEqual(classify_battle_result_text(["VICTORY"]), "win")
        self.assertEqual(classify_battle_result_text(["失败"]), "loss")
        self.assertEqual(classify_battle_result_text(["DEFEAT"]), "loss")
        self.assertIsNone(classify_battle_result_text(["未知文本"]))


class ArenaPlayerCombatStateMachineTests(unittest.TestCase):
    def test_consecutive_losses_stop_and_win_resets_counter(self):
        """Win resets consecutive loss streak; 2 consecutive losses stop immediately."""
        task = _make_stub_arena(flags=5)
        task.config.Arena_PlayerCombatMaxBattles = 5
        task.config.Arena_PlayerCombatMaxLosses = 2

        task._ocr_arena_flag_status = MagicMock(return_value=(5, 5))
        task._ensure_player_opponent_tab = MagicMock(return_value=True)
        task._scan_player_opponents = MagicMock(
            return_value=(
                [
                    PlayerOpponentCandidate(0, "p0", 2100, 1, False),
                    PlayerOpponentCandidate(1, "p1", 2150, 1, False),
                    PlayerOpponentCandidate(2, "p2", 2200, 1, False),
                ],
                2400,
            )
        )
        # Sequence: loss (1) -> win (reset 0) -> loss (1) -> loss (2 => STOP!)
        # 5th battle MUST NOT run.
        task._player_combat_once = MagicMock(
            side_effect=["loss", "win", "loss", "loss", "win"]
        )

        completed = task._run_player_combat(skip_first_screenshot=True)
        self.assertEqual(completed, 4)
        self.assertEqual(task._player_combat_once.call_count, 4)
        self.assertEqual(task._arena_player_stop_reason, "max_losses")
        self.assertEqual(task.config.stored.ArenaFlag.value, 1)

    def test_max_battles_cap_and_zero_flags_stop(self):
        # Subcase A: MaxBattles caps at 2 even with 5 flags
        task = _make_stub_arena(flags=5)
        task.config.Arena_PlayerCombatMaxBattles = 2
        task._ocr_arena_flag_status = MagicMock(return_value=(5, 5))
        task._ensure_player_opponent_tab = MagicMock(return_value=True)
        task._scan_player_opponents = MagicMock(
            return_value=(
                [
                    PlayerOpponentCandidate(0, "p0", 2100, 1, False),
                    PlayerOpponentCandidate(1, "p1", 2150, 1, False),
                    PlayerOpponentCandidate(2, "p2", 2200, 1, False),
                ],
                2400,
            )
        )
        task._player_combat_once = MagicMock(return_value="win")

        self.assertEqual(task._run_player_combat(skip_first_screenshot=True), 2)
        self.assertEqual(task._arena_player_stop_reason, "max_battles")

        # Subcase B: 0 flags stops immediately without switching tab or scanning
        task0 = _make_stub_arena(flags=0)
        task0._ocr_arena_flag_status = MagicMock(return_value=(0, 5))
        task0._ensure_player_opponent_tab = MagicMock(return_value=True)
        task0._scan_player_opponents = MagicMock()

        self.assertEqual(task0._run_player_combat(skip_first_screenshot=True), 0)
        self.assertEqual(task0._arena_player_stop_reason, "no_flags")
        task0._ensure_player_opponent_tab.assert_not_called()
        task0._scan_player_opponents.assert_not_called()

    def test_spending_flag_popup_clicks_cancel_only_zero_confirm_clicks(self):
        """Spending/flag-refill popup MUST click POPUP_CANCEL only, 0 POPUP_CONFIRM, and abort."""
        task = _make_stub_arena(flags=1)
        state = {"popup": True, "stage_prepare": True}
        clicked = []

        def _fake_appear(btn, interval=0):
            if btn is POPUP_CANCEL:
                return state["popup"]
            if btn is POPUP_CONFIRM:
                return state["popup"]
            if btn is BATTLE_START:
                return state["stage_prepare"]
            return False

        def _fake_click(btn):
            clicked.append(btn)
            if btn is POPUP_CANCEL:
                state["popup"] = False

        task.device.click = MagicMock(side_effect=_fake_click)
        task.appear = MagicMock(side_effect=_fake_appear)
        task.appear_then_click = MagicMock(return_value=False)
        task.handle_network_error = MagicMock(return_value=False)
        task._is_battle_prepare_page = MagicMock(return_value=True)
        task._is_arena_page_ready = MagicMock(return_value=False)
        task._ocr_arena_popup_boxes = MagicMock(
            side_effect=lambda: (
                [SimpleNamespace(ocr_text="旗帜不足，是否消耗天空石购买？", box=(360, 260, 900, 320))]
                if state["popup"]
                else []
            )
        )
        task.handle_popup_confirm = MagicMock(
            side_effect=AssertionError("handle_popup_confirm must NEVER be called")
        )

        cand = PlayerOpponentCandidate(2, "solo", 2500, 1, False)
        outcome = task._player_combat_once(candidate=cand, skip_first_screenshot=True)
        self.assertEqual(outcome, "spending_blocked")
        self.assertEqual(clicked, [POPUP_CANCEL])
        self.assertEqual(clicked.count(POPUP_CONFIRM), 0)
        task.handle_popup_confirm.assert_not_called()

    def test_easy_only_full_teams_uses_free_refresh_capped_at_2_and_refuses_paid(self):
        task = _make_stub_arena(flags=5)
        task.config.Arena_PlayerCombatFreeRefreshOnly = False  # Even False is hard-locked 0 Skystone!
        task._ocr_arena_flag_status = MagicMock(return_value=(5, 5))
        task._ensure_player_opponent_tab = MagicMock(return_value=True)
        task.appear = MagicMock(return_value=False)
        task._ocr_arena_popup_boxes = MagicMock(return_value=[])
        full_strong = [
            PlayerOpponentCandidate(0, "s0", 2450, 4, False),
            PlayerOpponentCandidate(1, "s1", 2500, 4, False),
            PlayerOpponentCandidate(2, "s2", 2600, 4, False),
        ]
        task._scan_player_opponents = MagicMock(return_value=(full_strong, 2424))
        # First 2 checks are "免费", 3rd would be blocked by cap anyway
        task._ocr_player_area_texts = MagicMock(side_effect=[["免费"], ["免费"], ["免费"]])

        completed = task._run_player_combat(skip_first_screenshot=True)
        self.assertEqual(completed, 0)
        self.assertEqual(task._arena_player_stop_reason, "no_suitable_opponent")
        refresh_clicks = [
            c.args[0] for c in task.device.click.call_args_list if c.args[0] is PLAYER_REFRESH_BUTTON
        ]
        self.assertEqual(len(refresh_clicks), PLAYER_COMBAT_MAX_FREE_REFRESHES)

        # Paid refresh text ("50" / "天空石") -> 0 clicks!
        task2 = _make_stub_arena(flags=5)
        task2.config.Arena_PlayerCombatFreeRefreshOnly = False
        task2._ocr_arena_flag_status = MagicMock(return_value=(5, 5))
        task2._ensure_player_opponent_tab = MagicMock(return_value=True)
        task2._scan_player_opponents = MagicMock(return_value=(full_strong, 2424))
        task2._ocr_player_area_texts = MagicMock(return_value=["50"])
        self.assertEqual(task2._run_player_combat(skip_first_screenshot=True), 0)
        task2.device.click.assert_not_called()

    def test_unequipped_popup_in_player_combat_forbids_dont_show(self):
        """In player combat, IgnoreUngearedHeroPopup=True must click Confirm, NEVER '不再显示'."""
        task = _make_stub_arena(flags=5)
        task.config.Arena_IgnoreUngearedHeroPopup = True
        clicked = []
        task.device.click = MagicMock(side_effect=lambda btn: clicked.append(btn))
        task.appear = MagicMock(side_effect=lambda btn, interval=0: btn is POPUP_CANCEL)
        task._ocr_arena_popup_boxes = MagicMock(
            return_value=[
                SimpleNamespace(ocr_text="队伍中有未佩戴装备的英雄", box=(360, 220, 860, 260)),
                SimpleNamespace(ocr_text="取消", box=(395, 540, 455, 570)),
                SimpleNamespace(ocr_text="确认", box=(610, 540, 670, 570)),
                SimpleNamespace(ocr_text="不再显示", box=(815, 540, 895, 570)),
            ]
        )

        action = task._handle_unequipped_hero_popup(
            action_clicks=0, allow_probe=True, allow_dont_show=False
        )
        self.assertEqual(action, "clicked")
        self.assertEqual(len(clicked), 1)
        self.assertEqual(clicked[0].name, "ARENA_UNEQUIPPED_POPUP_CONFIRM")

    def test_arena_run_respects_strict_bool_and_skips_during_settlement(self):
        # Non-boolean PlayerCombat ("false" / 1) is rejected fail-closed
        for raw_flag in ("false", "true", 1, None, False):
            with self.subTest(raw=raw_flag):
                task = _make_stub_arena(flags=5)
                task.config.Arena_PlayerCombat = raw_flag
                self.assertFalse(task._arena_player_combat_enabled())

        # Settlement period (settling_npc) skips regular player combat completely
        task = _make_stub_arena(flags=5)
        task.config.Arena_NPCCombat = False
        task.config.Arena_PlayerCombat = True
        task.arena_goto = MagicMock(return_value="settling_npc")
        task._update_arena_dashboard_snapshot = MagicMock()
        task._run_player_combat = MagicMock(return_value=1)
        task._arena_delay_after_run = MagicMock()
        task._claim_weekly_battle_rewards = MagicMock()
        task._claim_battle_pass_rewards = MagicMock()

        self.assertTrue(task.run())
        task._run_player_combat.assert_not_called()

        # Entered + PlayerCombat=True runs player combat, schedules rewards, and claims weekly/pass
        task2 = _make_stub_arena(flags=5)
        task2.config.Arena_NPCCombat = False
        task2.config.Arena_PlayerCombat = True
        task2.arena_goto = MagicMock(return_value="entered")
        task2._update_arena_dashboard_snapshot = MagicMock()
        task2._run_player_combat = MagicMock(return_value=2)
        task2._arena_delay_after_run = MagicMock()
        task2._claim_weekly_battle_rewards = MagicMock()
        task2._claim_battle_pass_rewards = MagicMock()

        with (
            patch("tasks.arena.arena.should_schedule_mission_reward", return_value=True),
            patch("tasks.arena.arena.schedule_activity_after_battle") as sched_act,
        ):
            self.assertTrue(task2.run())

        task2._run_player_combat.assert_called_once_with(skip_first_screenshot=True)
        task2.config.task_call.assert_called_once_with("MissionReward", force_call=False)
        sched_act.assert_called_once_with(task2.config, arena=True)
        task2._claim_weekly_battle_rewards.assert_called_once()
        task2._claim_battle_pass_rewards.assert_called_once()

    def test_player_combat_once_happy_path_win_classification(self):
        """End-to-end single battle happy path: select row -> CHALLENGE -> BATTLE_START -> WIN -> home."""
        task = _make_stub_arena(flags=3)
        # Frames: 0=select row, 1=CHALLENGE ready, 2=prepare page, 3=result banner, 4=arena home
        state = {"step": 0}
        clicked = []

        def _fake_click(btn):
            clicked.append(btn.name)
            if btn.name == "ARENA_PLAYER_ROW_2":
                state["step"] = 1
            elif btn is CHALLENGE:
                state["step"] = 2
            elif btn is BATTLE_START:
                state["step"] = 3
            elif btn is AUTO_BATTLE_RESULT_CONFIRM:
                state["step"] = 4

        task.device.click = MagicMock(side_effect=_fake_click)
        task.handle_network_error = MagicMock(return_value=False)
        task.appear = MagicMock(
            side_effect=lambda btn, interval=0: (
                (state["step"] == 3 and btn is AUTO_BATTLE_RESULT_CONFIRM)
                or (state["step"] == 2 and btn is BATTLE_START)
            )
        )

        def _fake_appear_then_click(btn, interval=0):
            if state["step"] == 2 and btn is BATTLE_START:
                _fake_click(BATTLE_START)
                return True
            if state["step"] == 3 and btn is AUTO_BATTLE_RESULT_CONFIRM:
                _fake_click(AUTO_BATTLE_RESULT_CONFIRM)
                return True
            return False

        task.appear_then_click = MagicMock(side_effect=_fake_appear_then_click)
        task._is_challenge_ready = MagicMock(side_effect=lambda interval=0: state["step"] == 1)
        task._is_challenge_exhausted = MagicMock(return_value=False)
        task._is_battle_prepare_page = MagicMock(side_effect=lambda: state["step"] == 2)
        task._is_arena_page_ready = MagicMock(side_effect=lambda interval=0: state["step"] == 4)
        task._player_read_battle_result = MagicMock(return_value="win")
        task.handle_popup_confirm = MagicMock(
            side_effect=AssertionError("handle_popup_confirm must NEVER be called")
        )

        cand = PlayerOpponentCandidate(2, "epic7#hctaib", 2508, 1, False)
        outcome = task._player_combat_once(candidate=cand, skip_first_screenshot=True)
        self.assertEqual(outcome, "win")
        self.assertEqual(
            clicked,
            [
                "ARENA_PLAYER_ROW_2",
                "CHALLENGE",
                "BATTLE_START",
                "AUTO_BATTLE_RESULT_CONFIRM",
            ],
        )
        task.handle_popup_confirm.assert_not_called()


class ArenaPlayerCombatCaptureAndSchemaTests(unittest.TestCase):
    def test_real_capture_08b_arena_player_readonly_parse(self):
        """Read-only verification on live PR-0 capture `08b_arena_player.png`."""
        if not CAPTURE_08B_PATH.exists():
            self.skipTest(f"Live capture fixture not present: {CAPTURE_08B_PATH}")

        bgr = cv2.imread(str(CAPTURE_08B_PATH))
        self.assertIsNotNone(bgr)
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)

        # Defense hero counts verified on live screenshot: row0=4, row1=4, row2=1
        self.assertEqual(count_defense_heroes_in_row(rgb, 0), 4)
        self.assertEqual(count_defense_heroes_in_row(rgb, 1), 4)
        self.assertEqual(count_defense_heroes_in_row(rgb, 2), 1)

        scanned = scan_player_opponents_from_image(rgb, lang="cn")
        self.assertTrue(scanned["free_refresh"])
        self.assertEqual(scanned["player_points"], 2424)

        candidates = scanned["candidates"]
        self.assertEqual(len(candidates), 3)
        self.assertEqual([c.points for c in candidates], [2197, 2324, 2508])
        self.assertEqual([c.hero_count for c in candidates], [4, 4, 1])
        self.assertTrue(all(bool(c.name) for c in candidates))

        # easy_only MUST pick row 2 (1-hero solo defense `epic7#hctaib`)
        picked = select_player_opponent(
            candidates, strategy="easy_only", player_points=scanned["player_points"]
        )
        self.assertIsNotNone(picked)
        self.assertEqual(picked.row_index, 2)
        self.assertEqual(picked.hero_count, 1)

    def test_schema_defaults_and_i18n_consistency(self):
        self.assertIs(GeneratedConfig.Arena_PlayerCombat, False)
        self.assertEqual(GeneratedConfig.Arena_PlayerCombatStrategy, "easy_only")
        self.assertEqual(GeneratedConfig.Arena_PlayerCombatMaxBattles, 5)
        self.assertEqual(GeneratedConfig.Arena_PlayerCombatMaxLosses, 2)
        self.assertIs(GeneratedConfig.Arena_PlayerCombatFreeRefreshOnly, True)

        argument_yaml = yaml.safe_load(
            (REPO_ROOT / "module/config/argument/argument.yaml").read_text(encoding="utf-8")
        )
        arena_yaml = argument_yaml["Arena"]
        self.assertIs(arena_yaml["PlayerCombat"], False)
        self.assertEqual(arena_yaml["PlayerCombatStrategy"]["value"], "easy_only")
        self.assertEqual(arena_yaml["PlayerCombatStrategy"]["option"], ["easy_only", "any"])
        self.assertEqual(arena_yaml["PlayerCombatMaxBattles"], 5)
        self.assertEqual(arena_yaml["PlayerCombatMaxLosses"], 2)
        self.assertIs(arena_yaml["PlayerCombatFreeRefreshOnly"], True)

        args_json = json.loads(
            (REPO_ROOT / "module/config/argument/args.json").read_text(encoding="utf-8")
        )
        arena_args = args_json["Arena"]["Arena"]
        self.assertIs(arena_args["PlayerCombat"]["value"], False)
        self.assertEqual(arena_args["PlayerCombatStrategy"]["value"], "easy_only")
        self.assertEqual(arena_args["PlayerCombatStrategy"]["option"], ["easy_only", "any"])
        self.assertEqual(arena_args["PlayerCombatMaxBattles"]["value"], 5)
        self.assertEqual(arena_args["PlayerCombatMaxLosses"]["value"], 2)
        self.assertIs(arena_args["PlayerCombatFreeRefreshOnly"]["value"], True)

        template_json = json.loads(
            (REPO_ROOT / "config/template.json").read_text(encoding="utf-8")
        )
        arena_tpl = template_json["Arena"]["Arena"]
        self.assertIs(arena_tpl["PlayerCombat"], False)
        self.assertEqual(arena_tpl["PlayerCombatStrategy"], "easy_only")
        self.assertEqual(arena_tpl["PlayerCombatMaxBattles"], 5)
        self.assertEqual(arena_tpl["PlayerCombatMaxLosses"], 2)
        self.assertIs(arena_tpl["PlayerCombatFreeRefreshOnly"], True)

        keys = (
            "PlayerCombat",
            "PlayerCombatStrategy",
            "PlayerCombatMaxBattles",
            "PlayerCombatMaxLosses",
            "PlayerCombatFreeRefreshOnly",
        )
        for lang in ("zh-CN", "zh-TW", "en-US", "ja-JP", "es-ES"):
            i18n = json.loads(
                (REPO_ROOT / f"module/config/i18n/{lang}.json").read_text(encoding="utf-8")
            )
            for key in keys:
                self.assertIn(key, i18n["Arena"], msg=f"Missing Arena.{key} in {lang}")
            self.assertIn("easy_only", i18n["Arena"]["PlayerCombatStrategy"])
            self.assertIn("any", i18n["Arena"]["PlayerCombatStrategy"])

    def test_unused_npc_asset_sanity_no_import_error(self):
        self.assertIsNotNone(NPC_OPPONENT)


if __name__ == "__main__":
    unittest.main()

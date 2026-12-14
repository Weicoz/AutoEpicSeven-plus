"""Offline positive & adversarial tests for Hall of Trials deterministic automation."""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from datetime import datetime
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

from module.base.base import ModuleBase
from module.config import server

server.set_lang("global_cn")

from tasks.base.assets.assets_base_popup import POPUP_CANCEL, POPUP_CONFIRM
from tasks.base.season_countdown import SeasonRemaining, parse_season_remaining
from tasks.dungeon.assets.assets_dungeon_action import AUTO_COMBAT, COMBAT_RESULT_LEAVE
from tasks.dungeon.assets.assets_dungeon_configs_combat_entry import SEASON_CHECK
from tasks.hall_of_trials.assets.assets_hall_of_trials import (
    HALL_NO_RANK,
    HALL_NO_SCORE,
    HALL_OF_TRIALS_AUTO_BATTLE,
    HALL_OF_TRIALS_BATTLE_START,
    HALL_OF_TRIALS_CHECK,
    HALL_OF_TRIALS_CHOOSE_TEAM,
    HALL_OF_TRIALS_ENTRY,
    HALL_OF_TRIALS_PREPARE_CHECK,
    HALL_REWARDS_POPUP,
    HALL_SEASON_START_POPUP,
    OCR_HALL_RANK_STATUS,
    OCR_HALL_SCORE_RECORD,
    OCR_HALL_SEASON_REMAINING,
)
from tasks.hall_of_trials.hall_of_trials import HallOfTrials
from tasks.hall_of_trials.safety import (
    CHALLENGE_MODE_FORBIDDEN_AREA,
    classify_hall_rank_status,
    inspect_hall_modal_safety,
    is_in_challenge_mode_zone,
    is_settlement_screen_text,
    pick_settlement_exit_box,
)
from tests.support.interaction import InteractionReplay, scene
from tests.support.offline import ROOT, ControlledClock


def _compose(*asset_paths: str) -> np.ndarray:
    canvas = np.zeros((720, 1280, 3), dtype=np.uint8)
    for rel in asset_paths:
        arr = np.array(Image.open(ROOT / rel).convert("RGB"))
        mask = np.any(arr > 0, axis=2)
        canvas[mask] = arr[mask]
    return canvas


def _season_lobby_canvas() -> np.ndarray:
    return _compose(
        SEASON_CHECK.buttons[0].file,
        "assets/global_cn/hall_of_trials/HALL_OF_TRIALS_ENTRY.png",
    )


def _season_start_popup_canvas() -> np.ndarray:
    # Includes dimmed background markers to prove overlay blocks underlying clicks.
    bg = (_compose(
        "assets/global_cn/hall_of_trials/HALL_OF_TRIALS_CHECK.png",
        "assets/global_cn/hall_of_trials/HALL_OF_TRIALS_CHOOSE_TEAM.png",
    ).astype(np.float32) * 0.45).astype(np.uint8)
    popup = _compose("assets/global_cn/hall_of_trials/HALL_SEASON_START_POPUP.png")
    mask = np.any(popup > 0, axis=2)
    bg[mask] = popup[mask]
    return bg


def _hall_main_unranked_canvas() -> np.ndarray:
    return _compose(
        "assets/global_cn/hall_of_trials/HALL_OF_TRIALS_CHECK.png",
        "assets/global_cn/hall_of_trials/HALL_OF_TRIALS_CHOOSE_TEAM.png",
        "assets/global_cn/hall_of_trials/HALL_NO_RANK.png",
        "assets/global_cn/hall_of_trials/HALL_NO_SCORE.png",
        "assets/global_cn/hall_of_trials/OCR_HALL_SEASON_REMAINING.png",
    )


def _hall_main_ranked_canvas() -> np.ndarray:
    return _compose(
        "assets/global_cn/hall_of_trials/HALL_OF_TRIALS_CHECK.png",
        "assets/global_cn/hall_of_trials/HALL_OF_TRIALS_CHOOSE_TEAM.png",
        "assets/global_cn/hall_of_trials/OCR_HALL_SEASON_REMAINING.png",
    )


def _hall_prepare_canvas() -> np.ndarray:
    return _compose(
        "assets/global_cn/hall_of_trials/HALL_OF_TRIALS_PREPARE_CHECK.png",
        "assets/global_cn/hall_of_trials/HALL_OF_TRIALS_BATTLE_START.png",
        "assets/global_cn/hall_of_trials/HALL_OF_TRIALS_AUTO_BATTLE.png",
        "assets/global_cn/automaton_tower/AUTOMATON_TOWER_PREPARE_CHECK.png",
    )


def _rewards_popup_canvas() -> np.ndarray:
    return _compose("assets/global_cn/hall_of_trials/HALL_REWARDS_POPUP.png")


class HallReplay(InteractionReplay):
    def __init__(self, frames_with_images: list[tuple[np.ndarray, float]], clock) -> None:
        self._imgs = [img for img, _ in frames_with_images]
        self.click_areas: list[tuple[int, str, tuple[int, int, int, int]]] = []
        scenes = [scene(seconds=sec) for _, sec in frames_with_images]
        super().__init__(HallOfTrials, scenes, clock)
        for name in ("appear", "match_template_color", "match_template_luma"):
            setattr(self.task, name, getattr(ModuleBase, name).__get__(self.task))
        self.task.ui_page_appear = HallOfTrials.ui_page_appear.__get__(self.task)
        self.task.ui_additional = self.task._handle_hall_entry
        self.task.handle_ui_recovery = lambda: False
        self.task.handle_network_error = lambda: False
        self.task.is_in_main = lambda interval=0: False
        self.task._return_to_main = Mock(return_value=True)
        self.task.config.Scheduler_ServerUpdate = "18:00"
        self.task.config.HallOfTrials_SkipIfRanked = True
        self.task.config.HallOfTrials_UseAutoBattle = True

    def screenshot(self) -> None:
        super().screenshot()
        self.image = self._imgs[self.index].copy()

    def click(self, button) -> None:
        assert hasattr(button, "button") and len(button.button) == 4, button
        area = tuple(int(v) for v in button.button)
        assert not is_in_challenge_mode_zone(area), f"Forbidden Challenge Mode click: {button.name} {area}"
        super().click(button)
        self.click_areas.append((self.index, button.name, area))


class HallOfTrialsSafetyAndRulesTests(unittest.TestCase):
    def setUp(self) -> None:
        server.set_lang("global_cn")

    def test_template_config_keeps_hall_of_trials_disabled_by_default(self) -> None:
        tpl = json.loads((ROOT / "config" / "template.json").read_text(encoding="utf-8"))
        self.assertIs(tpl["HallOfTrials"]["Scheduler"]["Enable"], False)
        self.assertIs(tpl["HallOfTrials"]["HallOfTrials"]["SkipIfRanked"], True)
        self.assertIs(tpl["HallOfTrials"]["HallOfTrials"]["UseAutoBattle"], True)

    def test_rank_status_classifier_and_safety_guards(self) -> None:
        self.assertEqual(classify_hall_rank_status("没有排名", "暂无分数记录。"), "unranked")
        self.assertEqual(classify_hall_rank_status("没有分数"), "unranked")
        self.assertEqual(classify_hall_rank_status("", "", no_rank_template=True), "unranked")
        self.assertEqual(classify_hall_rank_status("前35%", "1,250,000分"), "ranked")
        self.assertEqual(classify_hall_rank_status("12,345名", ""), "ranked")
        self.assertEqual(classify_hall_rank_status("A+", "520,000分"), "ranked")
        self.assertEqual(classify_hall_rank_status("", ""), "unknown")
        self.assertEqual(classify_hall_rank_status("加载中"), "unknown")

        self.assertEqual(inspect_hall_modal_safety(["消耗天空石购买入场券"]), "spending")
        self.assertEqual(inspect_hall_modal_safety(["确定进入挑战模式吗？"]), "spending")
        self.assertEqual(inspect_hall_modal_safety(["Spend Skystone to buy entry"]), "spending")
        self.assertEqual(inspect_hall_modal_safety(["队伍中有未佩戴装备的英雄，是否继续？"]), "unequipped")
        self.assertEqual(inspect_hall_modal_safety(["Hero is unequipped"]), "unequipped")
        self.assertIsNone(inspect_hall_modal_safety(["战斗结束", "最终分数", "1,250,000分", "确认"]))

        self.assertTrue(is_in_challenge_mode_zone((739, 647, 828, 675)))
        self.assertTrue(is_in_challenge_mode_zone(CHALLENGE_MODE_FORBIDDEN_AREA))
        self.assertFalse(is_in_challenge_mode_zone((950, 635, 1235, 688)))

        self.assertTrue(is_settlement_screen_text(["战斗结束", "达成级别 A"]))
        self.assertFalse(is_settlement_screen_text(["赫尔赛蒂", "考验殿堂"]))

        # Settlement box picker selects Confirm/Leave, skips Retry, and refuses spending modals.
        self.assertEqual(
            pick_settlement_exit_box([
                ((500, 640, 600, 680), "再次挑战"),
                ((1050, 640, 1150, 680), "确认"),
            ]),
            (1050, 640, 1150, 680),
        )
        self.assertIsNone(
            pick_settlement_exit_box([
                ((500, 300, 700, 340), "花费天空石购买"),
                ((1050, 640, 1150, 680), "确认"),
            ])
        )

    def test_page_graph_registration_and_prepare_precedence_by_language(self) -> None:
        code = """
import numpy as np
from PIL import Image
from types import SimpleNamespace
from unittest.mock import Mock
import module.config.server as server
server.server = {package!r}
server.set_lang({lang!r})
from tasks.base import page
from tasks.base.ui import UI
from pathlib import Path

registered = 'page_hall_of_trials' in page.Page.all_pages
assert registered == ({lang!r} == 'global_cn')
if registered:
    assert page.page_combat_season.links[page.page_hall_of_trials].name == 'HALL_OF_TRIALS_ENTRY'
    assert page.page_hall_of_trials.links[page.page_hall_of_trials_prepare].name == 'HALL_OF_TRIALS_CHOOSE_TEAM'
    assert page.page_hall_of_trials_prepare.links[page.page_hall_of_trials].name == 'BACK'
    assert page.page_hall_of_trials.links[page.page_combat_season].name == 'BACK'
    page.Page.init_connection(page.page_hall_of_trials_prepare)
    assert page.page_main.parent == page.page_combat_season or page.page_combat.parent is not None
    assert page.page_combat_season.parent == page.page_hall_of_trials
    assert page.page_hall_of_trials.parent == page.page_hall_of_trials_prepare

    # Hall of Trials prepare screen MUST resolve to page_hall_of_trials_prepare,
    # NOT page_automaton_tower_prepare (even when both headers match).
    canvas = np.zeros((720, 1280, 3), dtype=np.uint8)
    for rel in (
        'assets/global_cn/hall_of_trials/HALL_OF_TRIALS_PREPARE_CHECK.png',
        'assets/global_cn/automaton_tower/AUTOMATON_TOWER_PREPARE_CHECK.png',
    ):
        arr = np.array(Image.open(Path(rel)).convert('RGB'))
        mask = np.any(arr > 0, axis=2)
        canvas[mask] = arr[mask]
    ui = UI.__new__(UI)
    ui.device = SimpleNamespace(image=canvas, screenshot=Mock(side_effect=AssertionError('no shot')))
    ui.is_in_main = lambda interval=0: False
    ui.appear = lambda button, **kwargs: button.match_template(canvas)
    assert ui.ui_get_current_page() == page.page_hall_of_trials_prepare
else:
    assert page.page_hall_of_trials is None
    assert page.page_hall_of_trials_prepare is None
page.Page.clear_connection()
"""
        for package, lang in (
            ("OVERSEA-Play", "global_cn"),
            ("CN-Official", "cn"),
            ("OVERSEA-Play", "global_en"),
        ):
            with self.subTest(package=package, lang=lang):
                res = subprocess.run(
                    [sys.executable, "-B", "-X", "utf8", "-c", code.format(package=package, lang=lang)],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=45,
                    check=False,
                )
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def test_cropped_assets_recognize_cleanly_with_ocr(self) -> None:
        from module.ocr.ocr import Ocr

        lobby = _season_lobby_canvas()
        popup = _season_start_popup_canvas()
        main_unranked = _hall_main_unranked_canvas()
        rewards = _rewards_popup_canvas()
        prepare = _hall_prepare_canvas()

        self.assertTrue(SEASON_CHECK.match_template(lobby))
        self.assertTrue(HALL_OF_TRIALS_ENTRY.match_template_color(lobby, threshold=30))
        self.assertTrue(HALL_SEASON_START_POPUP.match_template_color(popup, threshold=30))
        self.assertTrue(HALL_OF_TRIALS_CHECK.match_template_color(main_unranked, threshold=30))
        self.assertTrue(HALL_OF_TRIALS_CHOOSE_TEAM.match_template_color(main_unranked, threshold=30))
        self.assertTrue(HALL_NO_RANK.match_template_color(main_unranked, threshold=30))
        self.assertTrue(HALL_NO_SCORE.match_template_color(main_unranked, threshold=30))
        self.assertTrue(HALL_REWARDS_POPUP.match_template_color(rewards, threshold=30))
        self.assertTrue(HALL_OF_TRIALS_PREPARE_CHECK.match_template_color(prepare, threshold=30))
        self.assertTrue(HALL_OF_TRIALS_BATTLE_START.match_template_color(prepare, threshold=30))
        self.assertTrue(HALL_OF_TRIALS_AUTO_BATTLE.match_template_color(prepare, threshold=30))

        self.assertEqual(
            parse_season_remaining(Ocr(OCR_HALL_SEASON_REMAINING, lang="cn").ocr_single_line(main_unranked)),
            SeasonRemaining(days=16),
        )
        rank_ocr = Ocr(OCR_HALL_RANK_STATUS, lang="cn").ocr_single_line(
            _compose("assets/global_cn/hall_of_trials/OCR_HALL_RANK_STATUS.png")
        )
        score_ocr = Ocr(OCR_HALL_SCORE_RECORD, lang="cn").ocr_single_line(
            _compose("assets/global_cn/hall_of_trials/OCR_HALL_SCORE_RECORD.png")
        )
        self.assertEqual(classify_hall_rank_status(rank_ocr, score_ocr), "unranked")


class HallOfTrialsStateMachineTests(unittest.TestCase):
    def setUp(self) -> None:
        server.set_lang("global_cn")

    def test_unranked_full_flow_closes_season_popup_runs_once_and_delays_to_reset(self) -> None:
        blank = np.zeros((720, 1280, 3), dtype=np.uint8)
        frames = [
            (_season_lobby_canvas(), 0.5),         # 0: season lobby -> click HALL_OF_TRIALS_ENTRY
            (_season_start_popup_canvas(), 0.5),   # 1: season start popup -> click 全新首领赛季开始
            (_hall_main_unranked_canvas(), 0.5),   # 2: main unranked -> read 16d -> click 选择队伍
            (_hall_prepare_canvas(), 0.5),         # 3: prepare -> click 战斗开始 (preset team)
            (blank, 0.5),                          # 4: in-battle manual HUD -> click AUTO_COMBAT
            (blank, 2.5),                          # 5: settlement OCR screen -> click 确认
            (_hall_main_ranked_canvas(), 0.5),     # 6: back on main (now ranked!) -> verify & exit
        ]
        with ControlledClock() as clock:
            replay = HallReplay(frames, clock)
            task = replay.task

            def _fake_auto(appear_fn):
                return False if replay.index == 4 else None

            def _fake_ocr_boxes(area=None):
                if replay.index == 5:
                    return [
                        ((520, 140, 760, 180), "战斗结束"),
                        ((520, 320, 760, 360), "达成级别 A"),
                        ((500, 640, 600, 680), "再次挑战"),
                        ((1050, 640, 1150, 680), "确认"),
                    ]
                return []

            def _fake_rank_state():
                if replay.index == 2:
                    return "unranked"
                if replay.index == 6:
                    return "ranked"
                return "unknown"

            fixed_now = datetime(2026, 12, 14, 20, 0, 0)
            with (
                patch("tasks.hall_of_trials.hall_of_trials.detect_auto_combat_state", side_effect=_fake_auto),
                patch.object(task, "_detect_ocr_boxes", side_effect=_fake_ocr_boxes),
                patch.object(task, "_detect_rank_state", side_effect=_fake_rank_state),
                patch("tasks.base.season_countdown.datetime") as dt_mod,
            ):
                dt_mod.now.return_value = fixed_now
                self.assertTrue(task.run())

            self.assertEqual(
                replay.actions,
                [
                    (0, "HALL_OF_TRIALS_ENTRY"),
                    (1, "HALL_SEASON_START_POPUP"),
                    (2, "HALL_OF_TRIALS_CHOOSE_TEAM"),
                    (3, "HALL_OF_TRIALS_BATTLE_START"),
                    (4, AUTO_COMBAT.name),
                    (5, "HALL_SETTLEMENT_EXIT"),
                ],
            )
            task.config.task_delay.assert_called_once_with(target=datetime(2026, 12, 31, 18, 10, 0))

    def test_already_ranked_skips_combat_idempotently_and_delays_to_next_season(self) -> None:
        frames = [
            (_hall_main_ranked_canvas(), 0.5),
        ]
        with ControlledClock() as clock:
            replay = HallReplay(frames, clock)
            task = replay.task
            fixed_now = datetime(2026, 12, 14, 10, 0, 0)
            with (
                patch.object(task, "_detect_rank_state", return_value="ranked"),
                patch("tasks.base.season_countdown.datetime") as dt_mod,
            ):
                dt_mod.now.return_value = fixed_now
                self.assertTrue(task.run())

            self.assertEqual(task.exit_reason, "already_ranked")
            self.assertEqual(replay.actions, [])
            task.config.task_delay.assert_called_once_with(target=datetime(2026, 12, 30, 18, 10, 0))

    def test_unknown_rank_state_aborts_safely_without_entering_combat(self) -> None:
        frames = [(_hall_main_ranked_canvas(), 0.5)] * 4
        with ControlledClock() as clock:
            replay = HallReplay(frames, clock)
            task = replay.task
            with patch.object(task, "_detect_rank_state", return_value="unknown"):
                self.assertFalse(task.run())
            self.assertEqual(task.exit_reason, "rank_unknown")
            self.assertEqual(replay.actions, [])
            task.config.task_delay.assert_called_once_with(minute=60)

    def test_adversarial_spending_and_unequipped_popups_are_intercepted_and_cancelled(self) -> None:
        for expected_reason, modal_texts in (
            ("blocked_spending", ["消耗天空石购买挑战门票", "确认", "取消"]),
            ("blocked_unequipped", ["队伍中存在未佩戴装备的英雄，是否继续？", "确认", "取消"]),
        ):
            with self.subTest(expected_reason=expected_reason), ControlledClock() as clock:
                frames = [
                    (_hall_prepare_canvas(), 0.5),
                    (np.zeros((720, 1280, 3), dtype=np.uint8), 0.5),
                ]
                replay = HallReplay(frames, clock)
                task = replay.task
                orig_appear = task.appear

                def _appear_with_modal(button, interval=0, _replay=replay, _orig=orig_appear, **kwargs):
                    if _replay.index == 1 and button in (POPUP_CONFIRM, POPUP_CANCEL):
                        return True
                    return _orig(button, interval=interval, **kwargs)

                task.appear = _appear_with_modal
                with patch.object(
                    task,
                    "_detect_ocr_boxes",
                    return_value=[((350, 260, 900, 320), txt) for txt in modal_texts],
                ):
                    self.assertFalse(task.run())

                self.assertEqual(task.exit_reason, expected_reason)
                action_names = [name for _, name in replay.actions]
                self.assertIn(POPUP_CANCEL.name, action_names)
                self.assertNotIn(POPUP_CONFIRM.name, action_names)
                task.config.task_delay.assert_called_once_with(server_update=True)

    def test_rewards_popup_is_dismissed_and_never_misread_as_main_page(self) -> None:
        frames = [
            (_rewards_popup_canvas(), 0.5),
            (_hall_main_ranked_canvas(), 0.5),
        ]
        with ControlledClock() as clock:
            replay = HallReplay(frames, clock)
            task = replay.task
            self.assertTrue(task._is_hall_overlay())
            self.assertFalse(task._is_hall_main_page())
            with patch.object(task, "_detect_rank_state", return_value="ranked"):
                self.assertTrue(task.run())
            self.assertEqual(replay.actions, [(0, "HALL_REWARDS_POPUP")])

    def test_combat_result_leave_exits_settlement_cleanly(self) -> None:
        blank = np.zeros((720, 1280, 3), dtype=np.uint8)
        frames = [
            (_hall_prepare_canvas(), 0.5),
            (blank, 0.5),
            (_hall_main_ranked_canvas(), 0.5),
        ]
        with ControlledClock() as clock:
            replay = HallReplay(frames, clock)
            task = replay.task
            orig_appear = task.appear

            def _appear_leave(button, interval=0, **kwargs):
                if replay.index == 1 and button is COMBAT_RESULT_LEAVE:
                    return True
                return orig_appear(button, interval=interval, **kwargs)

            task.appear = _appear_leave
            with patch.object(task, "_detect_rank_state", return_value="ranked"):
                self.assertTrue(task.run())
            self.assertEqual(
                replay.actions,
                [(0, "HALL_OF_TRIALS_BATTLE_START"), (1, COMBAT_RESULT_LEAVE.name)],
            )

    def test_not_in_rotation_swipes_bounded_and_delays_to_server_update(self) -> None:
        empty_season = _compose(SEASON_CHECK.buttons[0].file)
        frames = [(empty_season, 0.5)] * 6
        with ControlledClock() as clock:
            replay = HallReplay(frames, clock)
            replay.drag = lambda p1, p2, **kw: replay.actions.append((replay.index, "drag"))
            self.assertFalse(replay.task.run())
            self.assertEqual(replay.task.exit_reason, "not_in_rotation")
            replay.task.config.task_delay.assert_called_once_with(server_update=True)


if __name__ == "__main__":
    unittest.main()

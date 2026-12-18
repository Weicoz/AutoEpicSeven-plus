"""Offline positive & adversarial tests for Hall of Trials deterministic automation."""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from module.base.base import ModuleBase
from module.config import server

server.set_lang("global_cn")

from tasks.base.assets.assets_base_popup import POPUP_CANCEL, POPUP_CONFIRM
from tasks.base.season_countdown import SeasonRemaining, parse_season_remaining
from tasks.dungeon.assets.assets_dungeon_action import AUTO_COMBAT, COMBAT_RESULT_LEAVE
from tasks.dungeon.assets.assets_dungeon_configs_combat_entry import SEASON_CHECK
from tasks.dungeon.assets.assets_dungeon_state import COMBAT_RESULT_CLEAR
from tasks.hall_of_trials.assets.assets_hall_of_trials import (
    HALL_NO_RANK,
    HALL_NO_SCORE,
    HALL_OF_TRIALS_BATTLE_START,
    HALL_OF_TRIALS_CHECK,
    HALL_OF_TRIALS_CHOOSE_TEAM,
    HALL_OF_TRIALS_ENTRY,
    HALL_OF_TRIALS_PREPARE_CHECK,
    HALL_OF_TRIALS_RESULT_CHECK,
    HALL_OF_TRIALS_RESULT_CONFIRM,
    HALL_REWARDS_POPUP,
    HALL_SEASON_START_POPUP,
    OCR_HALL_SEASON_REMAINING,
)
from tasks.hall_of_trials.hall_of_trials import HallOfTrials
from tasks.hall_of_trials.safety import (
    CHALLENGE_MODE_FORBIDDEN_AREA,
    classify_hall_rank_status,
    filter_modal_area_texts,
    inspect_hall_modal_safety,
    is_in_challenge_mode_zone,
    is_settlement_screen_text,
    pick_modal_cancel_box,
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
        "assets/global_cn/automaton_tower/AUTOMATON_TOWER_PREPARE_CHECK.png",
    )


def _cjk_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for candidate in (
        "msyh.ttc",
        "simhei.ttf",
        "simsun.ttc",
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/simhei.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    ):
        try:
            return ImageFont.truetype(candidate, size=size)
        except OSError:
            continue
    return ImageFont.load_default()


def _dimmed_prepare_with_3btn_unequipped_modal() -> np.ndarray:
    """Dimmed prepare backdrop overlaid with a realistic 3-button unequipped modal."""
    bg = (_hall_prepare_canvas().astype(np.float32) * 0.45).astype(np.uint8)
    pil = Image.fromarray(bg, mode="RGB")
    draw = ImageDraw.Draw(pil)
    # Centered modal card inside (260, 110, 1020, 620)
    draw.rectangle((310, 160, 970, 595), fill=(36, 42, 54), outline=(140, 150, 170), width=2)
    draw.text((430, 250), "队伍中有未佩戴装备的英雄，是否继续？", fill=(240, 240, 240), font=_cjk_font(24))
    # Authentic E7 3-button layout: left 取消 (425, 555), middle 确认 (639, 556), right 不再显示 (855, 556)
    for box, fill, label, tx in (
        ((355, 530, 495, 580), (95, 95, 105), "取消", 400),
        ((569, 531, 709, 581), (62, 128, 72), "确认", 614),
        ((775, 531, 935, 581), (70, 95, 130), "不再显示", 806),
    ):
        draw.rectangle(box, fill=fill, outline=(200, 200, 200), width=1)
        draw.text((tx, 542), label, fill=(255, 255, 255), font=_cjk_font(24))
    return np.array(pil)


def _dimmed_main_fade_in_with_bottom_challenge() -> np.ndarray:
    """0.55x dimmed main screen with persistent bottom-bar '挑战模式' label."""
    bg = (_hall_main_ranked_canvas().astype(np.float32) * 0.55).astype(np.uint8)
    pil = Image.fromarray(bg, mode="RGB")
    draw = ImageDraw.Draw(pil)
    draw.rectangle((708, 636, 868, 682), fill=(52, 62, 78))
    draw.text((739, 647), "挑战模式", fill=(210, 215, 225), font=_cjk_font(24))
    return np.array(pil)


def _ranked_multiline_canvas() -> np.ndarray:
    """Main screen with a realistic 2-line ranked status inside OCR_HALL_RANK_STATUS."""
    bg = _hall_main_ranked_canvas()
    pil = Image.fromarray(bg, mode="RGB")
    draw = ImageDraw.Draw(pil)
    draw.rectangle((1020, 130, 1230, 220), fill=(24, 20, 22))
    draw.text((1045, 138), "12,345名", fill=(245, 240, 230), font=_cjk_font(26))
    draw.text((1035, 178), "1,234,567分", fill=(245, 220, 150), font=_cjk_font(26))
    return np.array(pil)


def _ranked_out_of_rank_plain_score_canvas() -> np.ndarray:
    """Main screen matching live 08_hall_after_confirm ('排名之外' + plain '1,483,952' + '当前排名奖励')."""
    bg = _hall_main_ranked_canvas()
    pil = Image.fromarray(bg, mode="RGB")
    draw = ImageDraw.Draw(pil)
    draw.rectangle((1020, 130, 1230, 220), fill=(24, 20, 22))
    draw.text((1056, 138), "排名之外", fill=(245, 240, 230), font=_cjk_font(26))
    draw.text((1056, 176), "1,483,952", fill=(245, 220, 150), font=_cjk_font(26))
    draw.rectangle((900, 240, 1210, 365), fill=(24, 20, 22))
    draw.text((908, 244), "当前排名奖励", fill=(230, 225, 215), font=_cjk_font(22))
    draw.text((908, 332), "晋升排名奖励", fill=(230, 225, 215), font=_cjk_font(22))
    return np.array(pil)


def _hall_result_canvas() -> np.ndarray:
    return _compose(
        "assets/global_cn/hall_of_trials/HALL_OF_TRIALS_RESULT_CHECK.png",
        "assets/global_cn/hall_of_trials/HALL_OF_TRIALS_RESULT_CONFIRM.png",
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
        self.assertEqual(classify_hall_rank_status("A+级", "520,000分"), "ranked")
        self.assertEqual(classify_hall_rank_status("达成级别: S", ""), "ranked")
        self.assertEqual(classify_hall_rank_status("排名之外 1,483,952", ""), "ranked")
        self.assertEqual(classify_hall_rank_status("5,000", ""), "ranked")
        self.assertEqual(classify_hall_rank_status("排名之外", "当前排名奖励 100,000"), "ranked")
        self.assertEqual(classify_hall_rank_status("", ""), "unknown")
        self.assertEqual(classify_hall_rank_status("加载中"), "unknown")
        # Tail-letter noise, bare "排名之外", dates (slash or dot), and sub-1000 noise must NEVER be ranked.
        for noisy in (
            "剩余16天S",
            "剩余16天 S",
            "16天 A",
            "Rank D",
            "S",
            "排名之外",
            "999",
            "2026/10/08",
            "2026.10.08",
            "12.3456",
        ):
            with self.subTest(noisy=noisy):
                self.assertEqual(classify_hall_rank_status(noisy, ""), "unknown")

        # Modal area filter strictly excludes persistent y >= 630 bottom bar.
        filtered = filter_modal_area_texts([
            ((739, 647, 828, 675), "挑战模式"),
            ((500, 260, 820, 295), "正常提示"),
        ])
        self.assertEqual(filtered, ["正常提示"])
        self.assertIsNone(inspect_hall_modal_safety(filtered))

        # 3-button cancel picker selects left 取消 inside modal bounds (>=260),
        # never middle 确认, right 不再显示, or outside-left x < 260 controls.
        self.assertEqual(
            pick_modal_cancel_box([
                ((380, 540, 470, 572), "取消"),
                ((604, 540, 674, 572), "确认"),
                ((805, 540, 905, 572), "不再显示"),
            ]),
            (380, 540, 470, 572),
        )
        self.assertIsNone(
            pick_modal_cancel_box([
                ((100, 540, 180, 572), "取消"),
            ])
        )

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
    ui.interval_timer = dict()
    ui.handle_ui_recovery = lambda: False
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

        self.assertEqual(
            parse_season_remaining(Ocr(OCR_HALL_SEASON_REMAINING, lang="cn").ocr_single_line(main_unranked)),
            SeasonRemaining(days=16),
        )

    def test_all_five_i18n_files_have_hall_of_trials_task_translations(self) -> None:
        for locale in ("zh-CN", "zh-TW", "en-US", "ja-JP", "es-ES"):
            with self.subTest(locale=locale):
                path = Path(ROOT) / "module" / "config" / "i18n" / f"{locale}.json"
                raw_text = path.read_text(encoding="utf-8")
                self.assertNotIn("Task.HallOfTrials", raw_text)
                data = json.loads(raw_text)
                task_entry = data["Task"]["HallOfTrials"]
                self.assertTrue(task_entry["name"].strip())
                self.assertTrue(task_entry["help"].strip())

    def test_multiline_rank_ocr_reads_unranked_and_ranked_without_single_line_garble(self) -> None:
        unranked_ocr_canvas = _compose(
            "assets/global_cn/hall_of_trials/OCR_HALL_RANK_STATUS.png",
            "assets/global_cn/hall_of_trials/OCR_HALL_SCORE_RECORD.png",
        )
        ranked_ocr_canvas = _ranked_multiline_canvas()
        with ControlledClock() as clock:
            replay_u = HallReplay([(unranked_ocr_canvas, 0.5)], clock)
            # Bypass template shortcuts to test multi-line detect_and_ocr directly!
            with (
                patch.object(HALL_NO_RANK, "match_template_color", return_value=False),
                patch.object(HALL_NO_SCORE, "match_template_color", return_value=False),
            ):
                self.assertEqual(replay_u.task._detect_rank_state(), "unranked")

            replay_r = HallReplay([(ranked_ocr_canvas, 0.5)], clock)
            self.assertEqual(replay_r.task._detect_rank_state(), "ranked")

            replay_plain = HallReplay([(_ranked_out_of_rank_plain_score_canvas(), 0.5)], clock)
            self.assertEqual(replay_plain.task._detect_rank_state(), "ranked")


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

    def test_unsupported_language_delays_to_server_update(self) -> None:
        for lang in ("cn", "global_en"):
            with self.subTest(lang=lang), ControlledClock() as clock:
                replay = HallReplay([(np.zeros((720, 1280, 3), dtype=np.uint8), 0.5)], clock)
                server.set_lang(lang)
                try:
                    self.assertFalse(replay.task.run())
                finally:
                    server.set_lang("global_cn")
                replay.task.config.task_delay.assert_called_once_with(server_update=True)

    def test_dimmed_prepare_with_real_3_button_unequipped_modal_intercepted_without_deadlock(self) -> None:
        modal_frame = _dimmed_prepare_with_3btn_unequipped_modal()
        frames = [
            (_hall_prepare_canvas(), 0.5),
            (modal_frame, 0.5),
        ]
        with ControlledClock() as clock:
            replay = HallReplay(frames, clock)
            task = replay.task
            # Step 0: live prepare -> clicks BATTLE_START.
            # Step 1: dimmed prepare (0.45x) + real 3-button unequipped modal (NO OCR mock, NO POPUP_CANCEL mock!).
            self.assertFalse(task.run())
            self.assertEqual(task.exit_reason, "blocked_unequipped")
            self.assertFalse(task._is_hall_prepare_page())
            self.assertTrue(task._is_dimmed_hall_backdrop())
            action_names = [name for _, name in replay.actions]
            self.assertEqual(action_names, ["HALL_OF_TRIALS_BATTLE_START", "HALL_MODAL_CANCEL"])
            cancel_area = next(area for _, name, area in replay.click_areas if name == "HALL_MODAL_CANCEL")
            cx = (cancel_area[0] + cancel_area[2]) / 2.0
            self.assertLess(cx, 580)
            task.config.task_delay.assert_called_once_with(server_update=True)

    def test_dimmed_main_fade_in_with_bottom_challenge_mode_does_not_false_block(self) -> None:
        fade_in = _dimmed_main_fade_in_with_bottom_challenge()
        frames = [
            (_hall_prepare_canvas(), 0.5),
            (fade_in, 2.5),  # real OCR reads bottom '挑战模式' at y=647..675 -> MUST NOT block!
            (_hall_main_ranked_canvas(), 0.5),
        ]
        with ControlledClock() as clock:
            replay = HallReplay(frames, clock)
            task = replay.task
            with patch.object(task, "_detect_rank_state", return_value="ranked"):
                self.assertTrue(task.run())
            self.assertIsNone(task.exit_reason)
            self.assertEqual(replay.actions, [(0, "HALL_OF_TRIALS_BATTLE_START")])

    def test_combat_result_clear_blocks_spending_modal_before_fallback_click(self) -> None:
        blank = np.zeros((720, 1280, 3), dtype=np.uint8)
        frames = [
            (_hall_prepare_canvas(), 0.5),
            (blank, 2.5),
        ]
        with ControlledClock() as clock:
            replay = HallReplay(frames, clock)
            task = replay.task
            orig_appear = task.appear

            def _appear_clear(button, interval=0, **kwargs):
                if replay.index == 1 and button is COMBAT_RESULT_CLEAR:
                    return True
                return orig_appear(button, interval=interval, **kwargs)

            task.appear = _appear_clear
            with patch.object(
                task,
                "_detect_ocr_boxes",
                return_value=[
                    ((360, 260, 880, 310), "消耗天空石购买入场券"),
                    ((390, 540, 470, 572), "取消"),
                ],
            ):
                self.assertFalse(task.run())

            self.assertEqual(task.exit_reason, "blocked_spending")
            action_names = [name for _, name in replay.actions]
            self.assertIn("HALL_MODAL_CANCEL", action_names)
            self.assertNotIn("HALL_SETTLEMENT_LEAVE", action_names)
            self.assertNotIn("HALL_SETTLEMENT_CONFIRM", action_names)

    def test_settlement_and_start_deadlines_are_non_resettable(self) -> None:
        blank = np.zeros((720, 1280, 3), dtype=np.uint8)
        # 1. Stuck COMBAT_RESULT_LEAVE must hit SETTLEMENT_TIMEOUT_SECONDS instead of resetting forever.
        for marker in (COMBAT_RESULT_LEAVE, COMBAT_RESULT_CLEAR):
            with self.subTest(stuck_marker=marker.name), ControlledClock() as clock:
                frames = [(_hall_prepare_canvas(), 0.5)] + [(blank, 5.0) for _ in range(12)]
                replay = HallReplay(frames, clock)
                task = replay.task
                orig_appear = task.appear

                def _appear_stuck(button, interval=0, _r=replay, _o=orig_appear, _m=marker, **kwargs):
                    if _r.index >= 1 and button is _m:
                        return True
                    return _o(button, interval=interval, **kwargs)

                task.appear = _appear_stuck
                with patch.object(task, "_detect_ocr_boxes", return_value=[]):
                    self.assertEqual(task._run_battle(skip_first_screenshot=True), "failed")
                self.assertEqual(task.exit_reason, "settlement_timeout")

        # 2. Unresponsive BATTLE_START stops cleanly at START_MAX_ATTEMPTS.
        with ControlledClock() as clock:
            frames = [(_hall_prepare_canvas(), 6.5) for _ in range(10)]
            replay = HallReplay(frames, clock)
            task = replay.task
            self.assertEqual(task._run_battle(skip_first_screenshot=True), "failed")
            self.assertEqual(task.exit_reason, "battle_start_failed")
            self.assertEqual(
                [name for _, name in replay.actions].count("HALL_OF_TRIALS_BATTLE_START"),
                task.START_MAX_ATTEMPTS,
            )

    def test_result_template_fast_confirms_and_reuses_single_ocr_on_clear(self) -> None:
        # 1. Dedicated Result/Confirm template clicks confirm immediately and returns settled.
        result_frame = _hall_result_canvas()
        self.assertTrue(HALL_OF_TRIALS_RESULT_CHECK.match_template_color(result_frame, threshold=30))
        self.assertTrue(HALL_OF_TRIALS_RESULT_CONFIRM.match_template_color(result_frame, threshold=30))
        with ControlledClock() as clock:
            replay = HallReplay(
                [
                    (_hall_prepare_canvas(), 0.5),
                    (result_frame, 2.5),
                    (_ranked_out_of_rank_plain_score_canvas(), 0.5),
                ],
                clock,
            )
            self.assertTrue(replay.task.run())
            self.assertEqual(
                replay.actions,
                [(0, "HALL_OF_TRIALS_BATTLE_START"), (1, "HALL_OF_TRIALS_RESULT_CONFIRM")],
            )

        # 2. Stuck Result screen hits non-resettable settlement_timeout.
        with ControlledClock() as clock:
            frames = [(_hall_prepare_canvas(), 0.5)] + [(result_frame, 5.0) for _ in range(12)]
            replay2 = HallReplay(frames, clock)
            self.assertEqual(replay2.task._run_battle(skip_first_screenshot=True), "failed")
            self.assertEqual(replay2.task.exit_reason, "settlement_timeout")

        # 3. Spending modal overlapping Result screen is blocked before confirming.
        with ControlledClock() as clock:
            replay3 = HallReplay([(_hall_prepare_canvas(), 0.5), (result_frame, 2.5)], clock)
            with patch.object(
                replay3.task,
                "_detect_ocr_boxes",
                return_value=[
                    ((360, 260, 880, 310), "消耗天空石购买入场券"),
                    ((390, 540, 470, 572), "取消"),
                ],
            ):
                self.assertEqual(replay3.task._run_battle(skip_first_screenshot=True), "blocked")
            self.assertEqual(replay3.task.exit_reason, "blocked_spending")
            self.assertNotIn("HALL_OF_TRIALS_RESULT_CONFIRM", [n for _, n in replay3.actions])

        # 4. COMBAT_RESULT_CLEAR branch performs at most 1 OCR call per retry (no double OCR).
        blank = np.zeros((720, 1280, 3), dtype=np.uint8)
        with ControlledClock() as clock:
            replay4 = HallReplay(
                [(_hall_prepare_canvas(), 0.5), (blank, 2.5), (_hall_main_ranked_canvas(), 0.5)],
                clock,
            )
            orig_appear = replay4.task.appear

            def _appear_clear(button, interval=0, **kwargs):
                if replay4.index == 1 and button is COMBAT_RESULT_CLEAR:
                    return True
                return orig_appear(button, interval=interval, **kwargs)

            replay4.task.appear = _appear_clear
            with patch.object(replay4.task, "_detect_ocr_boxes", return_value=[]) as ocr_mock:
                self.assertEqual(replay4.task._run_battle(skip_first_screenshot=True), "settled")
            self.assertEqual(ocr_mock.call_count, 1)

        # 5. P2-2: RESULT_CHECK without RESULT_CONFIRM resets settlement_retry to throttle OCR.
        result_check_only = _compose("assets/global_cn/hall_of_trials/HALL_OF_TRIALS_RESULT_CHECK.png")
        with ControlledClock() as clock:
            replay5 = HallReplay(
                [
                    (_hall_prepare_canvas(), 0.5),
                    (result_check_only, 0.5),  # t=0.5 -> first settlement_retry fires (1st OCR call)
                    (result_check_only, 0.5),  # t=1.0 -> throttled (< 2.0s)
                    (result_check_only, 1.5),  # t=1.5 -> throttled (< 2.0s), then advances to t=3.0
                    (result_frame, 0.5),       # t=3.0 -> settlement_retry fires & clicks confirm (2nd OCR call)
                    (_hall_main_ranked_canvas(), 0.5),
                ],
                clock,
            )
            with patch.object(replay5.task, "_detect_ocr_boxes", return_value=[]) as ocr_mock5:
                self.assertEqual(replay5.task._run_battle(skip_first_screenshot=True), "settled")
            self.assertEqual(ocr_mock5.call_count, 2)
            self.assertEqual(
                replay5.actions,
                [(0, "HALL_OF_TRIALS_BATTLE_START"), (4, "HALL_OF_TRIALS_RESULT_CONFIRM")],
            )

    def test_scheduler_preserves_17_day_next_run_without_hot_loop(self) -> None:
        from datetime import timedelta
        from tempfile import TemporaryDirectory

        from module.config.config import AzurLaneConfig, name_to_function
        from module.config.config_updater import ConfigUpdater
        from module.config.deep import deep_set

        template = json.loads((ROOT / "config/template.json").read_text(encoding="utf-8"))
        soon = (datetime.now() + timedelta(hours=1)).replace(microsecond=0)
        for name in list(template.keys()):
            if isinstance(template[name], dict) and "Scheduler" in template[name]:
                deep_set(template, f"{name}.Scheduler.Enable", name == "HallOfTrials")
                if name != "HallOfTrials":
                    deep_set(template, f"{name}.Scheduler.NextRun", str(soon))
        with TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "hall_sched.json"
            cfg_path.write_text(json.dumps(template, ensure_ascii=False, indent=2), encoding="utf-8")
            cfg = AzurLaneConfig("template-hall-sched-offline")

            def _read(*args, **kwargs):
                return ConfigUpdater().config_update(json.loads(cfg_path.read_text(encoding="utf-8")))

            def _write(name, data, **kwargs):
                cfg_path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

            with (
                patch.object(cfg, "read_file", side_effect=_read),
                patch.object(cfg, "write_file", side_effect=_write),
                patch.object(AzurLaneConfig, "is_hoarding_task", False),
            ):
                cfg.load()
                cfg.task = name_to_function("HallOfTrials")
                cfg.bind(cfg.task)
                target = (datetime.now() + timedelta(days=17)).replace(microsecond=0)
                cfg.task_delay(target=target)

                for _ in range(3):
                    cfg.update()
                    nxt = cfg.get_next()
                    self.assertNotIn("HallOfTrials", [t.command for t in cfg.pending_task])
                    self.assertIn("HallOfTrials", [t.command for t in cfg.waiting_task])
                    self.assertNotEqual(nxt.command, "HallOfTrials" if cfg.pending_task else "")
                    self.assertEqual(cfg.cross_get("HallOfTrials.Scheduler.NextRun"), target)

                # Stale >40d future timestamp is still clamped to now.
                deep_set(cfg.data, "HallOfTrials.Scheduler.NextRun", datetime.now() + timedelta(days=41))
                cfg.config_override()
                self.assertLessEqual(cfg.cross_get("HallOfTrials.Scheduler.NextRun"), datetime.now())

    def test_return_to_main_waits_on_dimmed_loading_spinner_and_caps_back_clicks(self) -> None:
        from tasks.base.assets.assets_base_page import BACK

        bright_back = _compose(
            "assets/global_cn/hall_of_trials/HALL_OF_TRIALS_CHECK.png",
            BACK.buttons[0].file,
        )
        dimmed_spinner = (bright_back.astype(np.float32) * 0.45).astype(np.uint8)
        self.assertTrue(BACK.match_template(dimmed_spinner))
        self.assertFalse(BACK.match_template_color(dimmed_spinner, threshold=45))
        self.assertTrue(BACK.match_template_color(bright_back, threshold=45))

        # 1. Dimmed loading-spinner frames do NOT trigger BACK spam; bright frame clicks once -> main.
        with ControlledClock() as clock:
            replay = HallReplay(
                [
                    (dimmed_spinner, 1.0),
                    (dimmed_spinner, 1.0),
                    (dimmed_spinner, 1.0),
                    (bright_back, 1.0),
                    (np.zeros((720, 1280, 3), dtype=np.uint8), 1.0),
                ],
                clock,
            )
            task = replay.task
            del task.__dict__["_return_to_main"]
            task.is_in_main = lambda interval=0: replay.index >= 4
            self.assertTrue(task._return_to_main())
            self.assertEqual(replay.actions, [(3, "BACK")])

        # 2. Permanently stuck bright BACK stops at RETURN_MAX_BACK_CLICKS and immutable 30s timeout.
        with ControlledClock() as clock:
            replay2 = HallReplay([(bright_back, 2.5) for _ in range(16)], clock)
            task2 = replay2.task
            del task2.__dict__["_return_to_main"]
            task2.is_in_main = lambda interval=0: False
            self.assertFalse(task2._return_to_main())
            back_count = [n for _, n in replay2.actions].count("BACK")
            self.assertLessEqual(back_count, task2.RETURN_MAX_BACK_CLICKS)

    def test_p2b_dark_non_battle_frame_does_not_clear_stuck_record(self) -> None:
        # Dark navy backdrop (similar to Result screen) must NOT satisfy color-checked AUTO_COMBAT_EXIST.
        dark_backdrop = np.full((720, 1280, 3), (14, 24, 46), dtype=np.uint8)
        with ControlledClock() as clock:
            replay = HallReplay(
                [
                    (_hall_prepare_canvas(), 0.5),
                    (dark_backdrop, 0.5),
                    (_hall_main_ranked_canvas(), 0.5),
                ],
                clock,
            )
            task = replay.task
            stuck_clears = []
            task.device.stuck_record_clear = lambda: stuck_clears.append(replay.index)
            with patch.object(task, "_detect_ocr_boxes", return_value=[]):
                self.assertEqual(task._run_battle(skip_first_screenshot=True), "settled")
            self.assertNotIn(1, stuck_clears)


if __name__ == "__main__":
    unittest.main()

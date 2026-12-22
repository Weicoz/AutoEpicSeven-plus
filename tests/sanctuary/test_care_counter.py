"""Regression tests for Forest of Elves CARE counter gating.

The CARE icon stays visible with 照料(0/3); clicking it only shows
"请稍后再试。" so readiness requires a live positive counter.
"""

import unittest
from collections import deque
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

from module.config import server

server.set_lang("global_cn")

from module.base.button import ClickButton
from module.base.timer import Timer
from module.device.device import Device
from tasks.sanctuary.assets.assets_sanctuary_forest_of_elves import (
    CARE,
    CLAIM_REWARDS,
)
from tasks.sanctuary.sanctuary import OcrCareCount, Sanctuary
from tests.support.offline import ROOT, ControlledClock, record_action, record_frame


def care_image() -> np.ndarray:
    button = CARE.buttons[0]
    asset = np.array(Image.open(ROOT / button.file).convert("RGB"))
    icon = asset[button.area[1]:button.area[3], button.area[0]:button.area[2]]
    image = np.zeros((720, 1280, 3), dtype=np.uint8)
    image[button.area[1]:button.area[3], button.area[0]:button.area[2]] = icon
    return image


class CareClaimReplay:
    stuck_record_add = Device.stuck_record_add
    stuck_record_clear = Device.stuck_record_clear
    stuck_record_check = Device.stuck_record_check
    click_record_add = Device.click_record_add
    click_record_clear = Device.click_record_clear
    click_record_check = Device.click_record_check
    handle_control_check = Device.handle_control_check

    def __init__(self, clock, initial_charges, *, missed_clicks=0, sticky=False):
        self.clock = clock
        self.initial_charges = initial_charges
        self.missed_clicks = missed_clicks
        self.sticky = sticky
        self.image = care_image()
        self.detect_record = set()
        self.click_record = deque(maxlen=30)
        self.stuck_timer = Timer(60, count=60).start()
        self.actions = []
        self.care_clicks = 0
        self.frames = 0
        self.task = Sanctuary.__new__(Sanctuary)
        self.task.config = SimpleNamespace(
            Emulator_PackageName="com.stove.epic7.google",
            Emulator_GameLanguage="cn",
            Scheduler_ServerUpdate="02:00",
            task_call=Mock(),
            task_delay=Mock(),
            cross_set=Mock(),
            cross_get=lambda path, default=None: True if path == "MissionReward.Scheduler.Enable" else default,
        )
        self.task.interval_timer = {}
        self.task.device = self
        self.task.handle_touch_to_close = lambda **kwargs: False
        self.task.ui_additional = lambda: False
        self.task.handle_network_error = lambda: False
        self.task._ocr_daily_care_count = self.care_count

    def care_count(self):
        if self.sticky:
            return 1, self.initial_charges - 1, self.initial_charges
        consumed = max(0, self.care_clicks - self.missed_clicks)
        current = max(0, self.initial_charges - consumed)
        return current, self.initial_charges - current, self.initial_charges

    def screenshot(self):
        self.frames += 1
        if self.frames > 200:
            raise AssertionError("CARE claim loop exceeded its bounded observations")
        self.clock.advance(0.5)
        record_frame("care-claim-replay")
        return self.image

    def click(self, button):
        self.handle_control_check(button)
        self.actions.append(record_action(button.name))
        if getattr(button, "name", None) == CARE.name:
            self.care_clicks += 1


class OcrCareCountTests(unittest.TestCase):
    def test_parses_counter_variants_and_rejects_invalid_values(self):
        ocr = OcrCareCount(ClickButton((0, 0, 10, 10), name="CareCount"), lang="cn", name="CareCount")
        cases = (
            ("照料(0/3)", (0, 3, 3)),
            ("照料(3/3)", (3, 0, 3)),
            ("照料(1／3)", (1, 2, 3)),
            ("Care(2/3)", (2, 1, 3)),
            ("O/3", (0, 3, 3)),
            ("照料(0/0)", (0, 0, 0)),
            ("照料(4/3)", (0, 0, 0)),
            ("", (0, 0, 0)),
            ("请稍后再试", (0, 0, 0)),
        )
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(ocr.format_result(ocr.after_process(raw)), expected)


class CareReadyTests(unittest.TestCase):
    def setUp(self):
        server.set_lang("global_cn")

    def test_care_ready_requires_positive_counter_when_icon_matches(self):
        task = Sanctuary.__new__(Sanctuary)
        task.device = SimpleNamespace(image=care_image(), stuck_record_add=lambda button: None)
        task.interval_timer = {}
        self.assertTrue(CARE.match_template_luma(task.device.image, similarity=0.8))
        self.assertTrue(CARE.match_color(task.device.image, threshold=30))

        task._ocr_daily_care_count = Mock(return_value=(0, 3, 3))
        self.assertFalse(task._care_ready(interval=0))
        task._ocr_daily_care_count = Mock(return_value=(0, 0, 0))
        self.assertFalse(task._care_ready(interval=0))
        task._ocr_daily_care_count = Mock(return_value=(4, 0, 3))
        self.assertFalse(task._care_ready(interval=0))
        task._ocr_daily_care_count = Mock(return_value=(1, 2, 3))
        self.assertTrue(task._care_ready(interval=0))


class CareClaimLoopTests(unittest.TestCase):
    def setUp(self):
        server.set_lang("global_cn")
        self.clock = ControlledClock()
        self.clock.__enter__()
        self.addCleanup(self.clock.__exit__, None, None, None)

    def test_care_claims_stop_after_charges_reach_zero(self):
        replay = CareClaimReplay(self.clock, initial_charges=3)
        with patch.object(CLAIM_REWARDS, "match_multi_template", return_value=[]):
            self.assertTrue(replay.task._daily_claim_rewards())
        self.assertEqual(replay.actions, ["CARE"] * 3)
        self.assertEqual(replay.care_clicks, 3)

    def test_zero_care_counter_needs_no_click(self):
        replay = CareClaimReplay(self.clock, initial_charges=0)
        with patch.object(CLAIM_REWARDS, "match_multi_template", return_value=[]):
            self.assertFalse(replay.task._daily_claim_rewards())
        self.assertEqual(replay.actions, [])
        self.assertEqual(replay.care_clicks, 0)

    def test_care_claim_tolerates_one_dropped_click(self):
        replay = CareClaimReplay(self.clock, initial_charges=3, missed_clicks=1)
        with patch.object(CLAIM_REWARDS, "match_multi_template", return_value=[]):
            self.assertTrue(replay.task._daily_claim_rewards())
        self.assertEqual(replay.actions, ["CARE"] * 4)
        self.assertEqual(replay.care_clicks, 4)

    def test_care_claim_stops_at_click_budget_when_counter_never_drops(self):
        replay = CareClaimReplay(self.clock, initial_charges=3, sticky=True)
        with patch.object(CLAIM_REWARDS, "match_multi_template", return_value=[]):
            self.assertTrue(replay.task._daily_claim_rewards())
        limit = replay.task.DAILY_FOREST_CARE_MAX_CLICKS
        self.assertGreaterEqual(limit, 5)
        self.assertLess(limit, 12)
        self.assertEqual(replay.actions, ["CARE"] * limit)
        self.assertEqual(replay.care_clicks, limit)


if __name__ == "__main__":
    unittest.main()

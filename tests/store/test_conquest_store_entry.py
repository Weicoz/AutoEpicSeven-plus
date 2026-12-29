from module.config import server as _test_server

_test_server.set_lang("global_cn")

"""Offline regressions for outer store sidebar shifts and conquest store entry."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np

from module.base.utils import load_image
from tasks.store.assets.assets_store_entries import (
    COMMON_STORE_CHECK,
    COMMON_STORE_ENTRY,
    CONQUEST_POINTS_STORE_CHECK,
    CONQUEST_POINTS_STORE_ENTRY,
    SUB_STORE_ENTRY,
)
from tasks.store.current import CurrentStore
from tests.support.history_fixtures import MANIFEST
from tests.support.offline import fixture_image


def _build_shifted_entry_frame(
    base_image: np.ndarray,
    *,
    shift_y: float,
    nebula_lift: tuple[int, int, int] = (14, 15, 19),
    subpixel_blur_sigma: float = 0.0,
) -> np.ndarray:
    """Shift the left store sidebar vertically with fractional resampling and nebula brightening."""
    frame = base_image.copy()
    sidebar = base_image[:, :220].copy()
    matrix = np.float32([[1.0, 0.0, 0.0], [0.0, 1.0, shift_y]])
    shifted = cv2.warpAffine(
        sidebar,
        matrix,
        (sidebar.shape[1], sidebar.shape[0]),
        flags=cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_REPLICATE,
    )
    if subpixel_blur_sigma > 0:
        shifted = cv2.GaussianBlur(shifted, (3, 3), subpixel_blur_sigma)
    # Apply the measured lower-left nebula brightening around the shifted icon row.
    target_y = round(528 + shift_y)
    y0 = max(0, target_y - 16)
    y1 = min(frame.shape[0], target_y + 40)
    lifted = shifted[y0:y1, :180].astype(np.int16) + np.array(nebula_lift, dtype=np.int16)
    shifted[y0:y1, :180] = np.clip(lifted, 0, 255).astype(np.uint8)
    # Promotional rows shift the sidebar list, not the store title header.
    shifted[:70] = base_image[:70, :220]
    frame[:, :220] = shifted
    return frame


def _build_conquest_selected_frame(
    base_image: np.ndarray,
    *,
    target_y: float,
    blur_sigma: float = 0.0,
) -> np.ndarray:
    """Place CONQUEST_POINTS_STORE_CHECK at target_y (optionally subpixel-shifted)."""
    frame = base_image.copy()
    check_button = CONQUEST_POINTS_STORE_CHECK.data_buttons["share"]
    asset_full = load_image(check_button.file)
    x1, y1, x2, y2 = check_button.area
    dy = target_y - y1
    matrix = np.float32([[1.0, 0.0, 0.0], [0.0, 1.0, dy]])
    warped = cv2.warpAffine(
        asset_full,
        matrix,
        (asset_full.shape[1], asset_full.shape[0]),
        flags=cv2.INTER_LINEAR,
    )
    ty = int(target_y)
    patch = warped[ty : ty + (y2 - y1), x1:x2]
    if blur_sigma > 0:
        patch = cv2.GaussianBlur(patch, (5, 5), blur_sigma)
    # Clear the old unselected icon region so only the selected check icon is present.
    frame[280:715, 20:64] = (24, 34, 62)
    frame[ty : ty + (y2 - y1), x1:x2] = patch
    return frame


class _OfflineStoreDevice:
    def __init__(self, frames: list[np.ndarray]):
        self._frames = list(frames)
        self._index = 0
        self.image = self._frames[0]
        self.clicks: list[tuple[int, int, int, int]] = []
        self.detect_record: set[str] = set()

    def screenshot(self) -> np.ndarray:
        if self._index + 1 < len(self._frames):
            self._index += 1
        self.image = self._frames[self._index]
        return self.image

    def click(self, button, *_args, **_kwargs) -> None:
        self.clicks.append(tuple(int(v) for v in button.button))

    def stuck_record_add(self, button) -> None:
        self.detect_record.add(str(button))


class ConquestStoreEntryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cooldown_frame = fixture_image(
            MANIFEST, "legacy-store-inheritance-cooldown-20260925"
        )
        cls.charms_frame = fixture_image(MANIFEST, "legacy-store-inheritance-charms")
        cls.reward_dim_frame = fixture_image(MANIFEST, "store-daily-free-reward-20261014")
        cls.gift_popup_dim_frame = fixture_image(MANIFEST, "gift-popup-8")
        cls.gift_price_dim_frame = fixture_image(MANIFEST, "gift-price-info")

    def setUp(self):
        previous_lang = _test_server.lang
        self.addCleanup(_test_server.set_lang, previous_lang)
        _test_server.set_lang("global_cn")

    def _make_store(self, frames: list[np.ndarray]) -> CurrentStore:
        store = CurrentStore.__new__(CurrentStore)
        store.config = SimpleNamespace()
        store.device = _OfflineStoreDevice(frames)
        store.interval_timer = {}
        store.ui_additional_calls = 0

        def _ui_additional() -> bool:
            store.ui_additional_calls += 1
            return False

        store.ui_additional = _ui_additional
        store._load_sub_store_entry_search()
        return store

    def test_shifted_subpixel_conquest_entry_below_default_threshold_still_enters(self):
        # Reproduce the 2026-12-18 failure geometry: promotional entries shift
        # CONQUEST_POINTS_STORE_ENTRY from y=528 down to y=598.5 over the brighter
        # lower-left nebula, dropping default match_template(0.85) below 0.85.
        degraded_entry = _build_shifted_entry_frame(
            self.cooldown_frame,
            shift_y=70.5,
            nebula_lift=(15, 17, 21),
            subpixel_blur_sigma=1.05,
        )
        selected_frame = _build_conquest_selected_frame(self.cooldown_frame, target_y=597.0)

        store = self._make_store([degraded_entry, selected_frame])
        self.assertFalse(
            CONQUEST_POINTS_STORE_ENTRY.match_template(degraded_entry, similarity=0.85),
            "Test fixture must reproduce raw similarity < 0.85 failure mode",
        )

        self.assertTrue(store._enter_conquest_points_store(skip_first_screenshot=True))
        self.assertEqual(len(store.device.clicks), 1)
        x1, y1, x2, y2 = store.device.clicks[0]
        self.assertGreaterEqual(x1, 24)
        self.assertLessEqual(x2, 54)
        self.assertGreaterEqual(y1, 595)
        self.assertLessEqual(y2, 625)

    def test_outer_store_search_covers_extra_promo_row_below_legacy_y672(self):
        # One more promo entry shifts CONQUEST_POINTS_STORE_ENTRY to y=668..692,
        # past legacy SUB_STORE_ENTRY.area[3] == 672.
        self.assertGreaterEqual(SUB_STORE_ENTRY.area[3], 672)
        shifted_low = _build_shifted_entry_frame(
            self.cooldown_frame,
            shift_y=140.25,
            nebula_lift=(16, 17, 20),
            subpixel_blur_sigma=0.6,
        )
        selected_low = _build_conquest_selected_frame(self.cooldown_frame, target_y=667.0)

        store = self._make_store([shifted_low, selected_low])
        self.assertGreaterEqual(CONQUEST_POINTS_STORE_ENTRY.search[3], 715)
        self.assertTrue(store._enter_conquest_points_store(skip_first_screenshot=True))
        self.assertEqual(len(store.device.clicks), 1)
        _, y1, _, y2 = store.device.clicks[0]
        self.assertGreaterEqual(y1, 665)
        self.assertLessEqual(y2, 696)

    def test_subpixel_degraded_conquest_check_is_accepted_while_unselected_is_rejected(self):
        degraded_selected = _build_conquest_selected_frame(
            self.cooldown_frame,
            target_y=597.5,
            blur_sigma=1.9,
        )
        store = self._make_store([degraded_selected])
        self.assertFalse(
            CONQUEST_POINTS_STORE_CHECK.match_template(degraded_selected, similarity=0.85),
            "Test fixture must exercise fallback path for CONQUEST_POINTS_STORE_CHECK",
        )
        self.assertTrue(store._match_sub_store_check(CONQUEST_POINTS_STORE_CHECK))

        # Unselected store page and dimmed overlays must never match check.
        for negative in (
            self.cooldown_frame,
            self.reward_dim_frame,
            self.gift_popup_dim_frame,
            self.gift_price_dim_frame,
        ):
            store.device.image = negative
            self.assertFalse(store._match_sub_store_check(CONQUEST_POINTS_STORE_CHECK))

    def test_dimmed_overlays_never_trigger_fallback_click_and_delegate_to_ui_additional(self):
        for name, dimmed in (
            ("reward_overlay", self.reward_dim_frame),
            ("gift_popup", self.gift_popup_dim_frame),
            ("gift_price_info", self.gift_price_dim_frame),
        ):
            with self.subTest(overlay=name):
                selected = _build_conquest_selected_frame(self.cooldown_frame, target_y=526.0)
                store = self._make_store([dimmed, self.cooldown_frame, selected])
                self.assertFalse(
                    store._click_sub_store_entry(CONQUEST_POINTS_STORE_ENTRY, interval=2)
                )
                self.assertEqual(store.device.clicks, [])

                # Full navigation loop: frame 0 dimmed -> ui_additional; frame 1 clicks entry;
                # frame 2 sees CONQUEST_POINTS_STORE_CHECK and exits.
                self.assertTrue(store._enter_conquest_points_store(skip_first_screenshot=True))
                self.assertEqual(store.ui_additional_calls, 1)
                self.assertEqual(len(store.device.clicks), 1)
                self.assertEqual(store.device.clicks[0], (27, 528, 51, 552))

    def test_fallback_click_respects_retry_interval(self):
        degraded_entry = _build_shifted_entry_frame(
            self.cooldown_frame,
            shift_y=70.5,
            nebula_lift=(15, 17, 21),
            subpixel_blur_sigma=1.05,
        )
        store = self._make_store([degraded_entry])
        self.assertFalse(
            CONQUEST_POINTS_STORE_ENTRY.match_template(degraded_entry, similarity=0.85)
        )
        now = [100.0]
        with patch("module.base.timer.time", side_effect=lambda: now[0]):
            self.assertTrue(store._click_sub_store_entry(CONQUEST_POINTS_STORE_ENTRY, interval=2))
            self.assertEqual(len(store.device.clicks), 1)

            # Still inside the 2s interval: must not click again.
            now[0] = 100.5
            self.assertFalse(
                store._click_sub_store_entry(CONQUEST_POINTS_STORE_ENTRY, interval=2)
            )
            self.assertEqual(len(store.device.clicks), 1)

            # After interval elapses: retry click is allowed.
            now[0] = 102.5
            self.assertTrue(store._click_sub_store_entry(CONQUEST_POINTS_STORE_ENTRY, interval=2))
            self.assertEqual(len(store.device.clicks), 2)

    def test_normal_historical_store_frames_still_match_exact_coordinates(self):
        for frame, expected_box in (
            (self.cooldown_frame, (27, 528, 51, 552)),
            (self.charms_frame, (27, 449, 51, 473)),
        ):
            store = self._make_store([frame])
            self.assertTrue(
                store._click_sub_store_entry(CONQUEST_POINTS_STORE_ENTRY, interval=0)
            )
            self.assertEqual(store.device.clicks, [expected_box])
            self.assertTrue(store._match_sub_store_check(COMMON_STORE_CHECK))
            self.assertFalse(store._click_sub_store_entry(COMMON_STORE_ENTRY, interval=0))

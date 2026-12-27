# ruff: noqa: E402
"""Account-rank and entry recognition on registered navigation captures."""

import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from module.config import server

server.set_lang('cn')

from module.ocr.ocr import Ocr
from tasks.base.account_level import AccountLevel, parse_account_level
from tasks.base.assets.assets_base_main_page import OCR_ACCOUNT_LEVEL
from tasks.base.assets.assets_base_page import (
    MAIN_GOTO_COMMON_ACTIVITY,
    MAIN_GOTO_SECRET_SHOP,
)
from tasks.base.page import Page, page_main, page_secret_shop
from tasks.base.ui import UI
from tests.support.history_fixtures import MANIFEST, input_root
from tests.support.history_fixtures import read_input as load_image
from tests.support.history_main_navigation import Route, frame
from tests.support.offline import fixture_image

WORKTREE = Path(__file__).resolve().parents[2]
SAMPLE = input_root('main_navigation') / 'srank20_20260919.png'


class RankTests(unittest.TestCase):
    def test_real_rank_and_super_rank_ocr_use_same_crop(self):
        reader = Ocr(OCR_ACCOUNT_LEVEL, lang='cn')
        for path, expected in (
            (WORKTREE / 'assets/share/base/main_page/OCR_ACCOUNT_LEVEL.png', AccountLevel('rank', 69)),
            (SAMPLE, AccountLevel('srank', 20)),
        ):
            with self.subTest(path=path.name):
                text = reader.ocr_single_line(load_image(path))
                self.assertEqual(parse_account_level(text), expected)


class MatchingTests(unittest.TestCase):
    def tearDown(self):
        server.set_lang('cn')
        Page.clear_connection()

    def test_real_super_rank_page_and_global_entries(self):
        server.set_lang('global_cn')
        ui = UI.__new__(UI)
        ui.config = SimpleNamespace(Emulator_GameLanguage='cn')
        ui.device = SimpleNamespace(image=load_image(SAMPLE), stuck_record_add=Mock())
        self.assertTrue(ui.is_in_main())
        activity = ui._ui_match_route_entry(page_main, MAIN_GOTO_COMMON_ACTIVITY)
        self.assertIsNotNone(activity)
        self.assertLessEqual(abs(activity.button[1] - 484), 2)
        shop = ui._ui_match_route_entry(page_main, MAIN_GOTO_SECRET_SHOP)
        self.assertIsNotNone(shop)
        left, top, right, bottom = shop.button
        self.assertTrue(34 <= left < right <= 80 and 313 <= top < bottom <= 351)

    def test_secret_shop_on_alternate_lobby_background(self):
        lower = load_image(SAMPLE)
        upper = fixture_image(MANIFEST, 'artena-home')
        # Occlude the icon between two real layouts, leaving the caption visible.
        hidden = lower.copy()
        hidden[310:352, 30:83] = 0
        for lang in ('cn', 'global_cn'):
            with self.subTest(lang=lang):
                server.set_lang(lang)
                nav = Route([frame(0, lower), frame(2.1, hidden), frame(2.4, upper),
                             frame(2.6, pages=[page_secret_shop])])
                nav.run_route(page_secret_shop)
                self.assertEqual([at for at, _, _ in nav.clicks], [0, 2.4])
                for (_, _, box), y in zip(nav.clicks, (313, 235)):
                    left, top, right, bottom = box
                    self.assertTrue(34 <= left < right <= 80 and y <= top < bottom <= y + 38)
                self.assertEqual(nav.index, 3)

"""Exercise both sides of the pixel/plan boundary with synthetic template scenes."""

import io
import json
import os
import subprocess
import sys
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from fractions import Fraction
from pathlib import Path
from uuid import uuid4
from unittest.mock import MagicMock, Mock, patch

import numpy as np

from dev_tools.tactical_archive.media import decode
from dev_tools.tactical_archive.replay import draft, load_review, main, replay
from dev_tools.tactical_archive.video import FIELDS, analyze_frames
from module.config import server
from tasks.tactical_archive import vision
from tasks.tactical_archive.assets import assets_tactical_archive_vision as hud
from tasks.tactical_archive.engine import Engine
from tasks.tactical_archive.tactical_archive import TacticalArchive
from tests.support.offline import ControlledClock, record_action, record_frame
from tests.tactical_archive.test_vision import battle, focus, frame, place

EXAMPLES = Path(__file__).resolve().parents[2] / "dev_tools/tactical_archive/examples"


def claim_sandbox():
    run = os.environ.get("TACTICAL_TEST_RUN", "")
    base = EXAMPLES.parents[2] / ".cache/dev_tools/tactical_archive"
    if len(run) == 12 and all(x in "0123456789abcdef" for x in run):
        base = base / "record" / ("offline_" + run)
    return base / "test_claims"


def check_owner(token, mode="strict"):
    from dev_tools.tactical_archive import host

    def forbidden(*args):
        raise AssertionError("Reached capture for a claimed attempt")

    session = host.ReviewedBattle(
        "offline", review=example(1), attempt=token, authority=forbidden,
        foreground=forbidden, in_scope=forbidden, transport=forbidden, mode=mode)
    # Never enter capture, even if ownership protection regresses.
    with patch.object(host, "_CLAIM_ROOT", claim_sandbox(), create=True), patch.object(
            session._capture, "_run", side_effect=forbidden):
        with unittest.TestCase().assertRaisesRegex(RuntimeError, "already claimed"):
            session.run("fixture")
        assert not session.summary()["receipts"]


def example(n):
    from tasks.tactical_archive.engine import EVENT_ID

    return json.loads((EXAMPLES / EVENT_ID / f"round{n}.json").read_text(encoding="utf-8"))


def lineup():
    return frame(hud.ARCHIVE_TITLE, hud.ARCHIVE_ALLIES, hud.ARCHIVE_ENEMIES)


def control(slot=1, actor=hud.ACTOR_TAMARINNE, bar=hud.BAR_TAMARINNE, turn=hud.TURN_1):
    image = battle(actor, bar, turn)
    if slot == 3 and actor is hud.ACTOR_TAMARINNE:
        enemy_marker(image, hud.BADGE_1, (228, 358))
    else:
        place(image, hud.BADGE_3, (1065, 271))
    focus(image, slot)
    return image


def star():
    image = battle(hud.ACTOR_TAMARINNE, hud.TURN_1)
    place(image, hud.CAST_STAR, (97, 78))
    return image


def victory():
    return battle(hud.ARCHIVE_VICTORY, hud.ARCHIVE_RETURN, hud.TURN_2)


def frames(*images, times=None):
    for i, image in enumerate(images):
        record_frame(f"archive-template:{i}")
        yield {"image": image, "t_ms": times[i] if times else 100 * i}


def timed_replay(mode, samples, *, review=None, wall_ms=None):
    """Synthetic template scenes, with independent media and monotonic clocks."""
    clock = ControlledClock(start=0)

    def stream():
        previous = 0
        for t_ms, image in samples:
            now = (wall_ms or {}).get(t_ms, previous)
            clock.advance((now - previous) / 1000)
            previous = now
            record_frame(f"archive-clock:{t_ms}")
            yield {"t_ms": t_ms, "image": image}

    with patch("tasks.tactical_archive.engine.monotonic", lambda: clock.now):
        return replay(
            stream(),
            review=review or example(1),
            mode=mode,
            allow_auto=mode == "clear",
            crop=(0, 0, 1280, 720),
        )


def enemy_marker(image, asset, at, *, glyph_dy=0):
    # The detached digit templates omit the surround. Draw it independently.
    x, y = at
    yy, xx = np.ogrid[-15:16, -16:17]
    region = image[y-3:y+28, x-3:x+30]
    region[:] = 0
    region[(xx / 16)**2 + (yy / 15)**2 <= 1.14] = (205, 52, 47)
    place(image, asset, (x, y + glyph_dy))


def eda_turn(turn):
    cast = battle(hud.ACTOR_EDA, turn)
    place(cast, hud.CAST_TRY, (97, 78))
    return control(1, hud.ACTOR_EDA, hud.BAR_EDA, turn), control(3, hud.ACTOR_EDA, hud.BAR_EDA, turn), cast


def loading():
    # Only the positive detector is stubbed. Exercise the real receipt,
    # timing, observer, duplicates, confirmation and planner paths.
    return np.full((720, 1280, 3), 88, np.uint8)


def entry_samples(samples):
    base = 1_000_000_000
    items = []
    for t_ms, image in samples:
        record_frame(f"entry:{t_ms}")
        end = base + t_ms * 1_000_000
        items.append(dict(t_ms=t_ms, image=image, request_ns=end - 100, return_ns=end, sequence_digest="1" * 64))
    receipt = dict(stage=vision.DEFAULT_PROFILE["stage"], intent="entry", exit_observed=True,
                   source_ns=base, request_ns=base+1, started_ns=base+2, ended_ns=base+3,
                   response_ns=base+4, next_request_ns=items[1]["request_ns"], sequence_digest="1"*64)
    return items, receipt


def entrance(items, receipt, **options):
    # One-step timing fixture. The original job also needs a later idol
    # portrait, which the short sequences below deliberately do not contain.
    job = example(1)
    job["steps"] = job["steps"][:1]
    job["steps"][0]["require"] = []
    with patch.object(vision, "_loading_gate", side_effect=lambda im: bool(np.all(im == 88))):
        return replay(iter(items), entry=receipt, review=job, mode="both", allow_auto=True, **options)


def film_inputs(tail):
    # State-machine fixtures only. The actual RGB detector is exercised on
    # independent local recordings outside the portable regression suite.
    return entry_samples([(0, lineup()), (100, control()), (200, control(3)), (300, star()), *tail])


def film_frame(code=1):
    return np.full_like(frame(), 119 + code)


def film_replay(items, receipt):
    def marker(image):
        if not np.all(image == image[0, 0, 0]):
            return None
        key = {120: ("CAST_STAR", 1), 121: ("CAST_END", 1), 122: ("CAST_STAR", 1)}.get(int(image[0, 0, 0]))
        if key:
            return dict(caption=key[0], landmark=key[1], distance=1)

    with patch.object(vision, "_cinematic", side_effect=marker):
        return replay(iter(items), entry=receipt, review=example(1), mode="both", allow_auto=True)


def idol_ready():
    return control(actor=hud.ACTOR_TAMARINNE, bar=hud.BAR_IDOL, turn=hud.TURN_2)


def restored():
    return battle(hud.ACTOR_TAMARINNE, hud.TURN_1)


def fresh_field(image):
    # Independent of both the upper banner and the resource strip.
    scene = image.copy()
    scene[210:510, 300:900] = 192
    return scene


class ChapterOneTests(unittest.TestCase):
    def attempt(self):
        from dev_tools.tactical_archive.chapter_one import ChapterOne, rotations

        self.sent = []
        return ChapterOne(lineup(), rotations(), lambda name, point: self.sent.append((name, point)) is None)

    def test_loading_and_unclear_target_do_not_repeat_skill(self):
        game = self.attempt()
        game.feed(np.zeros_like(lineup()), 0)
        game.feed(control(), 6000)
        game.feed(control(), 6300)
        game.feed(np.zeros_like(lineup()), 6500)
        game.feed(control(3), 8300)
        game.feed(control(3), 8700)
        self.assertEqual(self.sent, [('skill', (1220, 662)), ('target', (304, 468))])
        game.feed(star(), 9000)
        self.assertEqual(game.engine.completed, 0)
        self.assertEqual(game.engine.state, 'effects')

    def test_burn_prompt_with_unreadable_meter(self):
        game = self.attempt()
        _, images = ArchiveReplayTests._chapter(1, 'direct')
        for i, image in enumerate(images[1:-4], 1):
            game.feed(image, i * 300)
        selected = images[-4]
        selected[693:695, 864:870] = 0
        obscured = selected.copy()
        x, y, u, v = vision._button(hud.BURN_PROMPT).area
        obscured[y:v, x:u] = 0
        game.feed(obscured, 10000)
        self.assertEqual(self.sent[-1], ('skill', (1121, 662)))
        self.assertNotIn('soulburn', [k for k, _ in self.sent])
        game.feed(selected, 10400)
        game.feed(selected, 10800)
        game.feed(images[-3], 11200)
        self.assertEqual(self.sent[-2:], [('soulburn', (689, 660)), ('target', (1147, 395))])

    def test_early_laia_moves_only_her_pending_step(self):
        for rotation in (1, 2):
            game = self.attempt()
            _, images = ArchiveReplayTests._chapter(rotation, 'direct')
            for i, image in enumerate(images[1:7], 1):
                game.feed(image, i * 400)
            game.feed(control(1, hud.ACTOR_LAIA, hud.BAR_LAIA, hud.TURN_3), 3250)
            if rotation == 2:
                # Laia before the first idol buff cannot reset its cooldown.
                self.assertEqual(game.outcome, 'retry')
                self.assertEqual(len(self.sent), 4)
                continue
            original = example(rotation)['steps']
            self.assertEqual(self.sent[-1], ('skill', (1121, 662)))
            self.assertEqual([s['actor'] for s in game.job['steps']],
                             [original[i]['actor'] for i in (0, 1, 4, 2, 3, 5, 6)])
            self.assertEqual(game.jobs[rotation - 1][1]['steps'][4]['actor'], 'laia')
            for i, image in enumerate(images[14:16], 1):
                place(image, hud.TURN_3)
                game.feed(image, 3250 + i * 350)
            game.feed(images[10], 4400)
            self.assertEqual(game.job['steps'][3]['actor'], 'psyche')
            self.assertEqual(self.sent[-1], ('skill', (1220, 662)))

        game = self.attempt()
        for i, image in enumerate(images[1:4], 1):
            game.feed(image, i * 400)
        game.feed(control(turn=hud.TURN_2), 2000)
        self.assertEqual([(s['actor'], s['form']) for s in game.job['steps'][1:4]],
                         [('tamarinne', 'base'), ('tamarinne', 'idol'), ('psyche', 'base')])

    def test_reviewed_and_live_winning_orders(self):
        for number, opening in [(1, (0, 1, 2, 3, 4)), (2, (0, 1, 2, 3, 4)), (1, (0, 1, 4, 3, 2))]:
            game = self.attempt()
            job, images = ArchiveReplayTests._chapter(number, 'direct')
            ordered = []
            for turn, index in enumerate(opening, 1):
                for image in images[1 + 3 * index:4 + 3 * index]:
                    place(image, getattr(hud, f'TURN_{turn}'))
                    ordered.append(image)
            for i, image in enumerate(ordered + images[16:], 1):
                game.feed(image, i * 300)
            self.assertEqual((game.outcome, game.reason, game.three_stars), ('victory', 'matched', True))
            self.assertEqual([s['actor'] for s in game.job['steps']],
                             [job['steps'][k]['actor'] for k in (*opening, 5, 6)])
            self.assertEqual(len(game.engine.confirmations), 7)
            self.assertEqual(self.sent[-2:], [('soulburn', (689, 660)), ('target', (1147, 395))])

    def test_extra_basics_only_once_with_cooldown(self):
        game = self.attempt()
        _, images = ArchiveReplayTests._chapter(2, 'direct')
        for i, image in enumerate(images[1:-5], 1):
            game.feed(image, i * 300)
        self.assertEqual(game.engine.completed, 6)
        for i, (actor, bar, x) in enumerate([(hud.ACTOR_EDA, hud.BAR_EDA, 1179),
                                             (hud.ACTOR_LAIA, hud.BAR_LAIA, 1080)]):
            image = control(1, actor, bar, (hud.TURN_8, hud.TURN_9)[i])
            place(image, hud.CHARLOTTE_DUEL)
            image[620:707, x:x + 82] = 0
            unclear = image.copy()
            unclear[620:707, 981:1063] = 0
            game.feed(unclear, 8000 + i * 1000)
            self.assertEqual(len(game.extra_actors), i)
            game.feed(image, 8200 + i * 1000)
            game.feed(image, 8400 + i * 1000)
        self.assertEqual(self.sent[-2:], [('eda_basic', (1147, 395)), ('laia_basic', (1147, 395))])
        self.assertEqual(game.engine.completed, 6)
        game.read_turn = lambda _: 10
        image[76:100, 1199:1219] = 0
        game.feed(image, 10000)
        self.assertEqual(len(self.sent), 14)

    def test_turn_limit_and_unknown_result(self):
        from dev_tools.tactical_archive import play

        for turn in (10, 11, None):
            game = self.attempt()
            _, images = ArchiveReplayTests._chapter(1, 'direct')
            for i, image in enumerate(images[1:-5], 1):
                game.feed(image, i * 300)
            game.read_turn = play.late_turn
            with patch.object(play, 'read_label', return_value=str(turn) if turn else ''):
                for i, image in enumerate(images[-5:]):
                    image[76:100, 1199:1219] = 0
                    game.feed(image, 9000 + i * 300)
            if turn == 11:
                self.assertEqual((game.outcome, game.reason, len(self.sent)), ('retry', 'turn_limit', 12))
            else:
                self.assertEqual(game.outcome, 'victory')
                self.assertIs(game.three_stars, True if turn else None)
                self.assertEqual(len(self.sent), 15 if turn else 12)

        game = self.attempt()
        game.feed(control(), 100)
        game.read_turn = lambda _: 11
        game.feed(battle(hud.ARCHIVE_VICTORY, hud.ARCHIVE_RETURN), 200)
        self.assertEqual((game.outcome, game.three_stars), ('victory', False))

    def test_retry_budget_and_uncertain_input(self):
        from datetime import datetime

        from dev_tools.tactical_archive import play

        device = Mock(family='OVERSEA')
        device.wait.return_value = lineup()
        device.tap.return_value = True
        device.screen.return_value = control(1, hud.ACTOR_EDA, hud.BAR_EDA)
        output = io.StringIO()
        with (patch.object(play, 'preview', return_value=True), patch.object(play, 'abandon') as abandon,
              patch.object(play, 'aware_time', return_value=datetime.fromisoformat('2026-12-24T12:00:00+08:00')),
              redirect_stdout(output)):
            self.assertFalse(play.play(device, 2, 'round1'))
            self.assertEqual((abandon.call_count, device.click.call_count, device.tap.call_count), (2, 1, 2))
            self.assertIn('尝试次数已耗尽', output.getvalue())
            device.reset_mock()
            device.tap.side_effect = [True, False]
            with self.assertRaisesRegex(RuntimeError, '输入结果不明'):
                play.play(device, 2)
            self.assertEqual(device.tap.call_count, 2)
            device.click.assert_not_called()
            self.assertEqual(abandon.call_count, 2)

    def test_archive_period_blocks_stale_input_not_offline_replay(self):
        from dataclasses import replace
        from datetime import timedelta

        from dev_tools.tactical_archive import play
        from module.game_info.catalog import load_info
        from tasks.tactical_archive.engine import EVENT_ID

        info = load_info()
        period = next(p for p in info.periods if p.event_id == EVENT_ID and p.server_family == 'OVERSEA')
        device = Mock()
        device.source = play.time.monotonic()
        device.family = 'OVERSEA'
        device.shell.return_value = 'sent'
        with patch.object(play, 'aware_time', return_value=period.start):
            self.assertTrue(play.Device.tap(device, 'enter', (640, 655)))
        device.reset_mock()
        with patch.object(play, 'aware_time', return_value=period.end):
            with self.assertRaises(PermissionError):
                play.Device.tap(device, 'enter', (640, 655))
            device.shell.assert_not_called()
            with self.assertRaises(PermissionError):
                play.fight(device, play.rotations())
            device.wait.assert_not_called()
            report = replay(frames(lineup(), control(), star(), victory()))
            self.assertEqual(draft(report)['stage'], example(1)['stage'])

        other = replace(period, event_id='seasonal_battle_content_next',
                        start=period.end, end=period.end + timedelta(days=1))
        with (patch.object(play, 'aware_time', return_value=other.start),
              patch.object(play, 'load_info', return_value=replace(info, periods=(other,))),
              self.assertRaisesRegex(PermissionError, other.event_id)):
            play._require_current()

        cn = next(p for p in info.periods if p.event_id == EVENT_ID and p.server_family == 'CN')
        device.family = 'CN'
        device.cn_trial = False
        device.source = play.time.monotonic()
        device.reset_mock()
        with patch.object(play, 'aware_time', return_value=cn.start):
            with self.assertRaises(PermissionError):
                play.Device.tap(device, 'enter', (640, 655))
            device.shell.assert_not_called()
            self.assertTrue(play.Device.tap(device, 'archive_card', (431, 202)))
            device.cn_trial = True
            device.source = play.time.monotonic()
            self.assertTrue(play.Device.tap(device, 'enter', (640, 655)))
        device.reset_mock()
        with patch.object(play, 'aware_time', return_value=cn.end):
            with self.assertRaises(PermissionError):
                play.Device.tap(device, 'archive_card', (431, 202))
            device.shell.assert_not_called()

    def test_archive_read_timeout_rechecks_authorization(self):
        from dev_tools.tactical_archive import play

        device = Mock(expiry=0, serial='offline')
        device.check.side_effect = [play.AdbTimeout(), PermissionError('lost focus')]
        with patch.object(play, 'raw_screenshot') as capture:
            with self.assertRaisesRegex(PermissionError, 'lost focus'):
                play.Device.screen(device)
            capture.assert_not_called()
            device.check.side_effect = [play.AdbTimeout(), None]
            capture.return_value = victory()
            self.assertIs(play.Device.screen(device), capture.return_value)
            device.check.side_effect = play.AdbTimeout()
            with self.assertRaises(play.AdbTimeout):
                play.Device.screen(device)
            capture.assert_called_once()

    def test_cn_archive_lock_stops_before_chapter(self):
        from dev_tools.tactical_archive import archive_entry, play
        from tasks.tactical_archive.assets import assets_tactical_archive_entry as entry

        def scene(*assets):
            image = frame()
            for asset in assets:
                button = asset.data_buttons['cn']
                x, y, u, v = button.area
                image[y:v, x:u] = button.image
            return image

        card = scene(entry.ARCHIVE_SEASON_TAB, entry.ARCHIVE_CARD)
        lock = scene(entry.ARCHIVE_LOCK_TITLE, entry.ARCHIVE_REQUIREMENT, entry.ARCHIVE_LOCK_CLOSE)
        self.assertFalse(archive_entry.locked(scene(entry.ARCHIVE_LOCK_TITLE, entry.ARCHIVE_LOCK_CLOSE)))
        self.assertFalse(archive_entry.season(card // 2))
        self.assertFalse(archive_entry.season(lineup()))
        device = Mock(family='CN')
        device.screen.side_effect = [card, scene(entry.ARCHIVE_LOCK_TITLE), lock, card]
        device.source = 10
        device.wait = play.Device.wait.__get__(device)
        device.tap.return_value = True
        with patch.object(play.time, 'monotonic', return_value=10):
            self.assertEqual(play.open_archive(device), 'locked')
            self.assertEqual([call.args[0] for call in device.tap.call_args_list],
                             ['archive_card', 'archive_lock_close'])
            device.tap.reset_mock()
            device.screen.side_effect = [lock, lock, card]
            self.assertEqual(play.open_archive(device), 'locked')
            self.assertEqual([call.args[0] for call in device.tap.call_args_list], ['archive_lock_close'])
            device.tap.reset_mock()
            device.tap.return_value = None
            device.screen.side_effect = [card, lock]
            with self.assertRaisesRegex(RuntimeError, '输入结果不明'):
                play.open_archive(device)
            self.assertEqual(device.tap.call_count, 1)

    def test_native_auto_one_toggle_per_battle(self):
        from dev_tools.tactical_archive import auto_battle as auto
        from dev_tools.tactical_archive.plan import plans

        def with_buttons(image, *assets):
            for asset in assets:
                button = asset.data_buttons['share']
                x, y, u, v = button.area
                image[y:v, x:u] = button.image
            return image

        job = plans(2)[0]
        manual = with_buttons(battle(hud.TURN_3), auto.EPISODE_BATTLE_CONTROLS_CHECK)
        # A taunting front-line hero can be the only target, outside the
        # tier 3 chapter 1 marker locations.
        place(manual, hud.BADGE_1, (772, 230))
        # Auto may momentarily show a stationary icon and the previous turn's badges.
        transition = with_buttons(manual.copy(), auto.AUTO_COMBAT_ENEMY_SELECT)
        enabled = with_buttons(transition.copy(), auto.AUTO_COMBAT_SKILL_OPENED)
        self.assertIs(auto.auto_state(manual), False)
        self.assertIsNone(auto.auto_state(transition))
        self.assertIs(auto.auto_state(enabled), True)
        # A dead rear hero loses its skill checkmark. A surviving member's
        # checkmark plus the auto target selector is still positive evidence.
        survivor = transition.copy()
        marker = auto.AUTO_COMBAT_SKILL_OPENED.data_buttons['share']
        x, y, u, v = marker.area
        survivor[y:v, x - 78:u - 78] = marker.image
        self.assertIs(auto.auto_state(survivor), True)
        device = Mock()
        device.tap.return_value = True
        with (patch.object(auto, '_opponent', return_value=True),
              patch.object(auto, 'label', return_value=True),
              patch.object(auto, 'read_label', return_value='16')):
            device.screen.side_effect = [manual, manual, transition, enabled, victory()]
            result = auto.run_battle(device, job)
            self.assertTrue(result.victory)
            self.assertFalse(result.three_stars)
            device.tap.assert_called_once()
            device.tap.reset_mock()
            device.screen.side_effect = [enabled, manual, victory()]
            self.assertTrue(auto.run_battle(device, job).victory)
            device.tap.assert_not_called()
            # Return can appear while the turn is still obscured. Wait for
            # settlement, never toggle on a late combat frame in between.
            device.screen.side_effect = [victory(), manual, victory()]
            with patch.object(auto, '_turn', side_effect=[None, 14]):
                self.assertTrue(auto.run_battle(device, job).three_stars)
            device.tap.assert_not_called()
            device.screen.side_effect = [manual, manual]
            device.tap.return_value = None
            with self.assertRaisesRegex(RuntimeError, '回执不明'):
                auto.run_battle(device, job)
            device.tap.assert_called_once()

    def test_archive_empty_party_cancels_without_starting(self):
        from dev_tools.tactical_archive import auto_battle, party
        from dev_tools.tactical_archive.plan import plans

        job = plans(1, tier=2)[0]
        team = frame(party.party.ARCHIVE_TEAM)
        self.assertIsNone(party.members(team))
        for index in (0, 2):
            place(team, party.party.ARCHIVE_STARS, (137 + 86 * index, 673))
        self.assertIsNone(party.members(team))
        place(team, party.party.ARCHIVE_STARS, (223, 673))
        self.assertEqual(party.members(team), 3)
        device = Mock()
        device.wait.return_value = team
        with self.assertRaisesRegex(ValueError, '缺少 1 位英雄'):
            party.prepare(device, job)
        device.click.assert_not_called()
        device.tap.assert_not_called()
        place(team, party.party.ARCHIVE_STARS, (395, 673))
        self.assertEqual(party.members(team), 4)
        self.assertFalse(party.open_slots(frame(party.party.ARCHIVE_ADD_HERO)))
        vacancies = frame(party.party.ARCHIVE_OPEN_SLOT)
        place(vacancies, party.party.ARCHIVE_OPEN_SLOT, (448, 307))
        place(vacancies, party.party.ARCHIVE_OPEN_SLOT, (346, 367))
        self.assertEqual(party.open_slots(vacancies), [(257, 347), (374, 396), (476, 336)])
        device.tap.return_value = True
        device.screen.side_effect = [team, frame()]
        with (patch.object(party, 'label', side_effect=[True, False, True, True, True, True]),
              self.assertRaisesRegex(RuntimeError, '已取消')):
            auto_battle.run_battle(device, job)
        device.tap.assert_called_once_with('archive_cancel_vacancy', (423, 531))

    def test_archive_network_overlay_precedes_result(self):
        from dev_tools.tactical_archive import auto_battle as auto
        from dev_tools.tactical_archive.plan import plans

        def overlay(asset):
            image = victory()
            button = asset.data_buttons['global_cn'][0]
            x, y, u, v = button.area
            image[y:v, x:u] = button.image
            return image

        job = plans(2)[0]
        reconnect = overlay(auto.NETWORK_ERROR_ABNORMAL)
        device = Mock()
        device.tap.return_value = True
        device.screen.side_effect = [reconnect, reconnect, reconnect, victory()]
        with (patch.object(auto, 'time') as clock,
              patch.object(auto, 'label', return_value=True),
              patch.object(auto, '_opponent', return_value=True),
              patch.object(auto, '_turn', return_value=15)):
            clock.monotonic.side_effect = iter(range(60))
            self.assertTrue(auto.run_battle(device, job).victory)
            device.tap.assert_called_once_with('archive_network_retry', (640, 450))
            device.tap.reset_mock()
            device.screen.side_effect = [overlay(auto.NETWORK_ERROR_DISCONNECT)]
            with self.assertRaises(ConnectionError):
                auto.run_battle(device, job)
            device.tap.assert_not_called()

    def test_archive_auto_stops_at_lock_and_defeat(self):
        from dev_tools.tactical_archive import auto_battle, play

        final = play.plans(3, tier='forbidden')[0]
        # The final chapter has neither a retry nor a next button.
        def read_result(image, rect, *expected):
            return expected[0] in ('返回', '该关卡无任务。', 'DEFEAT')

        with (patch.object(auto_battle, '_opponent', return_value=True),
              patch.object(auto_battle, 'label', side_effect=read_result)):
            end = battle(hud.ARCHIVE_RETURN, hud.TURN_7)
            self.assertIsNone(auto_battle.settlement(end, play.plans(3)[0]))
            self.assertFalse(auto_battle.settlement(end, final).victory)
            result = auto_battle.settlement(victory(), final)
            self.assertTrue(result.victory)
            self.assertFalse(result.next_stage)
            self.assertIsNone(result.three_stars)
        device = Mock(family='OVERSEA')
        with (patch.object(play, 'open_archive', return_value='locked') as entry,
              patch.object(play, 'prepare') as prepare,
              patch.object(play, 'run_battle') as run):
            self.assertEqual(play.play_auto(device, '3-3', '2-1'), 2)
            prepare.assert_not_called()
            run.assert_not_called()
            with self.assertRaisesRegex(ValueError, '自行编队'):
                play.play_auto(device, '1-3', 'special-1')
            with self.assertRaisesRegex(ValueError, '自行编队'):
                play.stage_jobs('forbidden-3')
            entry.assert_called_once()
            with self.assertRaises(ValueError):
                play.play_auto(device, '2-1', '3-3')
            entry.return_value = 'preview'
            run.side_effect = [auto_battle.Result(True, 21, False, True),
                               auto_battle.Result(False, 8, None, False)]
            self.assertEqual(play.play_auto(device, '3-3', '2-2'), 1)
            self.assertEqual([c.args[1].title for c in run.call_args_list],
                             ['三级档案第3章', '二级档案第1章'])
            device.click.assert_called_once()
            device.family = 'CN'
            with self.assertRaises(PermissionError):
                play.play_auto(device, '2-1')

    def test_archive_strategy_before_device(self):
        from dev_tools.tactical_archive import play
        from tasks.tactical_archive.engine import EVENT_ID

        for args in (['--cn-guide', 'special-1'], ['--cn-guide', 'forbidden-3'],
                     ['--guide', 'special-1'], ['--auto', 'forbidden-2'],
                     ['--auto', '1-3', '--through', 'special-1']):
            with (patch.object(sys, 'argv', ['play', '--serial', 'offline', '--lock-cli', 'offline', *args]),
                  patch.object(play, 'Device') as device, redirect_stderr(io.StringIO()) as message,
                  self.assertRaises(SystemExit) as error):
                play.main()
            self.assertEqual(error.exception.code, 2)
            self.assertIn('--cn-guide' if args[0] == '--cn-guide' else '自行编队', message.getvalue())
            device.assert_not_called()

        preset = play.plans(1, tier='special')[0]

        def resolve(data):
            with patch.object(Path, 'read_text', return_value=json.dumps(data)):
                return play.resolve_strategy(preset, 'user.yaml')

        step = {'actor': 'chloe', 'skill': 1, 'target': 'cecilia'}
        data = {'event_id': EVENT_ID, 'tier': 'special', 'chapter': 1, 'actions': [step]}
        job = resolve(data)
        self.assertEqual(job.steps[job.order[0]]['target'], 'cecilia')
        for invalid in ({'event_id': 'expired'}, {'chapter': 2}, {'actions': []},
                        *({'actions': [step | {k: v}]} for k, v in
                          [('skill', 4), ('actor', 'other'), ('target', 'other'), ('soulburn', 1)])):
            with self.assertRaises(ValueError):
                resolve(data | invalid)

    def test_archive_delayed_transformation_and_missing_iseria(self):
        from dev_tools.tactical_archive import rotation
        from dev_tools.tactical_archive.plan import OffAxis, plans

        job = plans(1, tier=1)[0]
        order = job.order
        with self.assertRaises(OffAxis):
            job.arrange(order, 0, 'angelica', 'base')
        for n, actor in enumerate(('politis', 'angelica', 'ludwig', 'psyche', 'politis', 'angelica', 'psyche', 'ludwig')):
            order = job.arrange(order, n, actor, 'base')
        self.assertEqual(order, ('dance', 'salvation', 'white_night', 'light', 'gesture', 'weaken',
                                 'ascend', 'moonlight', 'finish'))
        self.assertIsNone(job.basic_skill(order, 7, 'politis'))
        self.assertEqual(job.basic_skill(order, 8, 'politis'), 3)
        self.assertIsNone(job.basic_skill(order, 8, 'psyche'))
        image = frame()
        place(image, hud.BADGE_1, (934, 344))
        self.assertEqual(rotation._target(image, job, job.steps['weaken']), (947, 355))
        place(image, hud.BADGE_2, (1064, 251))
        self.assertEqual(rotation._target(image, job, job.steps['weaken']), (1077, 262))
    def test_transformed_icons_require_both_skills(self):
        from dev_tools.tactical_archive import rotation

        image = frame()
        bar = vision._button(hud.BAR_TRANSCENDENT)
        x, y, _, _ = bar.area
        for i in (0, 100):
            image[y + 12:y + 69, x + i + 12:x + i + 69] = bar.image[12:69, i + 12:i + 69]
            self.assertEqual(rotation._transcendent(image), i == 100)

    def test_disabled_burn_rejects_bright_prompt(self):
        from dev_tools.tactical_archive import rotation

        image = frame()
        button = hud.BURN_DISABLED.data_buttons['cn']
        x, y, u, v = button.area
        image[y:v, x:u] = button.image
        self.assertTrue(rotation._burn_disabled(image))
        image[y:v, x:u] = np.clip(button.image.astype(float) * 2, 0, 255)
        self.assertFalse(rotation._burn_disabled(image))

    def test_aran_burn_requires_both_indicators(self):
        from dev_tools.tactical_archive import rotation

        image = frame()
        for asset in (hud.ARAN_BURNING, hud.BURN_CANCEL):
            button = asset.data_buttons['cn']
            x, y, u, v = button.area
            image[y:v, x:u] = button.image
            self.assertEqual(rotation._burn_ready(image, 'aran', 1), asset is hud.BURN_CANCEL)
        image[:, 960:] = 0
        self.assertFalse(rotation._burn_ready(image, 'aran', 1))
    def test_trial_retry_requires_all_four_portraits_in_order(self):
        from dev_tools.tactical_archive import trial

        image = frame()
        faces = []
        for slot, name in enumerate(('迪埃妮', '修尼尔', '亚澜', '庆典艾妲')):
            place(image, trial.party.ARCHIVE_STARS, (137 + 86 * slot, 673))
            face = vision._button(trial._FACES[name]).image
            faces.append(face)
            place(image, trial._FACES[name], (142 + 86 * slot, 631))
        self.assertTrue(trial._same_team(image, faces))
        self.assertFalse(trial._same_team(image, ()))
        self.assertFalse(trial._same_team(image, faces[:2] + faces[2:][::-1]))
        image[670:692, 390:460] = 0
        self.assertFalse(trial._same_team(image, faces))

    def test_archive_trial_rotation(self):
        from dev_tools.tactical_archive import rotation, trial
        from dev_tools.tactical_archive.plan import OffAxis, plans

        job = plans(3, tier=1)[0]
        order = job.order
        for n, actor in enumerate(('diene', 'laia', 'schniel', 'psyche', 'diene', 'laia', 'psyche', 'schniel')):
            order = job.arrange(order, n, actor, 'base')
        self.assertEqual(order, ('prayer', 'sing', 'farewell', 'light', 'bless', 'sing_again',
                                 'ascend', 'farewell_again', 'finish'))
        self.assertIsNone(job.basic_skill(order, 7, 'diene'))
        self.assertEqual(job.basic_skill(order, 8, 'diene'), 2)
        rear = frame()
        place(rear, hud.BADGE_1, (66, 235))
        self.assertEqual(rotation._target(rear, job, job.steps['ascend']), (136, 370))
        shifted = frame()
        place(shifted, hud.BADGE_1, (66, 168))
        self.assertIsNone(rotation._target(shifted, job, job.steps['ascend']))
        strict = plans(2, tier=2)[0]
        with self.assertRaises(OffAxis):
            strict.arrange(strict.order, 1, 'aran', 'base')
        with self.assertRaises(OffAxis):
            strict.arrange(strict.order, 1, 'psyche', 'transcendent')
        pulled = strict.arrange(strict.order, 2, 'aran', 'base')
        pulled = strict.arrange(pulled, 3, 'psyche', 'transcendent')
        self.assertEqual(pulled, ('opening', 'ascend', 'rescue', 'finish', 'festival', 'tear'))
        deployed = frame()
        deployed[258:273, 365:388] = trial.party.TRIAL_SP.data_buttons['cn'].image
        self.assertTrue(trial._deployed(deployed, 1))
        self.assertFalse(trial._deployed(deployed, 0))
        self.assertFalse(trial._deployed(deployed, 3))
        deployed[258:273, 365:388] = 0
        deployed[241:253, 360:379] = vision._button(trial.party.TRIAL_SP).image[2:-2, 3:-3]
        self.assertTrue(trial._deployed(deployed, 1))
        image = frame(trial.party.TRIAL_EDA)
        self.assertTrue(trial._portrait(image, 3, '庆典艾妲'))
        self.assertFalse(trial._portrait(image, 0, '庆典艾妲'))
        self.assertFalse(trial._portrait(image, 3, '迪埃妮'))
        place(image, hud.BADGE_2, (772, 280))
        self.assertIsNone(rotation.target_point(image, strict, 'hwayoung'))
        self.assertEqual(rotation.target_point(image, strict, 'violet'), (785, 291))
        self.assertEqual(rotation._target(image, strict, strict.steps['finish']), (785, 291))
        order = strict.order
        for n, actor in enumerate(('psyche', 'psyche', 'cartuja', 'eda')):
            order, index = rotation._next(strict, order, n, actor, 'base')
            self.assertEqual(index, n)
        with self.assertRaises(OffAxis):
            rotation._next(strict, order, 4, 'psyche', 'base')
        order, index = rotation._next(strict, order, 4, 'psyche', 'transcendent')
        self.assertEqual(order[index], 'finish')
        remaining = frame()
        place(remaining, hud.BADGE_1, (902, 187))
        self.assertEqual(rotation._target(remaining, strict, strict.steps['finish']), (915, 198))
        self.assertIsNone(rotation._target(remaining, strict, strict.steps['tear']))

    def test_archive_period_rejects_unbound_or_other_jobs(self):
        from dev_tools.tactical_archive import plan
        from tasks.tactical_archive.engine import EVENT_ID

        job = example(1)
        for replacement in ('', 'seasonal_battle_content_other/'):
            stage = job['stage'].replace(EVENT_ID + '/', replacement)
            with self.assertRaises(ValueError):
                load_review(dict(job, stage=stage))
            with self.assertRaises(ValueError):
                draft({'stage': stage, 'steps': []})
        with (patch.object(plan.yaml, 'safe_load', return_value={'event_id': 'another', 'chapter': 2}),
              self.assertRaisesRegex(ValueError, '期次')):
            plan.plans(2)

    def test_unconfirmed_cast_does_not_restart(self):
        game = self.attempt()
        game.feed(control(), 100)
        game.feed(control(3), 200)
        game.feed(control(1, hud.ACTOR_TAMARINNE, hud.BAR_IDOL, hud.TURN_2), 300)
        self.assertEqual((game.outcome, game.reason, len(self.sent)), ('stopped', 'unconfirmed_action', 2))

    def test_buff_needs_recipient_not_another_allies_rim(self):
        _, images = ArchiveReplayTests._chapter(1, 'direct')
        image = images[5].copy()
        # Keep Eda's digit but occlude part of her red rim.
        image[266:299, 385:391] = 0
        obs = vision.observe(image, profile=vision.DEFAULT_PROFILE, t_ms=1)
        self.assertEqual(vision.live_position(image, obs, 'psyche'), (136, 370))
        image[214:268, 51:102] = 0
        obs = vision.observe(image, profile=vision.DEFAULT_PROFILE, t_ms=2)
        self.assertIsNone(vision.live_position(image, obs, 'psyche'))

    def test_wrong_opener_retries_without_a_skill(self):
        game = self.attempt()
        game.feed(control(1, hud.ACTOR_LAIA, hud.BAR_LAIA), 2300)
        self.assertEqual((game.outcome, self.sent), ('retry', []))

    def test_new_opener_selects_other_job_and_result_stops_input(self):
        game = self.attempt()
        game.feed(control(1, hud.ACTOR_EDA, hud.BAR_EDA), 5400)
        self.assertEqual(game.job['steps'][1]['actor'], 'psyche')
        game.feed(victory(), 6000)
        game.feed(control(), 6200)
        self.assertEqual((game.outcome, self.sent), ('victory', [('skill', (1220, 662))]))


class ChapterTwoTests(unittest.TestCase):
    def test_candidate_is_ordered_and_cannot_arm(self):
        from dev_tools.tactical_archive.chapter_one import rotations
        from dev_tools.tactical_archive.plan import OffAxis, plans

        plan, = plans(2)
        with self.assertRaises(OffAxis):
            plan.arrange(plan.order, 0, 'schuri', 'base')
        self.assertIn('目标待核', plan.describe('protect'))
        for actor in ('ainos', 'schuri'):
            self.assertIsNone(plan.basic_skill(plan.order, 3, actor))
            self.assertEqual(plan.basic_skill(plan.order, 4, actor), 3)
        self.assertIsNone(plan.basic_skill(plan.order, 4, 'psyche'))
        with self.assertRaises(ValueError):
            rotations(plan.name)

    def test_guide_rejects_counter_and_missing_evidence(self):
        from dev_tools.tactical_archive import guide

        plan, = guide.plans(2)
        samples = [np.zeros((676, 960, 3), np.uint8)] * 3
        labels = ['三级档案第2章', '平衡的尤贝乌斯', '1', '迪埃妮', '2']
        with redirect_stdout(io.StringIO()):
            for extra, expected in [(['莱娅', '莱娅'], '当前行动者'),
                                    (['赛姬', '赛姬', '末日之时'], 'shorter')]:
                with (patch.object(guide, 'read_label', side_effect=[*labels, *extra]),
                      self.assertRaisesRegex(ValueError, expected)):
                    guide.review(plan, samples)

    def test_tier_and_source_boundaries(self):
        from dataclasses import replace

        from dev_tools.tactical_archive import guide

        auto, = guide.plans(1, tier='special')
        self.assertIsNone(auto.turn_limit)
        self.assertEqual([row[1] for row in guide.markers(auto)], ['preview', 'result'])
        with self.assertRaises(ValueError):
            replace(auto, mode='manual')
        with self.assertRaises(ValueError):
            replace(auto, turn_limit=10)
        plan, = guide.plans(1, tier=2)
        self.assertEqual(plan.title, '二级档案第1章')
        with self.assertRaisesRegex(ValueError, '烧魂'):
            steps = {key: dict(step) for key, step in plan.steps.items()}
            del steps['finish']['burn_ms']
            replace(plan, steps=steps)
        with self.assertRaisesRegex(ValueError, '时标'):
            replace(plan, order=tuple(reversed(plan.order)))
        with (patch.object(guide, 'read_label', return_value='一级档案第1章'),
              self.assertRaisesRegex(ValueError, '章节'), redirect_stdout(io.StringIO())):
            guide.review(plan, [frame()])

        # A matching title and opponent cannot transfer an annotation to a new frame.
        with (patch.object(guide, 'read_label', side_effect=[plan.title, '支配者莉莉亚斯']),
              self.assertRaisesRegex(ValueError, '原片帧不符'), redirect_stdout(io.StringIO())):
            guide.review(plan, [frame(), frame()])


class ArchiveReplayTests(unittest.TestCase):
    def test_cinematic_cell_boundaries(self):
        for cells, difference, fresh in [(31, 16, False), (32, 15, False), (32, 16, True)]:
            change = star()
            # Each 40x40 square contracts into exactly one of 32x18 cells.
            change[320:360, :40*cells, 1] = difference
            items, receipt = film_inputs([(1200, change), (1801, film_frame()), (2000, restored()),
                                          (2100, idol_ready())])
            for run in film_replay(items, receipt)["rehearsals"].values():
                self.assertEqual(bool(run["cinematic_waits"]), fresh)
                if not fresh:
                    self.assertEqual((run["reason"], len(run["actions"])), ("control_gap", 2))

    def test_cinematic_alternating_cover(self):
        for source, start in ((star, []), (restored, [(500, film_frame()), (600, restored())])):
            first, second = source(), source()
            first[240:320, 320:960] = 112
            second[320:400, 320:960] = 112
            tail = [(800, first), (1100, second), (1700, first), (2200, second), (2601, first)]
            for run in film_replay(*film_inputs(start + tail + [(2700, idol_ready())]))["rehearsals"].values():
                self.assertEqual((run["reason"], run["history"][-1]["trigger_ms"]), ("control_gap", 2601))
                self.assertEqual([a["action"] for a in run["actions"]], ["skill", "target"])

    def test_cinematic_static_title_noise(self):
        still = star()
        still[0:20, -30:] = 255
        for stamp, accepted in ((1800, True), (1801, False)):
            items, receipt = film_inputs([(1200, still), (stamp, film_frame()), (2000, restored()),
                                          (2100, idol_ready())])
            for run in film_replay(items, receipt)["rehearsals"].values():
                self.assertEqual(bool(run["cinematic_waits"]), accepted)
                if not accepted:
                    self.assertEqual(run["reason"], "control_gap")
                    self.assertEqual(len(run["actions"]), 2)

    def test_cinematic_changing_title_scene(self):
        moving = star()
        moving[210:510, 300:900] = 128
        items, receipt = film_inputs([(1200, moving), (1801, film_frame()), (2000, fresh_field(restored())),
                                      (2100, idol_ready())])
        for run in film_replay(items, receipt)["rehearsals"].values():
            self.assertEqual([e["t_ms"] for e in run["cinematic_waits"]], [1801, 2000])

    def test_cinematic_static_transition_noise(self):
        still = restored()
        still[-10:, :10] = 255
        items, receipt = film_inputs([(500, film_frame()), (800, restored()), (1800, still), (2301, idol_ready())])
        for run in film_replay(items, receipt)["rehearsals"].values():
            self.assertEqual(run["reason"], "control_gap")
            self.assertEqual(len(run["actions"]), 2)

    def test_cinematic_duplicate_title_and_return(self):
        # An exact duplicate skipped by the observer must not restart the
        # interval between the last fresh title and the first landmark.
        for after in [
            [(1200, star()), (1801, film_frame())],
            [(500, film_frame()), (800, restored()), (1800, restored()), (2301, idol_ready())],
        ]:
            items, receipt = film_inputs(after + [(2400, idol_ready())])
            for run in film_replay(items, receipt)["rehearsals"].values():
                self.assertEqual(run["reason"], "control_gap")
                self.assertEqual([a["action"] for a in run["actions"]], ["skill", "target"])

    def test_cinematic_color_order_and_wrong_art(self):
        # Keep the gradient evidence identical to isolate the independent
        # colour-order check, including two almost equal channel means.
        image = np.random.default_rng(315).integers(30, 150, frame().shape, np.uint8)
        image[:, :, 0] += 6
        record_frame("archive-color-order")
        with patch.object(vision, "_CINEMATICS", (("CAST_STAR", 1, 0, 0, (90, 90, 96)),)), \
                patch.object(vision.np, "packbits", return_value=bytes(30)):
            self.assertIsNone(vision._cinematic(image))
            self.assertIsNotNone(vision._cinematic(image[:, :, ::-1]))

    def test_cinematic_active_wait(self):
        items, receipt = film_inputs([(1250, frame()), (1600, film_frame()), (2100, frame()),
                                      (2700, fresh_field(restored())), (3100, idol_ready())])
        result = film_replay(items, receipt)
        self.assertIn("possible_cut", [g["reason"] for g in result["gaps"]])
        for run in result["rehearsals"].values():
            self.assertEqual([a["t_ms"] for a in run["actions"]], [100, 200, 3100])
            self.assertEqual(run["completed"], 1)
            self.assertEqual([e["t_ms"] for e in run["cinematic_waits"]], [1600, 2700])
        for run in film_replay(items, None)["rehearsals"].values():
            self.assertEqual((run["reason"], run["cinematic_waits"]), ("control_gap", []))

    def test_cinematic_duplicate_and_blank(self):
        for variant in (frame(), film_frame(), film_frame(3), np.full_like(frame(), 255)):
            items, receipt = film_inputs([(700, film_frame()), (1500, variant), (2201, restored()),
                                          (2400, idol_ready()), (2600, victory())])
            for run in film_replay(items, receipt)["rehearsals"].values():
                self.assertEqual(run["reason"], "control_gap")
                self.assertEqual(run["history"][-1]["trigger_ms"], 2201)
                self.assertEqual(len(run["cinematic_waits"]), 1)
                self.assertEqual([a["action"] for a in run["actions"]], ["skill", "target"])

    def test_cinematic_restored_caption(self):
        returned = star()
        returned[210:510, 300:900] = 128
        items, receipt = film_inputs([(1500, film_frame()), (2900, returned), (3050, idol_ready())])
        for run in film_replay(items, receipt)["rehearsals"].values():
            self.assertEqual([a["t_ms"] for a in run["actions"]], [100, 200, 3050])
            self.assertEqual((run["completed"], len(run["confirmations"])), (1, 1))
            self.assertIsNone(run["confirmations"][0]["target_hit"])
            self.assertEqual(run["cinematic_waits"][-1], {"restored": "CAST_STAR", "t_ms": 2900, "turn": 1})
        # Remove the landmark, replay a stale title, add another similar
        # cutaway, resume too late, or try to return to the earlier artwork.
        for tail, reason in [
            ([(1500, frame()), (2900, returned)], "control_gap"),
            ([(1500, film_frame()), (2900, star())], "cinematic_conflict"),
            ([(1500, film_frame()), (2500, film_frame(3)), (3001, returned)], "control_gap"),
            ([(1500, film_frame()), (2900, returned), (2950, film_frame(3))], "cinematic_conflict"),
            ([(1500, film_frame()), (2900, returned), (4050, returned), (4401, idol_ready())], "control_gap"),
        ]:
            for run in film_replay(*film_inputs(tail))["rehearsals"].values():
                self.assertEqual((run["reason"], len(run["actions"]), len(run["confirmations"])), (reason, 2, 1))

    def test_cinematic_return_identity_and_request(self):
        returned = star()
        returned[210:510, 300:900] = 128
        original = TacticalArchive.rehearse
        for fault in [
            {"turn": None}, {"turn": 0}, {"turn": 2}, {"battle_id": "other"}, {"actor": "eda"},
            {"form": "idol"}, {"skill": 2}, {"caption": "CAST_END"}, {"current": "eda"},
            {"bar_absent": False}, {"leads": [0.99, 0.5]}, {"focus": 2}, {"cancel": 0.99},
            {"targets": {"eda": (12, 12)}}, {"change": {"conflict": True}}, {"missing": "confirmation"},
            {"missing": "target"},
        ]:
            def inject(plan, obs, *, entry_ack=False, image=None, fault=fault):
                if obs["t_ms"] == 800:
                    obs = deepcopy(obs)
                    if fault.get("missing") == "confirmation":
                        plan.engine.confirmations.clear()
                    elif fault.get("missing") == "target":
                        plan.engine.actions.pop()
                    else:
                        key = next(iter(fault))
                        (obs["evidence"] if key in ("caption", "current", "bar_absent", "leads", "focus", "cancel")
                         else obs).update(fault)
                return original(plan, obs, entry_ack=entry_ack, image=image)

            with self.subTest(fault=fault), patch.object(TacticalArchive, "rehearse", inject):
                seq = film_inputs([(500, film_frame()), (800, returned), (900, idol_ready())])
                for run in film_replay(*seq)["rehearsals"].values():
                    self.assertEqual(run["reason"], "cinematic_conflict")
                    self.assertLessEqual(len(run["actions"]), 2)

    def test_cinematic_wrong_clip_and_controls(self):
        for image, reason in [
            (film_frame(2), "cinematic_conflict"), (lineup(), "wrong_matchup"),
            (idol_ready(), "unverified_return"), (control(3), "cinematic_conflict"),
            (battle(hud.ACTOR_EDA, hud.TURN_1), "unverified_return"),
            (battle(hud.ACTOR_TAMARINNE, hud.TURN_2), "unverified_return"),
            (battle(hud.ACTOR_TAMARINNE, hud.TURN_3), "cinematic_conflict"),
        ]:
            items, receipt = film_inputs([(500, film_frame()), (810, image), (1300, restored()), (1450, idol_ready())])
            for run in film_replay(items, receipt)["rehearsals"].values():
                self.assertEqual(run["reason"], reason)
                self.assertEqual([a["t_ms"] for a in run["actions"]], [100, 200])
        items[5]["cut"] = True
        for run in film_replay(items, receipt)["rehearsals"].values():
            self.assertEqual((run["reason"], len(run["actions"])), ("cut", 2))

    def test_cinematic_requires_prior_cast(self):
        for count in (1, 2, 3):
            prefix = [(0, lineup()), (100, control()), (200, control(3))][:count]
            items, receipt = entry_samples(prefix + [(400, film_frame()), (500, star()), (600, idol_ready())])
            for run in film_replay(items, receipt)["rehearsals"].values():
                self.assertEqual((run["reason"], run["cinematic_waits"]), ("unconfirmed_cinematic", []))
                self.assertEqual(len(run["actions"]), count - 1)

    def test_cinematic_return_rechecks_form_and_turn(self):
        for other in [control(turn=hud.TURN_2), eda_turn(hud.TURN_2)[0], control(), film_frame()]:
            items, receipt = film_inputs([(500, film_frame()), (800, fresh_field(restored())), (1200, other), (1400, idol_ready())])
            for run in film_replay(items, receipt)["rehearsals"].values():
                self.assertIn(run["reason"], ("unverified_return", "cinematic_conflict"))
                self.assertEqual([a["t_ms"] for a in run["actions"]], [100, 200])
        items, receipt = film_inputs([(500, film_frame()), (800, fresh_field(restored())),
                                      (900, battle(hud.ACTOR_TAMARINNE, hud.TURN_2)),
                                      (1000, restored()), (1100, idol_ready())])
        for run in film_replay(items, receipt)["rehearsals"].values():
            self.assertEqual((run["reason"], len(run["actions"])), ("cinematic_conflict", 2))

    def test_cinematic_native_boundaries(self):
        for extra in (-1, 0, 1):
            items, receipt = film_inputs([(700, film_frame()), (1500, frame()), (2200, fresh_field(restored())), (2400, idol_ready())])
            items[6]["return_ns"] += extra
            if extra < 0:
                items[6]["t_ms"] -= 1
            for run in film_replay(items, receipt)["rehearsals"].values():
                self.assertEqual(run["reason"] == "control_gap", extra > 0)
                self.assertEqual(len(run["actions"]), 2 if extra > 0 else 3)
        items, receipt = film_inputs([(800, frame()), (1800, film_frame()), (2000, restored()), (2400, idol_ready())])
        items[5]["return_ns"] += 1
        for run in film_replay(items, receipt)["rehearsals"].values():
            self.assertEqual((run["reason"], run["cinematic_waits"]), ("control_gap", []))

    def test_cinematic_heightened_freshness(self):
        items, receipt = film_inputs([(700, film_frame()), (1100, restored()), (2600, idol_ready())])
        for begin in [items[-1]["return_ns"], items[-1]["return_ns"] - 1_500_000_001]:
            items[-1]["request_ns"] = begin
            with self.assertRaises(ValueError):
                film_replay(items, receipt)
        items[-1]["sequence_digest"] = "2"*64
        items[-1]["request_ns"] = items[-1]["return_ns"] - 10
        with self.assertRaisesRegex(ValueError, "sequence"):
            film_replay(items, receipt)

    def test_cinematic_no_progress_budget(self):
        clock = ControlledClock(start=0)
        items, receipt = film_inputs([(700, film_frame()), (1000, restored()), (1300, idol_ready())])

        def stream():
            yield from items[:4]
            clock.advance(60)
            yield from items[4:]

        with patch("tasks.tactical_archive.engine.monotonic", lambda: clock.now):
            for run in film_replay(stream(), receipt)["rehearsals"].values():
                self.assertEqual((run["reason"], len(run["actions"])), ("timeout", 2))
                self.assertEqual(run["history"][-1]["trigger_ms"], 700)
        tail = [(800, film_frame())]
        for i in range(60):
            image = restored()
            # Advance the actual scene, not just a pixel in a corner. The
            # static alternative is covered by test_cinematic_static_transition_noise.
            # Six moving bands give 60 distinct scenes, not a repeating A/B overlay.
            for bit in range(6):
                x = 160 + 160 * bit
                image[200:520, x:x+160] = 45 + ((i >> bit) & 1) * 80
            tail.append((1300+i*1000, image))
        for run in film_replay(*film_inputs(tail))["rehearsals"].values():
            self.assertEqual((run["reason"], len(run["actions"])), ("timeout", 2))
            self.assertEqual(run["history"][-1]["trigger_ms"], 60300)

    def test_cinematic_no_artwork_on_controls(self):
        for image in [frame(), lineup(), control(), control(3), star(), victory(), restored(), idol_ready(),
                      np.full_like(frame(), 255), np.random.default_rng(33).integers(0, 256, frame().shape, np.uint8)]:
            record_frame("archive-animation-negative")
            self.assertIsNone(vision._cinematic(image))

    def test_entry_gate_verified_wait(self):
        items, receipt = entry_samples([(0, lineup()), (600, lineup()), (1200, loading()), (2100, loading()),
                                        (3000, loading()), (3300, frame()), (3600, battle()),
                                        (3800, control()), (4000, control(3)), (4200, star()), (4400, victory())])
        result = entrance(items, receipt)
        self.assertEqual(result["frames"][4]["duplicate_of"], 2)
        self.assertTrue(result["frames"][2]["detail"]["loading_gate"])
        for run in result["rehearsals"].values():
            self.assertEqual([x["t_ms"] for x in run["actions"]], [3800, 4000])
            self.assertEqual(run["completed"], 1)
        for run in entrance(items, None)["rehearsals"].values():
            self.assertEqual((run["reason"], run["actions"]), ("control_gap", []))

    def test_entry_reject_unbound(self):
        items, receipt = entry_samples([(0, lineup()), (900, loading()), (1800, loading()), (2400, control())])
        for field, value in [("sequence_digest", "2"*64), ("intent", "target"), ("stage", "other"),
                             ("exit_observed", 1), ("source_ns", 1), ("response_ns", receipt["ended_ns"]),
                             ("next_request_ns", items[2]["request_ns"])]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                entrance(items, dict(receipt, **{field: value}))
        with self.assertRaises(ValueError):
            entrance(items, receipt, max_gap_ms=30000)
        for altered in [dict(items[0], image=frame()), dict(items[0], t_ms=1), dict(items[0], sequence_digest=None)]:
            with self.assertRaises(ValueError):
                entrance([altered] + items[1:], receipt)

    def test_entry_blank_duplicate_or_cut(self):
        for empty in (frame(), np.full_like(frame(), 255)):
            items, receipt = entry_samples([(0, lineup()), (600, loading()), (1200, empty), (1800, empty),
                                            (2200, empty), (2500, control()), (2700, victory())])
            for reason in ("control_gap", "cut"):
                items[2]["cut"] = reason == "cut"
                for run in entrance(items, receipt)["rehearsals"].values():
                    self.assertEqual((run["reason"], run["actions"]), (reason, []))

    def test_entry_wrong_matchup_missing_opening(self):
        for image, reason in [(lineup(), "wrong_matchup"), (control(turn=hud.TURN_2), "missing_opening"),
                              (battle(hud.TURN_2), "missing_opening"), (control(3), "missing_ready")]:
            items, receipt = entry_samples([(0, lineup()), (900, loading()), (1800, loading()),
                                            (2000, image), (2200, control()), (2400, victory())])
            for run in entrance(items, receipt)["rehearsals"].values():
                self.assertEqual((run["reason"], run["actions"]), (reason, []))

    def test_entry_order_and_auto(self):
        wrong = eda_turn(hud.TURN_1)[0]
        items, receipt = entry_samples([(0, lineup()), (900, loading()), (1800, loading()),
                                        (2000, wrong), (2300, wrong), (2700, control()), (3000, victory())])
        runs = entrance(items, receipt)["rehearsals"]
        self.assertEqual((runs["strict"]["reason"], runs["strict"]["actions"]), ("budget_exhausted", []))
        self.assertEqual([(a["t_ms"], a["action"]) for a in runs["clear"]["actions"]], [(2000, "auto")])

    def test_entry_hud_never_rearms(self):
        for image, actions in [(control(), ["skill"]), (battle(), [])]:
            items, receipt = entry_samples([(0, lineup()), (800, loading()), (1200, image), (1900, loading()),
                                            (2500, loading()), (2800, loading()), (3000, control(3)), (3300, star())])
            for run in entrance(items, receipt)["rehearsals"].values():
                self.assertEqual(run["reason"], "control_gap")
                self.assertEqual([a["action"] for a in run["actions"]], actions)

    def test_entry_deadlines(self):
        gate = loading()
        items, receipt = entry_samples([(0, lineup())] + [(i * 1500, gate) for i in range(1, 41)] + [(60100, control())])
        for run in entrance(items, receipt)["rehearsals"].values():
            self.assertEqual((run["reason"], run["history"][-1]["trigger_ms"], run["actions"]), ("timeout", 60000, []))
        clock = ControlledClock(start=0)

        def stream():
            yield items[0]
            clock.advance(60)
            yield from items[1:3]

        with patch("tasks.tactical_archive.engine.monotonic", lambda: clock.now):
            for run in entrance(stream(), receipt)["rehearsals"].values():
                self.assertEqual((run["reason"], run["actions"]), ("timeout", []))
            for wall in (False, True):
                run = Engine(load_review(example(1)), battle_id="single", wait_ms=601000)
                self.assertEqual(run.timeout_ms, 600000)
                run.advance_time(0)
                if wall:
                    clock.advance(600)
                run.advance_time(1 if wall else 600000)
                self.assertEqual((run.reason, run.actions), ("timeout", []))

    def test_entry_native_intervals(self):
        for gap, extra in [(1499, 0), (1500, 0), (1500, 1), (1501, 0), (1684, 619300)]:
            items, receipt = entry_samples([(0, lineup()), (500, loading()), (1000, control()),
                                            (1000 + gap, control(3)), (1200 + gap, star()), (1400 + gap, victory())])
            items[3]["return_ns"] += extra
            report = entrance(items, receipt)
            over = gap > 1500 or extra > 0
            for run in report["rehearsals"].values():
                self.assertEqual([a["action"] for a in run["actions"]], ["skill"] if over else ["skill", "target"])
                self.assertEqual(run["completed"], int(not over))
                self.assertEqual(run["reason"] == "time_gap", over)
            # A post-gap selection with its own subsequent title is a standalone
            # observation. It cannot complete the interrupted rehearsal.
            self.assertEqual(any(g["reason"] == "time_gap" for g in report["gaps"]), over)
            self.assertEqual(len(report["steps"]), 1)
            self.assertEqual(report["steps"][0]["evidence"]["manual"], 3 if over else 2)

    def test_entry_control_intervals(self):
        for gap, extra in [(1499, 0), (1500, 0), (1500, 1), (1501, 0), (1684, 619300), (2008, 0)]:
            items, receipt = entry_samples([(0, lineup()), (500, loading()), (1000, control()),
                                            (2000, battle()), (1000 + gap, control(3)),
                                            (1200 + gap, star()), (1400 + gap, victory())])
            items[4]["return_ns"] += extra
            report = entrance(items, receipt)
            over = gap > 1500 or extra > 0
            for run in report["rehearsals"].values():
                self.assertEqual([a["action"] for a in run["actions"]], ["skill"] if over else ["skill", "target"])
                self.assertEqual(run["reason"] == "control_gap", over)
            self.assertEqual(any(g["reason"] == "control_gap" for g in report["gaps"]), over)

    def test_entry_gate_negative(self):
        pattern = np.full_like(frame(), 60)
        pattern[205:510, 590:690] = 180
        pattern[200:510:2, 400:880] += 50
        for image in [frame(), np.full_like(frame(), 255), pattern, lineup(), battle(), victory()]:
            record_frame("entry-negative")
            self.assertFalse(vision._loading_gate(image))

    def test_capture_interval_first_failure(self):
        from dev_tools.tactical_archive import sequence

        # (pre-lock, queued, acquired -> request, backend, post-return lock tail, total)
        for phase, pre, wait, setup, elapsed, tail, interval in [
            (47, 857527000, 7600, 3400, 980290300, 1067700, 1837828300),
            (116, 119559000, 445532400, 2900, 948441200, 1443800, 1513535500),
            (121, 136399600, 891618600, 4100, 509131500, 1476800, 1537153800),
        ]:
            clock = ControlledClock(start=0)
            now = lambda: round(clock.now * 1e9)
            visited, trace = [], []
            gate = sequence.FrameGate(trace=trace)
            capture = sequence.capture_once
            original = gate._lock
            image = frame()

            class Delay:
                def __enter__(self):
                    if visited:
                        clock.advance(wait / 1e9)
                    original.acquire()

                def __exit__(self, *_):
                    original.release()

            def delayed(*args, **kwargs):
                if visited:
                    clock.advance(setup / 1e9)
                result = capture(*args, **kwargs)
                if visited:
                    clock.advance(tail / 1e9)
                return result

            def take():
                if visited:
                    clock.advance(elapsed / 1e9)
                return image

            def inspect(sample):
                self.assertFalse(original.locked())
                visited.append(sample)
                return "keep" if len(visited) == 1 else "result"

            def wait_for_next(seconds):
                gate._lock = Delay()
                clock.advance(pre / 1e9)

            send = Mock(return_value=True)
            with (
                self.subTest(phase=phase),
                patch.object(sequence, "capture_once", side_effect=delayed),
                patch.object(sequence, "local_path", return_value=self.output_folder()),
                patch.object(sequence.shutil, "disk_usage", return_value=Mock(free=10**11)),
                patch.object(sequence.os, "rename") as rename,
                patch.object(sequence.os, "link") as link,
                patch.object(sequence.os, "fsync"),
                self.assertRaisesRegex(TimeoutError, "Frame interval"),
            ):
                sequence.record("fixture", take, guard=lambda: True, observe=inspect,
                                seconds=5, fps=12, clock=now, sleep=wait_for_next, gate=gate)
            self.assertEqual(len(visited), 1)
            row = trace[1]
            self.assertEqual(row["waiting_ns"] - visited[0].returned_ns, pre)
            self.assertEqual(row["acquired_ns"] - row["waiting_ns"], wait)
            self.assertEqual(row["requested_ns"] - row["acquired_ns"], setup)
            self.assertEqual(row["backend_end_ns"] - row["requested_ns"], elapsed)
            self.assertEqual(row["leave_ns"] - row["acquired_ns"], setup + elapsed + tail)
            self.assertEqual(row["interval_ns"], interval)
            self.assertEqual((row["reason"], row["error"]), ("return_gap", "TimeoutError"))
            self.assertFalse(gate.dispatch(visited[0], foreground=lambda: True, send=send))
            send.assert_not_called()
            rename.assert_not_called()
            link.assert_not_called()

    def test_capture_interval_exact_and_blocked(self):
        from dev_tools.tactical_archive import sequence

        for ns in (1_499_999_999, 1_500_000_000, 1_500_000_001):
            for delayed in (False, True):
                now, trace, visits = [0], [], []
                gate = sequence.FrameGate(trace=trace)

                def take():
                    if visits and not delayed:
                        now[0] = ns
                    return frame()

                def inspect(sample):
                    visits.append(sample)
                    return "keep" if len(visits) == 1 else "result"

                def wait(seconds):
                    now[0] = ns if delayed else 100_000_000

                with (
                    self.subTest(ns=ns, delayed=delayed),
                    patch.object(sequence, "local_path", return_value=self.output_folder()),
                    patch.object(sequence.shutil, "disk_usage", return_value=Mock(free=10**11)),
                    patch.object(sequence.os, "rename") as rename,
                    patch.object(sequence.os, "link") as link,
                    patch.object(sequence.os, "fsync"),
                ):
                    options = dict(guard=lambda: True, observe=inspect, seconds=5,
                                   clock=lambda: now[0], sleep=wait, gate=gate)
                    if ns > 1_500_000_000:
                        with self.assertRaisesRegex(TimeoutError, "Frame interval"):
                            sequence.record("fixture", take, **options)
                        self.assertEqual(trace[-1]["reason"], "before_request" if delayed else "return_gap")
                        self.assertEqual((len(visits), rename.call_count + link.call_count), (1, 0))
                    else:
                        sequence.record("fixture", take, **options)
                        self.assertEqual((len(visits), rename.call_count + link.call_count), (2, 1))
                    self.assertIsNone(gate.latest)

    def test_capture_commit_rechecks(self):
        from dev_tools.tactical_archive import sequence

        for fault, expected in [
            ("ok", []), ("foreground", ["foreground"]), ("cancel", ["cancelled"]),
            ("during", ["cancelled"]), ("equal", []),
            ("aged", ["stale"]), ("late", ["deadline", "stale"]),
            ("combined", ["foreground", "cancelled", "deadline", "stale"]),
        ]:
            now, trace, approved = [0], [], [True]
            gate = sequence.FrameGate(trace=trace)
            send = Mock(return_value=True)
            seen = []

            def visible():
                self.assertTrue(gate._lock.locked())
                if fault in ("late", "combined"):
                    now[0] = 5_000_000_000
                if fault in ("aged", "equal"):
                    now[0] = seen[-1].requested_ns + 1_500_000_000 + int(fault == "aged")
                if fault == "during":
                    approved[0] = False
                return fault not in ("foreground", "combined")

            def inspect(sample):
                self.assertFalse(gate._lock.locked())
                seen.append(sample)
                return "keep" if len(seen) < 3 else "result"

            def commit(seconds):
                now[0] += round(seconds * 1e9)
                if len(seen) < 2:
                    return
                sample = gate.latest
                self.assertIs(sample, seen[-1])
                # Plan became stale while recognition was running without the lock.
                self.assertFalse(gate.dispatch(seen[0], foreground=visible, send=send))
                self.assertEqual(trace[-1]["reason"], "superseded")
                send.assert_not_called()
                approved[0] = fault not in ("cancel", "combined")
                self.assertEqual(gate.dispatch(sample, foreground=visible, send=send), not expected)
                self.assertEqual(trace[-1].get("rejected", []), expected)
                self.assertFalse(gate.dispatch(sample, foreground=visible, send=send))

            with (
                self.subTest(fault=fault),
                patch.object(sequence, "local_path", return_value=self.output_folder()),
                patch.object(sequence.shutil, "disk_usage", return_value=Mock(free=10**11)),
                patch.object(sequence.os, "rename") as rename,
                patch.object(sequence.os, "link") as link,
                patch.object(sequence.os, "fsync"),
            ):
                options = dict(guard=lambda: approved[0], observe=inspect, seconds=5,
                               clock=lambda: now[0], sleep=commit, gate=gate)
                if expected:
                    with self.assertRaises(PermissionError):
                        sequence.record("fixture", frame, **options)
                    send.assert_not_called()
                    rename.assert_not_called()
                    link.assert_not_called()
                else:
                    sequence.record("fixture", frame, **options)
                    send.assert_called_once()
                    self.assertEqual(rename.call_count + link.call_count, 1)

    def test_capture_final_check_timeout(self):
        from dev_tools.tactical_archive import capture, sequence

        for end in (1_499_999_999, 1_500_000_000, 1_500_000_001):
            now, trace, visit = [0], [], Mock(return_value="result")
            raw = bytes(1280 * 720 * 4)
            source = np.frombuffer
            # Isolate the copy boundary. The separate guard cases time the last check.
            costs = iter((100_000_000, 100_000_000, 0))

            def admit(_):
                now[0] += next(costs)
                return True

            def receive(*_):
                now[0] += 1_200_000_000
                return raw

            def copying(*args, **kwargs):
                now[0] = end
                return source(*args, **kwargs)

            def take():
                return capture.raw_screenshot("offline-device", authorized=admit, trace=trace)

            with (
                self.subTest(ns=end),
                patch.object(capture.time, "monotonic_ns", side_effect=lambda: now[0]),
                patch.object(capture, "_read_rgba", side_effect=receive),
                patch.object(capture.np, "frombuffer", side_effect=copying),
                patch.object(sequence, "local_path", return_value=self.output_folder()),
                patch.object(sequence.shutil, "disk_usage", return_value=Mock(free=10**11)),
                patch.object(sequence.os, "rename") as rename,
                patch.object(sequence.os, "link") as link,
                patch.object(sequence.os, "fsync"),
            ):
                options = dict(guard=lambda: True, observe=visit, seconds=5, clock=lambda: now[0],
                               gate=sequence.FrameGate(trace=trace))
                if end >= 1_500_000_000:
                    with self.assertRaisesRegex(TimeoutError, "Stale screenshot"):
                        sequence.record("fixture", take, **options)
                    visit.assert_not_called()
                    self.assertEqual([r["error"] for r in trace], ["TimeoutError"] * 2)
                    self.assertEqual(trace[1]["leave_ns"], end)
                    rename.assert_not_called()
                    link.assert_not_called()
                else:
                    sequence.record("fixture", take, **options)
                    self.assertEqual(rename.call_count + link.call_count, 1)
                row = trace[0]
                self.assertEqual(row["phase"], "final_check")
                self.assertEqual([row[k] for k in ("start_ns", "transfer_ns", "recheck_ns",
                                                  "copy_ns", "check_ns", "finish_ns")],
                                 [0, 100_000_000, 1_300_000_000, 1_400_000_000, end, end])
                self.assertNotIn("offline-device", repr(trace))

    def test_raw_copy_deadline_and_revocation(self):
        """One transfer per admission. Exercise both clocks with and without diagnostics."""
        from dev_tools.tactical_archive import capture, sequence

        limit = 1_500_000_000
        buf = bytearray([11, 29, 197, 83]) * (1280 * 720)
        source = np.frombuffer
        cases = [(phase, limit + delta) for phase in ("before", "after", "guard") for delta in (-1, 0, 1)]
        cases += [("first", 1_553_501_100), ("second", 1_745_373_500),
                  ("revoke", 200), ("foreground", 200), ("cancel", 200)]
        for detailed in (False, True):
            for traced in (False, True):
                for phase, stamp in cases:
                    with self.subTest(high_resolution=detailed, traced=traced, phase=phase, ns=stamp):
                        now, checks, opened = [0], [], []
                        trace = [] if traced else None
                        visit = Mock(return_value="result")
                        state = dict(bound=True, foreground=True)

                        def authorized(serial):
                            checks.append(now[0])
                            if len(checks) == 2:
                                now[0] = stamp if phase in ("before", "first") else (
                                    307_521_400 if phase == "second" else 100)
                                if phase == "revoke":
                                    state["bound"] = False
                            if len(checks) == 3 and phase == "guard":
                                now[0] = stamp
                            return serial == "offline" and all(state.values())

                        def view(data, *args):
                            if data is buf:
                                opened.append(now[0])
                                if phase in ("after", "second"):
                                    now[0] = stamp
                                if phase in ("foreground", "cancel"):
                                    state["foreground" if phase == "foreground" else "bound"] = False
                            return source(data, *args)

                        def take():
                            return capture.raw_screenshot("offline", authorized=authorized, trace=trace,
                                                          high_resolution=detailed)

                        clock = "perf_counter_ns" if detailed else "monotonic_ns"
                        blocked = phase in ("first", "revoke") or phase == "before" and stamp >= limit
                        revoked = phase in ("revoke", "foreground", "cancel")
                        expected = PermissionError if revoked else TimeoutError if stamp >= limit else None
                        with (
                            patch.object(capture.time, clock, side_effect=lambda: now[0]),
                            patch.object(capture, "_read_rgba", return_value=buf) as backend,
                            patch.object(capture.np, "frombuffer", side_effect=view),
                            patch.object(sequence, "local_path", return_value=self.output_folder()),
                            patch.object(sequence.shutil, "disk_usage", return_value=Mock(free=10**11)),
                            patch.object(sequence.os, "rename") as rename,
                            patch.object(sequence.os, "link") as link,
                            patch.object(sequence.os, "fsync"),
                        ):
                            error = None
                            try:
                                sequence.record("fixture", take, guard=lambda: True, observe=visit,
                                                seconds=5, clock=lambda: now[0])
                            except (PermissionError, TimeoutError) as exc:
                                error = type(exc)
                            published = rename.call_count + link.call_count
                            record_action((phase, stamp, detailed, traced, backend.call_count, opened,
                                           len(checks), error.__name__ if error else None, visit.call_count, published))
                            backend.assert_called_once()
                            self.assertEqual(len(opened), int(not blocked))
                            self.assertIs(error, expected)
                            self.assertEqual((visit.call_count, published), (int(not expected),) * 2)
                            if traced:
                                self.assertEqual(len(trace), 1)
                                row = trace[0]
                                self.assertEqual(row.get("error"), expected.__name__ if expected else None)
                                if blocked:
                                    self.assertNotIn("copy_ns", row)
                                if blocked and not revoked:
                                    self.assertEqual(row["before_copy_ns"], stamp)
                                if phase in ("after", "second"):
                                    self.assertEqual(row["check_ns"], stamp)
                                if phase == "guard":
                                    self.assertEqual(row["verified_ns"], stamp)
                                self.assertNotIn("offline", repr(row))

    def test_capture_recheck_after_copy_or_cancel(self):
        from dev_tools.tactical_archive import sequence

        for fault in ("cancel", "late", "backend"):
            timer, trace, calls = [0], [], []
            gate = sequence.FrameGate(trace=trace)

            def take():
                calls.append(True)
                timer[0] = 650_000_000
                if fault == "backend":
                    raise OSError("sensitive backend diagnostic")
                return frame()

            def guard():
                if calls:
                    timer[0] = 2_150_000_001
                    return fault != "cancel"
                return True

            inspect = Mock(return_value="result")
            with (
                self.subTest(fault=fault),
                patch.object(sequence, "local_path", return_value=self.output_folder()),
                patch.object(sequence.shutil, "disk_usage", return_value=Mock(free=10**11)),
                patch.object(sequence.os, "rename") as rename,
                patch.object(sequence.os, "link") as link,
                self.assertRaises({"cancel": PermissionError, "late": TimeoutError, "backend": OSError}[fault]),
            ):
                sequence.record("fixture", take, guard=guard, observe=inspect, seconds=5,
                                clock=lambda: timer[0], gate=gate)
            self.assertEqual(len(calls), 1)
            self.assertIsNone(gate.latest)
            inspect.assert_not_called()
            rename.assert_not_called()
            link.assert_not_called()
            self.assertEqual(trace[0]["backend_end_ns"], 650_000_000)
            self.assertEqual(trace[0]["leave_ns"], timer[0])
            self.assertNotIn("sensitive backend", repr(trace))

    def test_capture_battle_gap_before_scope(self):
        from dev_tools.tactical_archive import capture, sequence

        timer = [0]
        frames = iter([lineup(), control(), victory()])
        trace = []
        scope = Mock(return_value=True)

        def take():
            timer[0] += 900_000_000
            return next(frames)

        def record(*args, **kwargs):
            return sequence.record(*args, clock=lambda: timer[0], **kwargs)

        def after_lineup(image):
            timer[0] += 600_000_001
            return True

        with (
            patch.object(capture, "record", side_effect=record),
            patch.object(vision, "verify_lineup", side_effect=after_lineup),
            patch.object(vision, "observe") as recognize,
            patch.object(sequence, "local_path", return_value=self.output_folder()),
            patch.object(sequence.shutil, "disk_usage", return_value=Mock(free=10**11)),
            patch.object(sequence.os, "rename") as rename,
            patch.object(sequence.os, "link") as link,
            self.assertRaisesRegex(TimeoutError, "Frame interval"),
        ):
            capture.record_battle("fixture", take, guard=lambda: True, in_scope=scope, seconds=5, trace=trace)
        self.assertEqual(trace[-1]["interval_ns"], 1_500_000_001)
        scope.assert_called_once()
        recognize.assert_not_called()
        rename.assert_not_called()
        link.assert_not_called()

    def test_capture_real_request_after_precheck(self):
        from dev_tools.tactical_archive import sequence

        for budget in ("gap", "deadline"):
            for delta in (-1, 0, 1):
                now, seen, trace = [0], [], []
                # The preflight sees the last allowed ns. The actual request
                # takes another clock reading, including any scheduling delay.
                boundary = 1_500_000_000 if budget == "gap" else 2_000_000_000
                allow = delta <= 0 if budget == "gap" else delta < 0
                capture = sequence.capture_once
                take = Mock(side_effect=frame)

                def observe(sample):
                    seen.append(sample)
                    return "keep" if len(seen) == 1 else "result"

                def take_at_boundary(*a, **kw):
                    if seen:
                        now[0] = boundary + delta
                    elif budget == "deadline":
                        now[0] = 600_000_000
                    return capture(*a, **kw)

                def wait(_):
                    now[0] = boundary - int(budget == "deadline" or delta < 0)

                with (
                    self.subTest(budget=budget, delta=delta),
                    patch.object(sequence, "capture_once", side_effect=take_at_boundary),
                    patch.object(sequence, "local_path", return_value=self.output_folder()),
                    patch.object(sequence.shutil, "disk_usage", return_value=Mock(free=10**11)),
                    patch.object(sequence.os, "rename") as rename,
                    patch.object(sequence.os, "link") as link,
                    patch.object(sequence.os, "fsync"),
                ):
                    opts = dict(guard=lambda: True, observe=observe, seconds=2, fps=1,
                                clock=lambda: now[0], sleep=wait, gate=sequence.FrameGate(trace=trace))
                    if allow:
                        sequence.record("fixture", take, **opts)
                    else:
                        with self.assertRaises(TimeoutError):
                            sequence.record("fixture", take, **opts)
                        self.assertEqual(trace[-1]["reason"], "request_" + budget)
                        self.assertNotIn("backend_end_ns", trace[-1])
                    self.assertEqual(trace[-1]["requested_ns"], boundary + delta)
                    self.assertEqual((take.call_count, len(seen)), (1 + allow, 1 + allow))
                    self.assertEqual(rename.call_count + link.call_count, int(allow))

    def test_capture_send_result_and_cancellation(self):
        from dev_tools.tactical_archive import sequence

        for case, called, ack, reasons in [
            ("normal", True, True, []),
            ("false", True, False, ["delivery_unknown"]),
            ("error", True, False, []),
            ("foreground_cancel", False, False, ["cancelled"]),
            ("send_cancel", True, True, ["cancelled"]),
            ("late", True, True, ["deadline", "stale"]),
            ("stale", True, True, ["stale"]),
            ("combined", True, False, ["delivery_unknown", "cancelled", "deadline", "stale"]),
        ]:
            trace, visits, ok, now = [], [], [True], [0]
            gate = sequence.FrameGate(trace=trace)

            def visible():
                if case == "foreground_cancel":
                    ok[0] = False
                return True

            def deliver():
                if case == "error":
                    raise RuntimeError("payload must not be logged")
                if case in ("send_cancel", "combined"):
                    ok[0] = False
                if case in ("late", "combined"):
                    now[0] = 5_000_000_000
                if case == "stale":
                    now[0] = 1_500_000_001
                return case not in ("false", "combined")

            send = Mock(side_effect=deliver)

            def inspect(sample):
                visits.append(sample)
                return "keep" if len(visits) == 1 else "result"

            def commit(delay):
                now[0] += round(delay * 1e9)
                sample = gate.latest
                if case == "error":
                    with self.assertRaises(RuntimeError):
                        gate.dispatch(sample, foreground=visible, send=send)
                    self.assertEqual(trace[-1]["reason"], "send_exception")
                else:
                    self.assertEqual(gate.dispatch(sample, foreground=visible, send=send), case == "normal")
                event = trace[-1]
                self.assertEqual(event.get("rejected", []), reasons)
                self.assertEqual((event["called"], event["acknowledged"], event["accepted"]),
                                 (called, ack, case == "normal"))
                self.assertEqual("send_end_ns" in event, called)
                self.assertNotIn("payload", repr(trace))
                ok[0] = True  # recovery cannot reopen the failed gate
                self.assertFalse(gate.dispatch(sample, foreground=visible, send=send))

            with (
                self.subTest(case=case),
                patch.object(sequence, "local_path", return_value=self.output_folder()),
                patch.object(sequence.shutil, "disk_usage", return_value=Mock(free=10**11)),
                patch.object(sequence.os, "rename") as rename,
                patch.object(sequence.os, "link") as link,
                patch.object(sequence.os, "fsync"),
            ):
                opts = dict(guard=lambda: ok[0], observe=inspect, seconds=5,
                            clock=lambda: now[0], sleep=commit, gate=gate)
                if case == "normal":
                    sequence.record("fixture", frame, **opts)
                else:
                    with self.assertRaises(PermissionError):
                        sequence.record("fixture", frame, **opts)
                self.assertEqual(send.call_count, int(called))
                self.assertEqual(len(visits), 1 + (case == "normal"))
                self.assertEqual(rename.call_count + link.call_count, int(case == "normal"))

    def test_capture_replaced_plan_consumed(self):
        from dev_tools.tactical_archive import sequence

        now, trace = [0], []
        gate = sequence.FrameGate(trace=trace)
        gate._start(lambda: now[0], 5_000_000_000, lambda: True)
        samples = []
        for i in range(3):
            now[0] += 100_000_000
            sample = gate._capture(frame)
            gate._approve(sample, terminal=False)
            samples.append(sample)
            if i:
                for old in samples[:-1]:
                    send = Mock(return_value=True)
                    self.assertFalse(gate.dispatch(old, foreground=lambda: True, send=send))
                    self.assertFalse(trace[-1]["called"])
                    send.assert_not_called()
                self.assertIs(gate.latest, sample)
                fresh = Mock(return_value=True)
                self.assertTrue(gate.dispatch(sample, foreground=lambda: True, send=fresh))
                self.assertFalse(gate.dispatch(sample, foreground=lambda: True, send=fresh))
                fresh.assert_called_once()
        gate.close()

    def test_cinematic_long_cycle(self):
        for source, prefix in [(star, []), (restored, [(500, film_frame()), (600, restored())])]:
            views = []
            for i in range(6):
                image = source()
                image[200:440, 80+160*i:320+160*i] = 100
                views.append(image)
            cycle = [(800+i*500, views[i % 6]) for i in range(13)]
            for run in film_replay(*film_inputs(prefix + cycle))["rehearsals"].values():
                self.assertEqual(run["reason"], "control_gap")
                self.assertEqual(run["history"][-1]["trigger_ms"], 5300)
                self.assertEqual([a["action"] for a in run["actions"]], ["skill", "target"])

    def test_raw_capture_one_call_and_no_fallback(self):
        import struct
        from dev_tools.tactical_archive import capture

        pixel = bytes([7, 21, 63, 255])
        payload = b"OKAYOKAY" + struct.pack("<IIII", 1280, 720, 1, 0) + pixel * (1280 * 720)
        for variant, content in [
            ("good", payload), ("cut", payload[:-1]), ("extra", payload + b"x"),
            ("denied", b"FAIL"), ("cancel", payload), ("stale", payload),
        ]:
            adapter = MagicMock()
            transport = adapter.__enter__.return_value
            incoming = io.BytesIO(content)
            transport.recv_into.side_effect = incoming.readinto
            transport.recv.side_effect = incoming.read
            now = [1]

            def admit(serial):
                if transport.recv.called:
                    if variant == "cancel":
                        return False
                    if variant == "stale":
                        now[0] += 1_500_000_000
                return serial == "offline-device"

            with (
                self.subTest(variant=variant),
                patch.object(capture.socket, "create_connection", return_value=adapter) as connect,
                patch.object(capture.time, "monotonic_ns", side_effect=lambda: now[0]),
            ):
                if variant == "good":
                    rgb = capture.raw_screenshot("offline-device", authorized=admit)
                    self.assertEqual(rgb.shape, (720, 1280, 3))
                    self.assertEqual(rgb[0, 0].tolist(), [7, 21, 63])
                else:
                    expected = {"denied": OSError, "cancel": PermissionError, "stale": TimeoutError}
                    with self.assertRaises(expected.get(variant, ValueError)):
                        capture.raw_screenshot("offline-device", authorized=admit)
                connect.assert_called_once()
                adapter.__exit__.assert_called_once()
                calls = [x.args[0][4:] for x in transport.sendall.call_args_list]
                self.assertEqual(calls.count(b"exec:screencap"), int(variant != "denied"))
        with (
            patch.object(capture.socket, "create_connection") as connect,
            patch.object(capture.time, "monotonic_ns", side_effect=[0, 1_500_000_000]),
            self.assertRaises(TimeoutError),
        ):
            capture.raw_screenshot("offline-device", authorized=lambda _: True)
        connect.assert_not_called()

        # The transport may reuse a single RGBA buffer across calls.
        raw = bytearray(pixel * (1280 * 720))
        with patch.object(capture, "_read_rgba", return_value=raw) as read:
            first = capture.raw_screenshot("offline", authorized=lambda s: s == "offline")
            raw[:4] = bytes([33, 67, 119, 0])
            second = capture.raw_screenshot("offline", authorized=lambda s: s == "offline")
            raw[:4] = bytes(4)
            self.assertEqual(read.call_count, 2)
            for image in (first, second):
                self.assertTrue(image.flags.c_contiguous and image.flags.owndata)
                self.assertFalse(np.shares_memory(image, np.frombuffer(raw, np.uint8)))
            self.assertFalse(np.shares_memory(first, second))
            self.assertEqual(first[0, 0].tolist(), [7, 21, 63])
            self.assertEqual(second[0, 0].tolist(), [33, 67, 119])

    def test_early_result_invalid_tail_and_second_pass_mutation(self):
        import hashlib
        import lz4.block
        from dev_tools.tactical_archive import sequence

        def fixture(last, corrupt=False):
            payload = b""
            for i, image in enumerate([lineup(), victory(), last]):
                block = lz4.block.compress(image, store_size=False)
                if i == 2 and corrupt:
                    block = b"bad"
                payload += sequence._HEADER.pack(i, 100*i, 100*i + 10, len(block)) + block
            payload += sequence._HEADER.pack(3, 0, 1000, 0)
            return sequence._MAGIC + payload + hashlib.sha256(payload).digest()

        first = fixture(control())
        changed = fixture(control(3))
        bad = fixture(control(), corrupt=True)
        with patch.object(Path, "open", return_value=io.BytesIO(bad)), self.assertRaises(ValueError):
            next(sequence.read_sequence("test.e7frames"))

        class Replaced(io.BytesIO):
            def seek(self, pos, *args):
                if pos == 0:
                    super().seek(0)
                    self.write(changed)
                    self.truncate()
                return super().seek(pos, *args)

        stream = Replaced(first)
        with patch.object(Path, "open", return_value=stream):
            frames_iter = sequence.read_sequence("test.e7frames")
            next(frames_iter)
            next(frames_iter)
            with self.assertRaisesRegex(ValueError, "changed"):
                frames_iter.close()
        self.assertTrue(stream.closed)

        # A direct replay caller must also see the error on a late change.
        for mode in ("strict", "clear"):
            stream = Replaced(first)
            with (
                self.subTest(mode=mode),
                patch.object(Path, "open", return_value=stream),
                self.assertRaisesRegex(ValueError, "changed"),
            ):
                replay(sequence.read_sequence("test.e7frames"), mode=mode)
            self.assertTrue(stream.closed)

    def test_cancellation_inside_header_and_short_write(self):
        from dev_tools.tactical_archive import sequence
        for fail in ("short", "cancel"):
            folder = self.output_folder()
            stream = folder.__truediv__.return_value.open.return_value.__enter__.return_value
            cancelled = [False]

            def write(data):
                if len(data) == sequence._HEADER.size:
                    if fail == "short":
                        return len(data) - 1
                    cancelled[0] = True
                return len(data)

            stream.write.side_effect = write
            with (
                patch.object(sequence, "local_path", return_value=folder),
                patch.object(sequence.shutil, "disk_usage", return_value=Mock(free=10**11)),
                patch.object(sequence.os, "rename") as rename,
                patch.object(sequence.os, "link") as link,
                self.assertRaises(PermissionError if fail == "cancel" else OSError),
            ):
                sequence.record("fixture", lineup, guard=lambda: not cancelled[0],
                                observe=lambda sample: "result", seconds=1)
            self.assertEqual(stream.write.call_count, 2)
            rename.assert_not_called()
            link.assert_not_called()

    def test_trigger_and_last_accepted_timestamps_are_distinct(self):
        plan = example(1)
        plan["steps"] = plan["steps"][:1]
        report = replay(frames(lineup(), control(), star(), times=[190500, 190568, 203225]),
                        mode="both", review=plan, max_gap_ms=30000)
        for run in report["rehearsals"].values():
            self.assertEqual(run["reason"], "missing_selection")
            self.assertEqual(run["history"][-1]["t_ms"], 190568)
            self.assertEqual(run["history"][-1]["trigger_ms"], 203225)
            self.assertEqual([a["action"] for a in run["actions"]], ["skill"])

    @staticmethod
    def output_folder():
        folder = MagicMock()
        stream = folder.__truediv__.return_value.open.return_value.__enter__.return_value
        stream.write.side_effect = len
        return folder

    def test_sequence_once_per_frame_dual_replay_and_integrity(self):
        import io
        from dev_tools.tactical_archive import sequence

        output = io.BytesIO()
        output.fileno = Mock(return_value=17)
        path = Mock()
        path.__truediv__ = Mock(return_value=path)
        stream = MagicMock()
        path.open.return_value = stream
        stream.__enter__.return_value = output
        screens = [lineup(), control(), control(3), star(), victory()]
        before = [x.copy() for x in screens]
        take = Mock(side_effect=screens)
        visits = []

        def accept(sample):
            visits.append(sample.requested_ns)
            self.assertFalse(sample.image.flags.writeable)
            copy = sample.export_copy()
            copy[:] = 0
            self.assertFalse(np.shares_memory(copy, sample.image))
            return "result" if len(visits) == len(screens) else "keep"

        elapsed = [1_000_000_000]

        def wait(seconds):
            elapsed[0] += round(seconds * 1e9)

        with (
            patch.object(sequence, "local_path", return_value=path),
            patch.object(sequence.shutil, "disk_usage", return_value=Mock(free=10**11)),
            patch.object(sequence.os, "fsync"),
            patch.object(sequence.os, "rename") as rename,
            patch.object(sequence.os, "link") as link,
        ):
            stages, approved = [], []
            sequence.record("fixture", take, guard=lambda: True, observe=accept, seconds=5,
                            fps=10, clock=lambda: elapsed[0], sleep=wait, stages=stages,
                            on_approved=lambda sample: approved.append(sample.requested_ns))
            self.assertEqual(approved, visits)
            self.assertEqual([r["wait_ns"] for r in stages], [0] + [100_000_000] * 4)
            self.assertEqual([r["index"] for r in stages], list(range(5)))
            for row, request in zip(stages, visits):
                bounds = [row["pace_start"], row["pace_end"], row["space_start"], row["space_end"],
                          request, row["observe_start"], row["observe_end"], row["write_start"],
                          row["write_end"], row["approved_ns"], row["callback_start"], row["callback_end"]]
                self.assertEqual(bounds, sorted(bounds))
            self.assertEqual(rename.call_count + link.call_count, 1)
        self.assertEqual(take.call_count, 5)
        raw = output.getvalue()
        job = example(1)
        job["steps"] = job["steps"][:1]
        job["steps"][0]["require"] = []
        with patch.object(Path, "open", side_effect=lambda *a, **k: io.BytesIO(raw)):
            restored = list(sequence.read_sequence("fixture.e7frames"))
        self.assertEqual([x["request_ns"] for x in restored], visits)
        self.assertEqual([x["t_ms"] for x in restored], [0, 100, 200, 300, 400])
        for x, original in zip(restored, before):
            np.testing.assert_array_equal(x["image"], original)
        with patch.object(vision, "observe", wraps=vision.observe) as see:
            report = replay(iter(restored), mode="both", review=job)
            self.assertEqual(see.call_count, 5)
        self.assertEqual([x["return_ns"] for x in report["frames"]], visits)
        self.assertEqual([r["reason"] for r in report["rehearsals"].values()], ["matched", "matched"])
        for broken in (raw[:-1], raw + b"x", raw[:32] + bytes([raw[32] ^ 1]) + raw[33:]):
            with patch.object(Path, "open", return_value=io.BytesIO(broken)), self.assertRaises(ValueError):
                next(sequence.read_sequence("fixture.e7frames"))

    def test_sequence_guard_deadline_and_partial(self):
        from dev_tools.tactical_archive import sequence

        screen = lineup()
        with self.assertRaises(ValueError):
            next(sequence.read_sequence("raw.partial"))
        for fault, exception in [
            ("initial", PermissionError), ("space", OSError), ("stop", PermissionError),
            ("unknown", PermissionError), ("overrun", TimeoutError), ("sync", TimeoutError),
            ("limit", ValueError), ("shape", ValueError),
        ]:
            now = [0]
            take = Mock(return_value=screen[:10] if fault == "shape" else screen)

            def guard():
                return fault != "initial" and not (fault == "stop" and take.called)

            def inspect(sample):
                if fault == "overrun":
                    now[0] += 10**9
                return None if fault == "unknown" else "result"

            def sync(fd):
                if fault == "sync":
                    now[0] += 10**9

            with (
                self.subTest(fault=fault),
                patch.object(sequence, "local_path", return_value=self.output_folder()),
                patch.object(sequence.shutil, "disk_usage",
                             return_value=Mock(free=1 if fault == "space" else 10**11)),
                patch.object(sequence.os, "fsync", side_effect=sync),
                patch.object(sequence.os, "rename") as rename,
                patch.object(sequence.os, "link") as link,
            ):
                with self.assertRaises(exception):
                    sequence.record("fixture", take, guard=guard, observe=inspect,
                                    seconds=601 if fault == "limit" else 1, clock=lambda: now[0])
                self.assertEqual(take.call_count, int(fault not in ("limit", "initial", "space")))
                rename.assert_not_called()
                link.assert_not_called()

        # The session wrapper must see this lineup, the first control and a
        # verified result. Neither reaching EOF nor consent alone suffices.
        from dev_tools.tactical_archive.capture import record_battle

        for images, allowed in [
            ([lineup(), control(), victory()], True),
            ([control(), victory()], False),
            ([lineup(), victory()], False),
            ([lineup(), control(), lineup(), victory()], False),
            ([lineup(), control(turn=hud.TURN_2), victory()], False),
        ]:
            take = Mock(side_effect=images)
            with (
                patch.object(sequence, "local_path", return_value=self.output_folder()),
                patch.object(sequence.shutil, "disk_usage", return_value=Mock(free=10**11)),
                patch.object(sequence.os, "fsync"),
                patch.object(sequence.os, "rename") as rename,
                patch.object(sequence.os, "link") as link,
            ):
                options = dict(guard=lambda: True, in_scope=lambda sample: True)
                if allowed:
                    record_battle("fixture", take, **options)
                    self.assertEqual(take.call_count, len(images))
                else:
                    with self.assertRaises(PermissionError):
                        record_battle("fixture", take, **options)
                self.assertEqual(rename.call_count + link.call_count, int(allowed))

    def _bound_recording(self, case):
        from dev_tools.tactical_archive import capture, sequence

        now = [0]
        trace, checks, calls, accepted = [], [], [], []
        screens = [lineup(), control(), control(3), victory()]
        source = iter(screens)
        session = None

        def transfer(serial, deadline):
            self.assertEqual(serial, "offline")
            image = next(source)
            now[0] += 100_000_000
            if case == "late" and transfer_mock.call_count == 3:
                now[0] += 1_500_000_000
            if case == "combined" and transfer_mock.call_count == 3:
                now[0] += 1_000_000_001
            if case == "cancel_capture" and transfer_mock.call_count == 2:
                session.cancel()
            rgba = np.zeros((720, 1280, 4), np.uint8)
            rgba[:, :, :3] = image
            return rgba.tobytes()

        def visible(serial):
            self.assertEqual(serial, "offline")
            if checks and case == "cancel_check":
                session.cancel()
            return case != "hidden" or not checks

        def validate(sample):
            checks.append(sample)
            self.assertFalse(sample.image.flags.writeable)
            if case == "stale":
                now[0] = sample.requested_ns + 1_500_000_001
            return case != "invalid"

        def send(sample):
            self.assertIs(sample, checks[-1])
            calls.append(sample.returned_ns)
            if case == "cancel_send":
                session.cancel()
            return True

        def attempt():
            return session.dispatch(validate=validate, send=send)

        def sleep(delay):
            now[0] += round(delay * 1e9)
            if case == "observe" or (case in ("late", "combined") and transfer_mock.call_count == 2):
                return
            if case == "cancel_idle":
                session.cancel()
            accepted.append(attempt())
            if accepted[-1]:
                self.assertFalse(attempt())

        def record(*args, **kwargs):
            return sequence.record(*args, clock=lambda: now[0], sleep=sleep, **kwargs)

        session = capture.BoundBattleCapture("offline", authorized=visible, guard=lambda: True,
                                            in_scope=lambda s: True, trace=trace)
        with (
            patch.object(capture, "_read_rgba", side_effect=transfer) as transfer_mock,
            patch.object(capture, "record", side_effect=record),
            patch.object(capture.time, "monotonic_ns", side_effect=lambda: now[0]),
            patch.object(sequence, "local_path", return_value=self.output_folder()),
            patch.object(sequence.shutil, "disk_usage", return_value=Mock(free=10**11)),
            patch.object(sequence.os, "fsync"),
            patch.object(sequence.os, "rename") as rename,
            patch.object(sequence.os, "link") as link,
        ):
            if case == "ok":
                session.run("fixture", seconds=8, fps=2)
                self.assertEqual(accepted, [False, True, True])
                self.assertEqual(transfer_mock.call_count, 4)
            elif case == "observe":
                session.run("fixture", seconds=8, fps=2)
                self.assertEqual(transfer_mock.call_count, 4)
                self.assertFalse(checks)
            else:
                if case == "cancel_before":
                    session.cancel()
                with self.assertRaises(TimeoutError if case in ("late", "combined") else PermissionError):
                    session.run("fixture", seconds=8, fps=2)
                self.assertFalse(any(accepted))
                if case == "cancel_before":
                    transfer_mock.assert_not_called()
            self.assertEqual(rename.call_count + link.call_count, int(case in ("ok", "observe")))
            self.assertFalse(attempt())
            with self.assertRaisesRegex(RuntimeError, "already used"):
                session.run("fixture")
        self.assertEqual(len(calls), {"ok": 2, "cancel_send": 1}.get(case, 0))
        self.assertEqual(len([r for r in trace if r["phase"] == "capture"]), transfer_mock.call_count)
        return trace

    def test_bound_session_manual_and_selected_only(self):
        rows = self._bound_recording("ok")
        self.assertEqual(sum(r.get("accepted", False) for r in rows), 2)

    def test_bound_session_capture_stop_without_input(self):
        for case in ("late", "combined", "cancel_before", "cancel_idle", "cancel_capture", "observe"):
            with self.subTest(case=case):
                rows = self._bound_recording(case)
                self.assertFalse(any(r.get("called") for r in rows))
                if case == "late":
                    self.assertTrue(any(r.get("error") == "TimeoutError" for r in rows))
                if case == "combined":
                    self.assertEqual(rows[-1]["reason"], "return_gap")
                    self.assertEqual(rows[-1]["interval_ns"], 1_500_000_001)

    def test_bound_session_invalid_or_expired_plan(self):
        for case in ("stale", "invalid", "hidden", "cancel_check"):
            with self.subTest(case=case):
                rows = self._bound_recording(case)
                self.assertFalse(any(r.get("called") for r in rows))
                if case == "stale":
                    self.assertTrue(any("stale" in r.get("rejected", []) for r in rows))

    def test_bound_session_cancel_after_dispatch(self):
        rows = self._bound_recording("cancel_send")
        sent, = [r for r in rows if r.get("called")]
        self.assertTrue(sent["acknowledged"])
        self.assertEqual(sent["rejected"], ["cancelled"])
        self.assertFalse(sent["accepted"])

    def test_bound_scope_withdrawal_during_validation(self):
        from dev_tools.tactical_archive import capture, sequence

        permitted = threading.Event()
        permitted.set()
        calls, now = [], [0]
        images = iter([lineup(), control(), victory()])

        def transfer(serial, deadline):
            self.assertEqual(serial, "offline")
            now[0] += 100_000_000
            return np.pad(next(images), ((0, 0), (0, 0), (0, 1))).tobytes()

        def wait(delay):
            now[0] += round(delay * 1e9)

            def validate(sample):
                permitted.clear()
                return sample.returned_ns == 600_000_000

            session.dispatch(validate=validate, send=lambda sample: calls.append(sample.returned_ns))

        def record(*a, **kw):
            return sequence.record(*a, clock=lambda: now[0], sleep=wait, **kw)

        session = capture.BoundBattleCapture(
            "offline", authorized=lambda s: s == "offline", guard=lambda: now[0] < 5_000_000_000,
            in_scope=lambda sample: permitted.is_set() and sample.returned_ns <= now[0])
        with (
            patch.object(capture, "_read_rgba", side_effect=transfer),
            patch.object(capture, "record", side_effect=record),
            patch.object(capture.time, "monotonic_ns", side_effect=lambda: now[0]),
            patch.object(sequence, "local_path", return_value=self.output_folder()),
            patch.object(sequence.shutil, "disk_usage", return_value=Mock(free=10**11)),
            patch.object(sequence.os, "rename") as rename,
            patch.object(sequence.os, "link") as link,
            self.assertRaises(PermissionError),
        ):
            session.run("fixture", seconds=5, fps=2)
        self.assertFalse(permitted.is_set())
        self.assertEqual(calls, [])
        self.assertEqual(rename.call_count + link.call_count, 0)

    def _race(self, race):
        """The producer pauses only at explicit rendezvous, never inside the sampling lock."""
        from dev_tools.tactical_archive import capture, sequence

        ready, proceed, done, release = (threading.Event() for _ in range(4))
        now, trace, approved, validated, calls, errors = [0], [], [], [], [], []
        images = iter([lineup(), control(), control(3), victory()])
        owner = threading.get_ident()
        scope = {"attempt": 1, "private": True}

        def meet(stage):
            if race == stage:
                proceed.set()
                self.assertTrue(done.wait(5), stage)

        def visible(serial):
            if threading.get_ident() == owner:
                for stage in ("foreground", "ownership", "privacy"):
                    meet(stage)
            return serial == "offline"

        def transfer(serial, deadline):
            self.assertLess(now[0], deadline)
            now[0] += 200_000_000
            return np.pad(next(images), ((0, 0), (0, 0), (0, 1))).tobytes()

        def validate(sample):
            validated.append(sample)
            meet("replace")
            meet("validate")
            obs = vision.observe(sample.image, profile=vision.DEFAULT_PROFILE, t_ms=200)
            return (obs["turn"] == 1 and obs["actor"] == "tamarinne"
                    and obs["event"] == ("ready" if len(validated) == 1 else "selected"))

        def send(sample):
            self.assertIs(sample, validated[-1])
            calls.append(sample.returned_ns)
            meet("send")
            return sample is approved[-1]

        session = capture.BoundBattleCapture(
            "offline", guard=lambda: scope["attempt"] == 1 and scope["private"] is True,
            authorized=visible, in_scope=lambda s: s.returned_ns <= now[0] and scope["private"], trace=trace)

        def rendezvous(sample):
            approved.append(sample)
            if len(approved) == 1:
                ready.set()
                self.assertTrue(proceed.wait(5))
                if race != "replace":
                    if race == "ownership":
                        scope["attempt"] = 2
                    elif race == "privacy":
                        scope["private"] = False
                    else:
                        session.cancel()
                    done.set()
                    self.assertTrue(release.wait(5))
            elif len(approved) == 2:
                done.set()
                self.assertTrue(release.wait(5))

        def run():
            try:
                session.run("fixture", seconds=5, on_manual=rendezvous)
            except BaseException as exc:
                errors.append(exc)

        def record(*args, **kwargs):
            return sequence.record(*args, clock=lambda: now[0], sleep=self.fail, **kwargs)

        def attempt():
            return session.dispatch(validate=validate, send=send)

        with (
            patch.object(capture, "_read_rgba", side_effect=transfer) as backend,
            patch.object(capture, "record", side_effect=record),
            patch.object(capture.time, "monotonic_ns", side_effect=lambda: now[0]),
            patch.object(sequence, "local_path", return_value=self.output_folder()),
            patch.object(sequence.shutil, "disk_usage", return_value=Mock(free=10**11)),
            patch.object(sequence.os, "fsync") as sync,
            patch.object(sequence.os, "rename") as rename,
            patch.object(sequence.os, "link") as link,
        ):
            producer = threading.Thread(target=run)
            producer.start()
            try:
                self.assertTrue(ready.wait(5))
                self.assertFalse(attempt())
                self.assertTrue(done.is_set())
                self.assertEqual(attempt(), race == "replace")
                self.assertFalse(attempt())
            finally:
                proceed.set()
                release.set()
                producer.join(5)
            self.assertFalse(producer.is_alive())
            self.assertFalse(attempt())
            success = race == "replace"
            self.assertEqual(backend.call_count, 4 if success else 2)
            self.assertEqual([type(e) for e in errors], [] if success else [PermissionError], errors)
            self.assertEqual(sync.call_count, int(success))
            self.assertEqual(rename.call_count + link.call_count, int(success))
        self.assertEqual([s.returned_ns for s in validated], [400_000_000, 600_000_000] if success else [400_000_000])
        self.assertEqual(calls, {"replace": [600_000_000], "send": [400_000_000]}.get(race, []))
        records = [r for r in trace if r["phase"] == "dispatch"]
        if success:
            self.assertEqual(records[0]["reason"], "superseded")
            self.assertTrue(records[1]["accepted"])
        else:
            self.assertFalse(any(r["accepted"] for r in records))
            if race in ("foreground", "ownership", "privacy"):
                self.assertIn("cancelled", records[0]["rejected"])
                self.assertFalse(records[0]["called"])
            if race == "send":
                self.assertEqual(records[0]["rejected"], ["cancelled"])
                self.assertTrue(records[0]["acknowledged"])
        record_action((race, calls, len(validated), success))

    def test_bound_replace_during_validation(self):
        self._race("replace")

    def test_bound_cancel_during_validation(self):
        self._race("validate")

    def test_bound_cancel_during_foreground(self):
        for race in ("foreground", "ownership", "privacy"):
            with self.subTest(race=race):
                self._race(race)

    def test_bound_cancel_during_send(self):
        self._race("send")

    def _continuous(self, change=None, *, poll=False):
        """No time between approvals and the next request. Never depend on a sleep."""
        from dev_tools.tactical_archive import capture, sequence

        burned = battle(hud.ACTOR_PSYCHE, hud.TURN_9, hud.BAR_BURNING, hud.BURN_CANCEL)
        place(burned, hud.BADGE_1, (1065, 271))
        for asset in (hud.CHARLOTTE_DUEL, hud.VACANT_FRONT, hud.VACANT_UPPER, hud.VACANT_MIDDLE):
            place(burned, asset)
        images = [lineup(), control(), burned, battle(hud.ARCHIVE_VICTORY, hud.ARCHIVE_RETURN, hud.TURN_9)]
        now, trace, read, plans, sent, receipts = [0], [], [], [], [], []
        state = dict(attempt="original", private=True)
        output = io.BytesIO()
        output.fileno = Mock(return_value=17)
        folder = self.output_folder()
        folder.__truediv__.return_value.open.return_value.__enter__.return_value = output

        def transfer(serial, deadline):
            self.assertEqual(serial, "offline")
            now[0] += 400_000_000
            self.assertLess(now[0], deadline)
            return np.pad(images[len(read)], ((0, 0), (0, 0), (0, 1))).tobytes()

        def scope(sample):
            if sample.returned_ns not in read:
                read.append(sample.returned_ns)
                if poll:
                    attempt(sample)
            return state == {"attempt": "original", "private": True}

        def mutate(fields, name):
            if change is None or change[0] != name:
                return
            fault = change[1]
            key = {"bar": "available", "point": "targets"}.get(name, name)
            if fault == "error":
                raise ValueError(name)
            if fault == "missing":
                del fields[key]
            else:
                fields[key] = {"attempt": "next", "private": False, "actor": "eda", "turn": 8,
                               "form": "base", "bar": {1: True, 2: True}, "skill": 1,
                               "soulburn": False, "target": "ras", "point": {"charlotte": [304, 468]}}[name]

        def current(sample):
            self.assertEqual(sample.returned_ns, plans[-1])
            fields = state.copy()
            for key in ("attempt", "private"):
                mutate(fields, key)
            return fields

        check_target = capture.target_check(review=example(2), step_index=6, turn=9,
                                            attempt="original", scope=current)
        observe = vision.observe

        def read_control(*args, **kwargs):
            obs = observe(*args, **kwargs)
            self.assertEqual((obs["actor"], obs["turn"], obs["skill"]), ("psyche", 9, 2))
            for key in ("actor", "turn", "form", "bar", "skill", "soulburn", "target", "point"):
                mutate(obs, key)
            return obs

        def validate(sample):
            plans.append(sample.returned_ns)
            with patch.object(vision, "observe", side_effect=read_control):
                return check_target(sample)

        def send(sample):
            sent.append(sample.returned_ns)
            now[0] += 25_000_000
            return sample.returned_ns == plans[-1] and state["private"] is True

        def attempt(sample):
            if sample.returned_ns == 1_200_000_000:
                receipts.append(session.dispatch(validate=validate, send=send))

        def record(*a, **kw):
            return sequence.record(*a, clock=lambda: now[0], sleep=self.fail, **kw)

        session = capture.BoundBattleCapture(
            "offline", authorized=lambda s: s == "offline" and state["private"] is True,
            guard=lambda: state["attempt"] == "original" and now[0] < 5_000_000_000,
            in_scope=scope, trace=trace)
        options = {} if poll else {"on_manual": attempt}
        with (
            patch.object(capture, "_read_rgba", side_effect=transfer) as backend,
            patch.object(capture, "record", side_effect=record),
            patch.object(capture.time, "monotonic_ns", side_effect=lambda: now[0]),
            patch.object(sequence, "local_path", return_value=folder),
            patch.object(sequence.shutil, "disk_usage", return_value=Mock(free=10**11)),
            patch.object(sequence.os, "fsync") as sync,
            patch.object(sequence.os, "rename") as rename,
            patch.object(sequence.os, "link") as link,
        ):
            if change:
                if change[1] == "error":
                    with self.assertRaisesRegex(ValueError, "^" + change[0] + "$"):
                        session.run("fixture", seconds=5, **options)
                else:
                    with self.assertRaises(PermissionError):
                        session.run("fixture", seconds=5, **options)
            else:
                session.run("fixture", seconds=5, **options)
            self.assertFalse(session.dispatch(validate=validate, send=send))
            self.assertEqual(sync.call_count, int(not change))
            self.assertEqual(rename.call_count + link.call_count, int(not change))
            self.assertEqual(backend.call_count, 3 if change else 4)
        self.assertEqual(plans, [] if poll else [1_200_000_000])
        self.assertEqual(sent, [] if change or poll else [1_200_000_000])
        self.assertEqual(receipts, [] if change and change[1] == "error" else [not change and not poll])
        self.assertEqual(len(read), backend.call_count)
        if not change:
            with patch.object(sequence, "local_path", return_value=Path("battle.e7frames")), patch.object(
                    Path, "open", return_value=io.BytesIO(output.getvalue())):
                result = list(sequence.read_sequence("fixture"))
            self.assertEqual([f["return_ns"] for f in result], read)
            self.assertEqual(read[-1], 1_600_000_000 if poll else 1_625_000_000)
            for row, original in zip(result, images):
                self.assertTrue(np.array_equal(row["image"], original))
        if sent:
            receipt, = [r for r in trace if r.get("accepted")]
            self.assertEqual(receipt["send_end_ns"] - receipt["send_ns"], 25_000_000)
        record_action((change, read, plans, sent, receipts, sync.call_count))

    def test_bound_continuous_poll_misses_approval(self):
        self._continuous(poll=True)

    def test_bound_continuous_approved_handoff(self):
        self._continuous()

    def test_bound_continuous_evidence_faults(self):
        for field in ("attempt", "private", "actor", "turn", "form", "bar", "skill", "soulburn", "target", "point"):
            for fault in ("missing", "changed", "error"):
                with self.subTest(field=field, fault=fault):
                    self._continuous((field, fault))

    @staticmethod
    def host_input(turn=hud.TURN_2):
        # Two reviewed operations from the examples in a synthetic two-turn
        # matchup. This is not a new signoff on a real battle.
        job = example(2)
        job["steps"] = [job["steps"][1], job["steps"][-1]]
        ready = battle(hud.ACTOR_PSYCHE, hud.TURN_1, hud.BAR_PSYCHE, hud.FULL_MAGIC)
        ready[695:700, 408:468] = [41, 104, 185]
        selected = ready.copy()
        place(ready, hud.BADGE_1, (1065, 271))
        focus(ready, 1)
        enemy_marker(selected, hud.BADGE_2, (66, 234))
        focus(selected, 3)
        cast = battle(hud.ACTOR_PSYCHE, hud.TURN_1, hud.EMPTY_MAGIC)
        place(cast, hud.CAST_END, (97, 78))
        cast[695:700, 408:468] = 30
        second = battle(hud.ACTOR_PSYCHE, turn, hud.BAR_TRANSCENDENT)
        place(second, hud.BADGE_1, (1065, 271))
        choose = second.copy()
        focus(second, 1)
        focus(choose, 2)
        place(choose, hud.BURN_PROMPT)
        burning = battle(hud.ACTOR_PSYCHE, turn, hud.BAR_BURNING, hud.BURN_CANCEL)
        place(burning, hud.BADGE_1, (1065, 271))
        for image in (choose, burning):
            for asset in (hud.CHARLOTTE_DUEL, hud.VACANT_FRONT, hud.VACANT_UPPER, hud.VACANT_MIDDLE):
                place(image, asset)
        end = battle(hud.ACTOR_PSYCHE, turn)
        place(end, hud.CAST_TORRENT, (97, 78))
        for index, image in enumerate((second, choose, burning, end)):
            image[693:695, 864:870] = 39
            image[701:704, 864:870] = 95
            for x in (517, 549):
                image[652:659, x:x + 20] = 90
            if index != 3:
                image[636:680, 517:537] = [10, 170, 240]
            for i in range(10):
                x = 521 + round(36.35 * i)
                image[696:700, x:x + 16] = [40, 110, 210] if i < 3 else 40
        return job, [lineup(), ready, selected, cast, second, choose, burning, end, victory()]

    @classmethod
    def _chapter(cls, number, fault):
        # Turn order from Dec 14. Templates and sampling cadence are artificial.
        job = example(number)
        turns = (1, 2, 3, 4, 5, 8, 9) if number == 1 else (1, 2, 3, 4, 5, 7, 8)
        images = [lineup()]
        if not fault.startswith("direct"):
            door = frame() if fault == "blank" else loading()
            images += [door, door, door, door]
            if fault == "cut":
                images[1:5] = [frame(), np.full_like(frame(), 255)] * 2
            if fault in ("timed", "timed_missing"):
                # Dec 16 documented anchors. Intermediate samples are synthetic.
                images = [lineup()] * 8 + [door] * 3 + [frame(), battle(), battle(),
                                                       battle(hud.TURN_1)]
        for step, turn in enumerate(turns):
            digit = getattr(hud, f"TURN_{turn}")
            if step == 5:
                for i in range(6, turn):
                    if fault == "skip_enemy" and i == 6:
                        continue
                    other = getattr(hud, f"TURN_{i}")
                    enemy = battle(other, hud.ACTOR_DORIS if i == 6 else hud.ACTOR_RAS, hud.CAST_LIGHT)
                    if fault == "ally" and i == 6:
                        enemy = control(turn=other)
                    if fault == "bar_enemy":
                        place(enemy, hud.BAR_IDOL)
                    images.append(enemy)
                    if fault == "hidden_enemy":
                        images.append(frame())
                    if fault == "frozen_enemy":
                        images.extend([enemy] * 4)
            # Fixed scene scripts, independent of review fields.
            name = (("star", "idol", "eda", "magic", "laia", "idol", "burn") if number == 1 else
                    ("eda", "magic", "star", "idol", "laia", "idol", "burn"))[step]
            if name in ("magic", "burn"):
                parts = cls.host_input(digit)[1]
                if name == "burn":
                    if number == 2 and fault.startswith("trio"):
                        for image in parts[5:7]:
                            image[180:550, 736:1230] = 0
                            for asset in (hud.TRIO_CHARLOTTE, hud.TRIO_RAS, hud.TRIO_DORIS, hud.VACANT_UPPER):
                                place(image, asset)
                            for badge, pos in zip((hud.BADGE_3, hud.BADGE_2, hud.BADGE_1),
                                                  ((773, 285), (1065, 271), (935, 350))):
                                enemy_marker(image, badge, pos)
                                x, y = pos
                                image[y:y + 10, x + 34:x + 45] = 230
                        if fault == "trio_changed":
                            place(parts[6], hud.LEAD_PSYCHE, (1121, 320))
                        if fault == "trio_four":
                            place(parts[6], hud.BADGE_4, (903, 208))
                    elif number == 2:
                        # The second sequence still had several possible targets.
                        for image in parts[5:7]:
                            image[302:397, 1080:1205] = 0
                            for badge, pos in zip((hud.BADGE_1, hud.BADGE_3, hud.BADGE_2, hud.BADGE_4),
                                                  ((773, 285), (903, 208), (1065, 271), (935, 350))):
                                enemy_marker(image, badge, pos)
                            place(image, hud.CHARLOTTE_FACE, (1122, 322))
                    if fault == "burn_shift":
                        parts[6][300:400, 1080:1205] = 0
                        place(parts[6], hud.CHARLOTTE_FACE, (1081, 317))
                    if fault == "burn_loss":
                        parts[6][186:400, 742:1110] = 0
                        place(parts[6], hud.BADGE_1, (1065, 271))
                    images.extend(parts[4:8])
                else:
                    for item in parts[1:4]:
                        place(item, digit)
                        images.append(item)
                continue
            actor, bar, slot, title = {
                "star": (hud.ACTOR_TAMARINNE, hud.BAR_TAMARINNE, 3, hud.CAST_STAR),
                "idol": (hud.ACTOR_TAMARINNE, hud.BAR_IDOL, 2, hud.CAST_CLIMAX),
                "eda": (hud.ACTOR_EDA, hud.BAR_EDA, 3, hud.CAST_TRY),
                "laia": (hud.ACTOR_LAIA, hud.BAR_LAIA, 2, hud.CAST_SUPPORT),
            }[name]
            ready = control(1, actor, bar, digit)
            selected = battle(actor, bar, digit)
            focus(selected, slot)
            if name == "star":
                enemy_marker(selected, hud.BADGE_1, (228, 358))
            elif name == "eda":
                for badge, pos in zip((hud.BADGE_1, hud.BADGE_2, hud.BADGE_3, hud.BADGE_4),
                                      ((773, 285), (903, 208), (1065, 271), (935, 350))):
                    enemy_marker(selected, badge, pos)
                place(selected, hud.CHARLOTTE_FACE, (1121, 320))
            else:
                enemy_marker(selected, hud.BADGE_1, (358, 271))
                enemy_marker(selected, hud.BADGE_2, (196, 183 if name == "laia" else 179))
                enemy_marker(selected, hud.BADGE_3, (66, 167 if name == "laia" or step == 5 else 231))
                enemy_marker(selected, hud.BADGE_4, (228, 355))
            if step == (1 if number == 1 else 0):
                if fault == "missing":
                    selected[220:264, 50:105] = 0
                if fault == "missing_other":
                    selected[262:300, 345:398] = 0
                if fault == "overlap":
                    place(selected, hud.BADGE_1, (66, 167))
                if fault == "shift":
                    selected[220:264, 50:105] = 0
                    place(selected, hud.BADGE_3, (72, 232))
                if fault == "duplicate_badge":
                    place(selected, hud.BADGE_1, (66, 232))
                if fault == "wrong_face":
                    selected[300:400, 1080:1205] = 0
                    place(selected, hud.CHARLOTTE_FACE, (1081, 317))
            cast = battle(actor, digit)
            place(cast, title, (97, 78))
            images.extend([ready, selected, cast])
            if fault == "missing_fifth" and step == 4:
                images.pop(-2)
        images.append(battle(hud.ARCHIVE_VICTORY, hud.ARCHIVE_RETURN, digit))
        return job, images

    def test_trio_only_with_reviewed_last_step(self):
        from dev_tools.tactical_archive.replay import load_review

        review, images = self._chapter(2, "trio")
        job = load_review(review)
        for burning, image in enumerate(images[-4:-2]):
            obs = vision.observe(image, profile=vision.DEFAULT_PROFILE, t_ms=0)
            self.assertIs(obs["soulburn"], bool(burning))
            self.assertIsNone(obs["target"])
            self.assertEqual(set(obs["targets"]), {"charlotte", "ras", "doris"})
            self.assertIsNone(vision.approved_position(image, obs, "charlotte"))
            for candidate, index in ((job, 5), (dict(job, reviewed=False), 6), (load_review(example(1)), 6)):
                self.assertIsNone(vision.approved_position(image, obs, "charlotte", job=candidate, step_index=index))
            self.assertEqual(vision.approved_position(image, obs, "charlotte", job=job, step_index=6),
                             (1147, 395))
            for fault in ("repeat", "other", "shift", "hidden", "four", "missing", "wrong", "bar", "turn"):
                with self.subTest(burning=burning, fault=fault):
                    altered = image.copy()
                    if fault == "repeat":
                        place(altered, hud.TRIO_CHARLOTTE_ALT, (880, 385))
                    elif fault == "other":
                        place(altered, hud.LEAD_PSYCHE, (1121, 320))
                    elif fault == "shift":
                        place(altered, hud.TRIO_CHARLOTTE, (1116, 320))
                    elif fault == "hidden":
                        altered[390:438, 823:874] = 0
                    elif fault == "four":
                        # Even without a fourth marker, this slot is occupied.
                        altered[205:236, 936:973] = 210
                    elif fault == "missing":
                        altered[338:383, 923:968] = 0
                    elif fault == "wrong":
                        enemy_marker(altered, hud.BADGE_3, (935, 350))
                    elif fault == "bar":
                        altered[622:710, 1082:1166] = 0
                    elif fault == "turn":
                        place(altered, hud.TURN_9)
                    fresh = vision.observe(altered, profile=vision.DEFAULT_PROFILE, t_ms=0)
                    for sample in (obs, fresh):
                        self.assertIsNone(vision.approved_position(
                            altered, sample, "charlotte", job=job, step_index=6))
        for fault in ("trio", "trio_changed", "trio_four"):
            result, sent = self._host(fault, "strict", 2)
            self.assertEqual(len(sent), 15 if fault == "trio" else 14)
            self.assertEqual(sent[13].action, "soulburn")
            if fault == "trio":
                self.assertEqual((sent[14].target, sent[14].point), ("charlotte", (1147, 395)))
                self.assertEqual(result["reason"], "matched")
            else:
                self.assertNotEqual(result["reason"], "matched")

    @staticmethod
    def _costume_phase(image):
        # Alternating luminance isolates sensitivity to half-pixel sampling.
        x, y, r, b = vision._button(hud.TRIO_DORIS).area
        garment = image[y + 53:b, x:r]
        light = (np.indices(garment.shape[:2]).sum(0) % 2 * 2 - 1)[:, :, None]
        garment[:] = np.clip(garment.astype(np.int32) + 41 * light, 0, 255)

    def test_trio_post_burn_alignment(self):
        job, images = self._chapter(2, "trio")
        for burning, image in enumerate(images[-4:-2]):
            self._costume_phase(image)
            obs = vision.observe(image, profile=vision.DEFAULT_PROFILE, t_ms=0)
            point = vision.approved_position(image, obs, "charlotte", job=load_review(job), step_index=6)
            report = obs["evidence"]["trio_check"]
            pose = report["poses"]["doris"][0]
            self.assertLess(pose["lower"], 0.8)
            if not burning:
                self.assertIsNone(point)
                self.assertEqual(report["gate"], "doris")
                self.assertNotIn("aligned", pose)
                continue
            self.assertEqual(point, (1147, 395))
            self.assertEqual(report["gate"], "verified")
            calibrated = pose["aligned"]
            self.assertGreaterEqual(min(calibrated["upper"], calibrated["lower"], calibrated["whole"],
                                        *calibrated["halves"]), 0.8)
            self.assertIsNone(obs["target"])

    def test_trio_alignment_requires_fresh_identity(self):
        job, images = self._chapter(2, "trio")
        image = images[-3]
        self._costume_phase(image)
        obs = vision.observe(image, profile=vision.DEFAULT_PROFILE, t_ms=0)
        for fault in ("person", "position", "marker", "duplicate", "missing", "bar", "burn", "turn", "occupied"):
            with self.subTest(fault=fault):
                bad = image.copy()
                if fault == "person":
                    place(bad, hud.TRIO_RAS, (823, 329))
                elif fault == "position":
                    bad[320:449, 814:883] = 0
                    place(bad, hud.TRIO_DORIS, (826, 329))
                elif fault == "marker":
                    bad[338:383, 923:968] = 0
                elif fault == "duplicate":
                    place(bad, hud.TRIO_CHARLOTTE_ALT, (880, 385))
                elif fault == "missing":
                    bad[382:439, 823:849] = 0
                elif fault == "bar":
                    bad[622:710, 982:1064] = 0
                elif fault == "burn":
                    bad = images[-4].copy()
                    self._costume_phase(bad)
                elif fault == "turn":
                    place(bad, hud.TURN_9)
                else:
                    bad[205:236, 936:973] = 210
                for sample in (obs, vision.observe(bad, profile=vision.DEFAULT_PROFILE, t_ms=0)):
                    sample["evidence"]["trio_check"] = {"gate": "verified"}
                    self.assertIsNone(vision.approved_position(
                        bad, sample, "charlotte", job=load_review(job), step_index=6))
                    self.assertNotEqual(sample["evidence"].get("trio_check", {}).get("gate"), "verified")
                    self.assertNotEqual(sample["evidence"]["position_check"], "verified")

        # Identity may pass before the independent marker rim check fails.
        with patch.object(vision, "_enemy_outlines", return_value={}):
            self.assertIsNone(vision.approved_position(
                image, obs, "charlotte", job=load_review(job), step_index=6))
        self.assertEqual(obs["evidence"]["trio_check"]["gate"], "verified")
        self.assertEqual(obs["evidence"]["position_check"], "badge_outline")

    def test_trio_alignment_bound_routes(self):
        for number in (1, 2):
            job, images = self._chapter(number, "trio" if number == 2 else "")
            if number == 2:
                self._costume_phase(images[-3])
            items, entry = entry_samples([(i * 100, im) for i, im in enumerate(images)])
            runs = replay(iter(items), entry=entry, review=job, mode="both", allow_auto=True)["rehearsals"]
            for mode in ("strict", "clear"):
                single = replay(iter(items), entry=entry, review=job, mode=mode, allow_auto=mode == "clear")
                self.assertEqual(single["rehearsal"], runs[mode])
                with patch.object(self, "_chapter", return_value=(job, images)):
                    result, sent = self._host("chapter", mode, number)
                for run in (result, runs[mode]):
                    self.assertEqual((run["reason"], run["completed"], len(run["confirmations"])),
                                     ("matched", 7, 7))
                    self.assertEqual([a["action"] for a in run["actions"]], [a.action for a in sent])
                if number == 2:
                    self.assertEqual(len(sent), 15)
                    self.assertEqual([r.action for r in sent[-2:]], ["soulburn", "target"])
                    self.assertEqual(single["frames"][-3]["detail"]["trio_check"]["gate"], "verified")
                    self.assertEqual(single["frames"][-3]["detail"]["position_check"], "verified")

    def test_trio_alignment_not_a_time_extension(self):
        job, images = self._chapter(2, "trio")
        self._costume_phase(images[-3])
        shots = images[:-2]
        times = [i * 100 for i in range(len(shots))]
        times[-1] = times[-2] + 1500
        for extra in (0, 1):
            for run in self._bound_plans(job, shots, times, extra).values():
                self.assertEqual(len(run["actions"]), 14 if extra else 15)
                self.assertEqual(run["actions"][-1]["action"], "soulburn" if extra else "target")
                self.assertEqual(len(run["confirmations"]), 6)

    def test_bound_original_chapters(self):
        for n in (1, 2):
            for mode in ("strict", "clear"):
                with self.subTest(n=n, mode=mode):
                    result, sent = self._host("chapter", mode, n)
                    self.assertEqual(result["reason"], "matched")
                    self.assertEqual((len(sent), result["completed"]), (15, 7))
                    self.assertEqual(result["entry_frame"], 1)
                    self.assertEqual([e["turn"] for e in result["enemy_waits"]], [6, 7] if n == 1 else [6])
                    self.assertEqual([r.point for r in sent if r.action == "target"],
                                     [(304, 468), (136, 370), (1147, 395), (136, 370),
                                      (136, 370), (136, 370), (1147, 395)] if n == 1 else
                                     [(1147, 395), (136, 370), (304, 468), (136, 370),
                                      (136, 370), (136, 370), (1147, 395)])
                    self.assertEqual([r.turn for r in sent if r.action == "target"],
                                     [1, 2, 3, 4, 5, 8, 9] if n == 1 else [1, 2, 3, 4, 5, 7, 8])
                    self.assertEqual([r.target for r in sent if r.action == "target"],
                                     [s["target"] for s in example(n)["steps"]])
                    self.assertEqual([r.action for r in sent], ["skill", "target"] * 6 +
                                     ["skill", "soulburn", "target"])
                    self.assertEqual(result["confirmations"][-1]["change"]["net"], -10)
                    self.assertTrue(all(c["target_hit"] is c["gross_soul_cost"] is None
                                        for c in result["confirmations"]))

    def _host(self, fault="", mode="strict", number=None, *, token=None, on_claim=None,
              on_send=None, victory_reason="matched"):
        from dev_tools.tactical_archive import capture, host, sequence
        from tasks.tactical_archive import engine

        if number:
            job, images = self._chapter(number, fault)
        else:
            job, images = self.host_input(hud.TURN_9 if fault == "jump" else hud.TURN_2)
        if fault.startswith("single_"):
            current = images[5 if fault == "single_before" else 6]
            current[302:397, 1080:1205] = 0
            if fault == "single_shift":
                place(current, hud.CHARLOTTE_FACE, (1081, 317))
            if fault == "single_label":
                place(current, hud.ACTOR_RAS, (1121, 320))
            if fault == "single_wrong":
                place(current, hud.LEAD_PSYCHE, (1121, 320))
            if fault == "single_double":
                place(current, hud.CHARLOTTE_FACE, (1121, 320))
                place(current, hud.CHARLOTTE_FACE, (1064, 320))
        if fault.startswith("direct_movie"):
            marker = np.full_like(frame(), (100, 90, 80))
            restore = restored() if fault.endswith("unchanged") else fresh_field(restored())
            extra = [frame(), marker, frame(), restore]
            if fault.endswith("stale"):
                extra[2:3] = [marker] * 3
            if fault.endswith("absent"):
                extra[1] = frame()
            if fault.endswith("pending"):
                del images[3]
            if fault.endswith("manual"):
                extra.pop()
            start = 3 if fault.endswith("pending") else 4
            images[start:start] = extra
        if fault == "unpatched_gate":
            self.assertFalse(vision._loading_gate(images[1]))
        if fault == "duplicate":
            images = [images[0]] + [i for item in images[1:-1] for i in (item, item.copy())] + images[-1:]
        elif fault == "skip":
            images.pop(2)
        elif fault == "wrong":
            images[1] = control()
        elif fault == "no_cast":
            images.pop(3)
        now, pulled, seen, sent, trace = [0], [], [], [], []
        checks = []
        token = token or uuid4().hex
        state = dict(attempt=token, private=True, authorized=True)
        output = io.BytesIO()
        output.fileno = Mock(return_value=17)
        folder = self.output_folder()
        folder.__truediv__.return_value.open.return_value.__enter__.return_value = output

        def clock():
            if not (fault == "in_flight" and len(sent) == 2 and len(pulled) == 3):
                now[0] += 1
            return now[0]

        def transfer(serial, deadline):
            self.assertEqual(serial, "offline")
            if number and fault == "contender" and not pulled:
                refuse_contender()
            anchors = (0, 700, 1400, 2100, 2800, 3500, 4200, 4898, 5500, 6133, 6784,
                       7300, 7950, 8500, 9100, 9751)
            if fault in ("timed", "timed_missing") and 0 < len(pulled) < len(anchors):
                now[0] = pulled[0] + anchors[len(pulled)] * 1_000_000
            else:
                now[0] += 600_000_000 if number else 200_000_000
            self.assertLess(now[0], deadline)
            pulled.append(now[0])
            return np.pad(images[len(pulled)-1], ((0, 0), (0, 0), (0, 1))).tobytes()

        def scope(sample):
            if seen and seen[-1] == sample.returned_ns and len(sent) == 1:
                if fault == "withdraw":
                    state["authorized"] = False
                if fault == "reenter_scope":
                    with self.assertRaisesRegex(RuntimeError, "callback reentry"):
                        session._capture.dispatch(validate=self.fail, send=self.fail)
                if fault == "late":
                    now[0] += 1_500_000_000
            seen.append(sample.returned_ns)
            return sample.returned_ns >= pulled[-1]

        def foreground(serial):
            if len(pulled) == 3 and len(sent) == 1:
                if fault == "copy_cancel":
                    session.cancel()
                if fault == "copy_withdraw":
                    state["authorized"] = False
                if fault == "copy_focus":
                    return False
            if (len(pulled) == 3 and len(sent) == 1
                    and seen[-2:] == [seen[-1]] * 2 and seen[-1] >= pulled[-1]):
                checks.append("foreground")
                if fault == "private":
                    state["private"] = False
                if fault == "owner":
                    state["attempt"] = "another"
                if fault == "cancel":
                    session.cancel()
                if fault == "reenter_foreground":
                    with self.assertRaisesRegex(RuntimeError, "callback reentry"):
                        session._capture.dispatch(validate=self.fail, send=self.fail)
            return serial == "offline"

        def current():
            if checks and len(sent) == 1:
                checks.append("authorization")
                # After foreground: visibility check, gate guard, then
                # the final check inside the transport wrapper.
                if len(checks) == 4:
                    if fault == "last":
                        session.cancel()
                    elif fault == "last_error":
                        raise OSError("fixture")
                    elif fault == "last_slow":
                        now[0] += 1_500_000_000
                    elif fault == "last_total":
                        # Capture starts on the first tick. The transport's
                        # exact call timestamp would equal start + one second.
                        now[0] = 1_000_000_000
                    elif fault == "last_private":
                        state["private"] = False
                    elif fault == "last_reenter":
                        with self.assertRaisesRegex(RuntimeError, "callback reentry"):
                            session._capture.dispatch(validate=self.fail, send=self.fail)
            return state.copy()

        def transport(request):
            sent.append(request)
            if on_send:
                on_send(session, request)
            now[0] += 10_000_000
            if len(sent) == 2:
                if fault == "unknown":
                    return None
                if fault == "during":
                    session.cancel()
                if fault == "replace":
                    request = request._replace(point=(304, 468))
                if fault == "overrun":
                    now[0] += 1_500_000_000
                if fault == "error":
                    raise OSError("fixture")
            return host.Receipt(request, True)

        def record(*a, **kw):
            if on_claim:
                on_claim()
            return sequence.record(*a, clock=clock, sleep=self.fail, **kw)

        original = TacticalArchive._send

        def substitute(owner, action):
            if action["action"] == "target" and fault == "swap":
                action["point"] = (action["point"][0]+1, action["point"][1])
            if action["action"] == "target" and action["step"] == 2 and fault == "swap_burn":
                action["point"] = (1146, 395)
            return original(owner, action)

        def wall():
            return now[0] / 1e9

        reported = []

        def entry_request():
            if (fault == "missing_request" or fault == "postdated" and not reported
                    or fault == "timed" and len(pulled) != 7):
                return None
            source = seen[5] if fault == "timed" else seen[0]
            return host.EntryRequest(token, job["stage"], "entry", source,
                                     source + (2 if fault == "other_request" else 1))

        def entry(sample):
            if fault == "timed_missing" or fault == "timed" and len(pulled) != 7:
                return None
            if fault == "late_ack" and len(pulled) == 2:
                return None
            if len(pulled) < 2 or fault == "no_entry":
                return None
            if len(pulled) > 2 and fault not in ("twice", "late_ack", "timed"):
                return None
            reported.append(sample.requested_ns)
            source = seen[5] if fault == "timed" else seen[0]
            ack = host.EntryReceipt(token, job["stage"], "entry", source, source + 1, source + 2,
                                    source + 3, source + 4, sample.requested_ns, True)
            if fault == "another":
                return ack._replace(attempt="wrong")
            if fault == "negative":
                return ack._replace(delivered=False)
            if fault == "stale":
                return ack._replace(source_ns=source-1)
            if fault == "same":
                return ack._replace(response_ns=sample.requested_ns)
            if fault == "wrong_stage":
                return ack._replace(stage="other")
            if fault == "not_entry":
                return ack._replace(intent="other")
            return ack

        def refuse_contender():
            other = host.ReviewedBattle(
                "offline", review=job, attempt=token, authority=self.fail, entry=entry,
                foreground=self.fail, in_scope=self.fail, transport=self.fail, mode=mode)
            with self.assertRaisesRegex(RuntimeError, "already claimed"):
                other.run("fixture")
            self.assertEqual(other.summary()["receipts"], [])

        detector = vision._loading_gate
        with (
            patch.object(host, "_CLAIM_ROOT", claim_sandbox(), create=True),
            patch.object(vision, "_loading_gate", detector if fault == "unpatched_gate" else
                         lambda im: (number and np.all(im == 88)) or detector(im)),
            patch.object(vision, "_CINEMATICS", ((
                "CAST_END" if fault.endswith("wrong_clip") else "CAST_STAR",
                1, 0, 0, (100, 90, 80)),) if fault.startswith("direct_movie") else vision._CINEMATICS),
            patch.object(capture, "_read_rgba", side_effect=transfer),
            patch.object(capture, "record", side_effect=record),
            patch.object(capture.time, "monotonic_ns", side_effect=clock),
            patch.object(host, "monotonic_ns", clock),
            patch.object(host, "monotonic", wall),
            patch.object(engine, "monotonic", wall),
            patch.object(TacticalArchive, "_send", substitute),
            patch.object(sequence, "local_path", return_value=folder),
            patch.object(sequence.shutil, "disk_usage", return_value=Mock(free=10**11)),
            patch.object(sequence.os, "fsync"),
            patch.object(sequence.os, "rename") as rename,
            patch.object(sequence.os, "link") as link,
        ):
            session = host.ReviewedBattle(
                "offline", review=job, attempt=token, authority=current, entry=entry, entry_request=entry_request,
                foreground=foreground, in_scope=scope, transport=transport, mode=mode, trace=trace)
            try:
                session.run("fixture", seconds=1 if fault == "last_total" else 600)
            except (TimeoutError, PermissionError):
                pass
            summary = session.summary()
            if number:
                if fault in ("contender", "unknown"):
                    refuse_contender()
                with self.assertRaises(RuntimeError):
                    session.run("fixture")
                record_action((number, mode, fault, summary["reason"], len(pulled) - 1,
                               (seen[-1] - seen[0]) // 1_000_000, summary["receipts"],
                               [(c["step"], c["turn"], c["t_ms"]) for c in summary["confirmations"]],
                               summary["enemy_waits"], [(r.step, r.action, r.point) for r in sent], seen[0]))
                self.assertEqual(len(sent), sum(x["called"] for x in summary["receipts"]))
                self.assertEqual(len(sent), len({(r.step, r.action) for r in sent}))
                won = summary["reason"] == victory_reason
                self.assertEqual(summary["outcome"], "victory" if won else "stopped")
                self.assertTrue(all(row["accepted"] for row in summary["receipts"][:-1]))
                last = len(sent)
                self.assertFalse(session._capture.dispatch(validate=self.fail, send=self.fail))
                self.assertEqual(len(sent), last)
                if fault == "timed":
                    self.assertEqual((sent[0].returned_ns - seen[0]) // 1_000_000, 9751)
                if fault == "timed_missing":
                    self.assertEqual((seen[-1] - seen[0]) // 1_000_000, 6784)
                self.assertTrue(all(r.returned_ns < seen[-1] for r in sent)
                                or summary["reason"] == "dispatch_failed")
                self.assertEqual(rename.call_count + link.call_count, int(won))
                return summary, sent
            if fault.startswith("last"):
                self.assertGreaterEqual(len(checks), 4)
                self.assertTrue(any(t.get("called") and not t.get("accepted") for t in trace))
                if fault == "last_total":
                    self.assertEqual(summary["receipts"][-1]["checked_ns"], 1_000_000_001)
            self.assertEqual(rename.call_count + link.call_count, int(summary["reason"] == "matched"))
            with self.assertRaises(RuntimeError):
                session.run("fixture")
        if not fault or fault == "duplicate":
            with patch.object(sequence, "local_path", return_value=Path("battle.e7frames")), patch.object(
                    Path, "open", return_value=io.BytesIO(output.getvalue())):
                data = list(sequence.read_sequence("fixture"))
            self.assertEqual(len(data), len(images))
            self.assertTrue(all(np.array_equal(row["image"], im) for row, im in zip(data, images)))
            for row in summary["receipts"]:
                source = data[row["frame"]]
                self.assertEqual((source["request_ns"], source["return_ns"]), (row["sample_ns"], row["source_ns"]))
        record_action((mode, fault, summary["reason"], len(sent), summary["receipts"]))
        return summary, sent

    def test_bound_host_good(self):
        for mode in ("strict", "clear"):
            for case in ("", "duplicate"):
                result, sent = self._host(case, mode)
                self.assertEqual(result["completed"], 2)
                self.assertEqual(len(result["confirmations"]), 2)
                self.assertEqual([c["change"]["net"] for c in result["confirmations"]], [-60, -10])
                for c in result["confirmations"]:
                    self.assertIsNone(c["target_hit"])
                    self.assertIsNone(c["gross_soul_cost"])
                self.assertEqual(len(result["receipts"]), 5)
                self.assertEqual([(r.step, r.action, r.point) for r in sent], [
                    (1, "skill", (1220, 662)), (1, "target", (136, 370)),
                    (2, "skill", (1121, 662)), (2, "soulburn", (689, 660)),
                    (2, "target", (1147, 395))])
                for i, row in enumerate(result["receipts"]):
                    self.assertTrue(row["accepted"] and row["acknowledged"])
                    self.assertEqual(row["source_ns"], sent[i].returned_ns)
                    if i:
                        self.assertGreater(sent[i].requested_ns, result["receipts"][i-1]["end_ns"])

    def test_bound_host_order(self):
        for fault, reason, count, steps in (
                ("jump", "guard_denied", 2, 1), ("skip", "missing_selection", 1, 0),
                ("wrong", "budget_exhausted", 0, 0), ("no_cast", "unconfirmed_action", 2, 0),
                ("swap", "dispatch_failed", 1, 0), ("swap_burn", "dispatch_failed", 4, 1),
                ("in_flight", "in_flight_frame", 2, 0)):
            with self.subTest(fault=fault):
                result, sent = self._host(fault)
                self.assertEqual((result["reason"], len(sent), result["completed"]), (reason, count, steps))
        clear, sent = self._host("wrong", "clear")
        self.assertEqual((clear["reason"], sent), ("auto_not_authorized", []))

    def test_bound_host_revocation(self):
        for fault in ("withdraw", "private", "owner", "cancel", "late", "last", "last_error",
                      "last_slow", "last_private", "last_total"):
            with self.subTest(fault=fault):
                result, sent = self._host(fault)
                self.assertEqual((result["reason"], len(sent)), ("dispatch_failed", 1))
                self.assertFalse(result["receipts"][1]["called"])

    def test_bound_host_delivery(self):
        for fault in ("unknown", "replace", "error", "during", "overrun"):
            with self.subTest(fault=fault):
                result, sent = self._host(fault)
                self.assertEqual((result["reason"], len(sent)), ("dispatch_failed", 2))
                row = result["receipts"][-1]
                self.assertTrue(row["called"])
                self.assertFalse(row["accepted"])
                self.assertEqual(row["acknowledged"], fault in ("during", "overrun"))
                self.assertEqual(result["confirmations"], [])

    def test_bound_original_entry(self):
        for mode in ("strict", "clear"):
            result, sent = self._host("timed", mode, 2)
            self.assertEqual((result["reason"], len(sent), result["entry_frame"]), ("matched", 15, 6))
            result, sent = self._host("timed_missing", mode, 2)
            self.assertEqual((result["reason"], sent), ("control_gap", []))
            for fault in ("no_entry", "blank", "cut", "another", "negative", "stale", "same",
                          "wrong_stage", "not_entry", "twice", "late_ack", "missing_request", "other_request"):
                with self.subTest(mode=mode, fault=fault):
                    result, sent = self._host(fault, mode, 2)
                    reason = "control_gap" if fault in ("no_entry", "blank", "cut") else "invalid_entry"
                    if fault in ("missing_request", "other_request"):
                        reason = "unpaired_entry"
                    self.assertEqual((result["reason"], sent), (reason, []))

    def test_psyche_active_badge(self):
        _, frames = self.host_input()
        for dx, dy, glyph, expected in ((0, 0, 0, True), (0, 1, 0, True), (1, 0, -2, True),
                                        (0, -2, 0, False), (0, 2, -2, False), (2, 0, 0, False)):
            with self.subTest(dx=dx, dy=dy, glyph=glyph):
                image = frames[2].copy()
                image[218:270, 51:107] = 0
                enemy_marker(image, hud.BADGE_3, (66 + dx, 234 + dy), glyph_dy=glyph)
                obs = vision.observe(image, profile=vision.DEFAULT_PROFILE, t_ms=200)
                self.assertEqual(obs["event"], "selected")
                self.assertEqual(vision.approved_position(image, obs, "psyche"),
                                 (136, 370) if expected else None)
        image = frames[2].copy()
        image[218:270, 51:107] = 0
        place(image, hud.BADGE_2, (66, 232))
        obs = vision.observe(image, profile=vision.DEFAULT_PROFILE, t_ms=200)
        self.assertIsNone(vision.approved_position(image, obs, "psyche"))

    def test_bound_original_positions(self):
        # A shifted glyph does not move the surround. Moving the entire
        # surround outside the original tolerance must still block a tap.
        _, chapter = self._chapter(2, "chapter")
        original = chapter[6]
        shifted = original.copy()
        for asset, (x, y), (dx, dy) in zip(
                (hud.BADGE_1, hud.BADGE_2, hud.BADGE_3, hud.BADGE_4),
                ((773, 285), (903, 208), (1065, 271), (935, 350)),
                ((-1, 0), (0, 2), (0, 1), (-1, 1))):
            enemy_marker(shifted, asset, (x + dx, y), glyph_dy=dy)

        for fault in ("valid", "isolated", "spacing", "missing", "duplicate", "score",
                      "location", "multiple", "selection", "bar", "body", "target_shift",
                      "swapped_numbers", "wrong_enemy", "glyph_only", "no_outline"):
            with self.subTest(layout=fault):
                image = shifted.copy()
                if fault == "isolated":
                    image = original.copy()
                    image[205:238, 899:934] = 0
                    enemy_marker(image, hud.BADGE_2, (903, 210))
                if fault == "swapped_numbers":
                    enemy_marker(image, hud.BADGE_3, (903, 208))
                    enemy_marker(image, hud.BADGE_2, (1065, 271))
                if fault == "glyph_only":
                    enemy_marker(image, hud.BADGE_3, (1065, 271), glyph_dy=3)
                if fault == "no_outline":
                    image[267:300, 1060:1097] = 0
                    place(image, hud.BADGE_3, (1065, 271))
                if fault in ("spacing", "missing", "duplicate"):
                    image[342:380, 930:965] = 0
                    if fault == "spacing":
                        enemy_marker(image, hud.BADGE_4, (934, 348))
                    elif fault == "duplicate":
                        enemy_marker(image, hud.BADGE_2, (934, 351))
                if fault in ("score", "location"):
                    image[302:397, 1060:1230] = 0
                    if fault == "location":
                        place(image, hud.CHARLOTTE_FACE, (1123, 320))
                if fault == "multiple":
                    place(image, hud.CHARLOTTE_FACE, (1064, 320))
                if fault == "target_shift":
                    image[267:300, 1060:1097] = 0
                    enemy_marker(image, hud.BADGE_3, (1065, 273))
                obs = vision.observe(image, profile=vision.DEFAULT_PROFILE, t_ms=0)
                if fault == "selection":
                    obs["skill"] = 2
                if fault == "bar":
                    obs["available"][2] = True
                if fault == "body":
                    obs["targets"]["charlotte"][1] += 1
                reasons = []
                send = Mock()
                target = "ras" if fault == "wrong_enemy" else "charlotte"
                point = vision.approved_position(image, obs, target, reasons=reasons)
                if point is not None:
                    send(point)
                if fault in ("valid", "swapped_numbers", "glyph_only"):
                    send.assert_called_once_with((1147, 395))
                    self.assertEqual(reasons, [])
                else:
                    send.assert_not_called()
                    self.assertEqual(len(reasons), 1)
                    if fault in ("isolated", "spacing", "target_shift"):
                        self.assertEqual(reasons, ["badge_position"])
                    if fault == "no_outline":
                        self.assertEqual(reasons, ["badge_outline"])

        for mode in ("strict", "clear"):
            for n, fault, reason, count in (
                    (1, "missing", "missing_selection", 3), (1, "shift", "guard_denied", 3),
                    (1, "missing_other", "guard_denied", 3),
                    (1, "overlap", "guard_denied", 3), (1, "duplicate_badge", "missing_selection", 3),
                    (2, "wrong_face", "guard_denied", 1), (2, "burn_shift", "guard_denied", 14),
                    (2, "burn_loss", "guard_denied", 14),
                    (2, "swap", "dispatch_failed", 1), (1, "missing_fifth", "missing_selection", 9)):
                with self.subTest(n=n, mode=mode, fault=fault):
                    result, sent = self._host(fault, mode, n)
                    self.assertEqual((result["reason"], len(sent)), (reason, count))
                    self.assertNotEqual(sent[-1].action, "target")

    @staticmethod
    def _unresolved_face(selected):
        image = selected.copy()
        x, y, u, b = vision._button(hud.CHARLOTTE_FACE).area
        patch = image[320:320+b-y, 1121:1121+u-x]
        noise = np.random.default_rng(1).integers(0, 256, patch.shape)
        patch[:] = (patch + noise) / 2
        return image

    @staticmethod
    def _bound_plans(job, images, times, extra=0):
        items, entry = entry_samples(list(zip(times, images)))
        items[-1]["return_ns"] += extra
        return replay(iter(items), entry=entry, review=job, mode="both", allow_auto=True)["rehearsals"]

    def test_bound_effect_next_control(self):
        prefix = [lineup(), control(), control(3), star()]
        for name, current, count in [
            ("next", idol_ready(), 3),
            ("jump", control(actor=hud.ACTOR_TAMARINNE, bar=hud.BAR_IDOL, turn=hud.TURN_3), 2),
            ("old", control(actor=hud.ACTOR_TAMARINNE, bar=hud.BAR_IDOL), 2),
            ("wrong_form", control(turn=hud.TURN_2), 2),
            ("other", eda_turn(hud.TURN_2)[0], 2),
        ]:
            with self.subTest(name=name):
                shots = [*prefix, current, victory()]
                plans = self._bound_plans(example(1), shots, [0, 100, 200, 300, 400, 500])
                with patch.object(self, "_chapter", return_value=(example(1), shots)):
                    result, sent = self._host("chapter", number=1, victory_reason="off_axis")
                self.assertEqual(len(sent), count)
                for run in [result, *plans.values()]:
                    self.assertEqual(len(run["confirmations"]), 1)
                    self.assertEqual((run["completed"], len(run["actions"])), (count - 2, count))
                    self.assertEqual(run["reason"], "off_axis" if count == 3 else "unconfirmed_effect")
                if count == 3:
                    for run in plans.values():
                        action = run["actions"][-1]
                        self.assertEqual((action["t_ms"], action["skill"]), (400, 2))

        # A partial observation must not confirm the effect first and then
        # leak a new request on that same frame.
        observe = vision.observe
        for invalid in ("icons", "current", "targets", "battle_id"):
            def incomplete(image, *, profile, t_ms, field=invalid):
                obs = observe(image, profile=profile, t_ms=t_ms)
                if t_ms == 400:
                    if field == "icons":
                        obs["evidence"]["icons"] = [1.0]
                    elif field == "current":
                        obs["evidence"]["current"] = "eda"
                    else:
                        obs[field] = {} if field == "targets" else "other"
                return obs

            with self.subTest(invalid=invalid), patch.object(vision, "observe", incomplete):
                plans = self._bound_plans(example(1), [*prefix, idol_ready()], [0, 100, 200, 300, 400])
                for run in plans.values():
                    self.assertEqual((run["outcome"], run["completed"], len(run["actions"])), ("stopped", 0, 2))

    def test_bound_terminal_after_enemy(self):
        job, shots = self._chapter(2, "chapter")
        prefix = [shots[0], *shots[5:20]]
        enemy = shots[20]
        end = battle(hud.ARCHIVE_VICTORY, hud.ARCHIVE_RETURN, hud.TURN_6)
        base = [100*i for i in range(len(prefix))]
        for previous in (enemy, battle(hud.TURN_6)):
            seq = [*prefix, previous, end]
            with patch.object(self, "_chapter", return_value=(job, seq)):
                host, sent = self._host("chapter", number=2, victory_reason="off_axis")
            self.assertEqual(len(sent), 10)
            for run in [host, *self._bound_plans(job, seq, base + [1600, 1700]).values()]:
                self.assertEqual((run["outcome"], run["reason"], run["completed"]), ("victory", "off_axis", 5))
                self.assertEqual((len(run["confirmations"]), len(run["actions"])), (5, 10))
                self.assertEqual(len(run["enemy_proof"]), int(previous is enemy))
        for extra in (0, 1):
            # A duplicate does not extend the last enemy-proof deadline.
            plans = self._bound_plans(job, prefix + [enemy, enemy, end], base + [1600, 2500, 3100], extra)
            for run in plans.values():
                self.assertEqual(run["reason"], "result_gap" if extra else "off_axis")
                self.assertEqual(len(run["actions"]), 10)
        for last, reason in [
            ([enemy, victory()], "unverified_result"),
            ([enemy, battle(hud.ARCHIVE_VICTORY, hud.TURN_6)], "enemy_gap"),
            ([enemy, battle(hud.TURN_6, hud.ACTOR_RAS), end], "enemy_changed"),
        ]:
            plans = self._bound_plans(job, prefix + last, base + [1600, 1700, 1800][:len(last)])
            for run in plans.values():
                self.assertEqual((run["reason"], len(run["actions"])), (reason, 10))

    def test_bound_terminal_identity_and_selection(self):
        job, images = self._chapter(2, "chapter")
        end = battle(hud.ARCHIVE_VICTORY, hud.ARCHIVE_RETURN, hud.TURN_1)
        shots = [images[0], images[5], self._unresolved_face(images[6]), end]
        observe = vision.observe
        for fault in ("ok", "stage", "lineup", "battle_id", "unverified", "duplicate", "defeat"):
            def modified(image, *, profile, t_ms, change=fault):
                obs = observe(image, profile=profile, t_ms=t_ms)
                if obs["phase"] == "result":
                    if change == "unverified":
                        obs["evidence"]["result_confirmed"] = False
                    elif change == "duplicate":
                        obs["repeated_scene"] = True
                    elif change == "defeat":
                        obs.update(event="defeat", same_stage=True, eligible=True, free=True, retry_entry="retry")
                    elif change != "ok":
                        obs[change] = "other"
                return obs

            with self.subTest(fault=fault), patch.object(vision, "observe", modified):
                for run in self._bound_plans(job, shots, [0, 100, 200, 300]).values():
                    expected = {"ok": "off_axis", "defeat": "budget_exhausted"}.get(fault, "unverified_result")
                    self.assertEqual((run["reason"], run["completed"], len(run["actions"])), (expected, 0, 1))
                    self.assertFalse(run["confirmations"])
        for run in self._bound_plans(job, shots, [0, 100, 200, 1600], extra=1).values():
            self.assertEqual((run["reason"], len(run["actions"])), ("control_gap", 1))
        with self.assertRaises(ValueError):
            self._bound_plans(job, shots, [0, 100, 200, 199])

    def _mana_pair(self):
        job, shots = self._chapter(2, "trio")
        title = battle(hud.ACTOR_PSYCHE, hud.TURN_2)
        place(title, hud.CAST_END, (97, 78))
        empty = battle(hud.ACTOR_PSYCHE, hud.TURN_2, hud.EMPTY_MAGIC)
        empty[695:700, 408:468] = 30
        return job, [shots[0], *shots[5:10]], title, empty, shots[10], shots[11]

    def test_bound_effect_pair(self):
        job, prefix, title, empty, together, following = self._mana_pair()
        for name, first, second, done_ms in (
            ("title first", title, empty, 700), ("change first", empty, title, 600),
            ("together", together, empty, 600), ("title remains", title, together, 700),
        ):
            with self.subTest(order=name):
                shots = [*prefix, first, second, following]
                for run in self._bound_plans(job, shots, range(0, 900, 100)).values():
                    self.assertEqual([r["t_ms"] for r in run["confirmations"]], [300, 600])
                    self.assertEqual([r["t_ms"] for r in run["actions"]], [100, 200, 400, 500, 800])
                    self.assertEqual(run["completed"], 2)
                    self.assertEqual([r["t_ms"] for r in run["history"]
                                      if r["state"] == "ready" and r["completed"] == 2], [done_ms])
                    self.assertEqual(run["confirmations"][1]["caption"], None if first is empty else "CAST_END")
                    if first is title:
                        self.assertNotIn("change", run["confirmations"][1])

        def marker(image):
            if np.all(image == 121):
                return {"caption": "CAST_END", "landmark": 1, "distance": 1}

        with patch.object(vision, "_cinematic", side_effect=marker):
            shots = [*prefix, title, film_frame(2), empty, following]
            for run in self._bound_plans(job, shots, range(0, 1000, 100)).values():
                self.assertEqual([v["t_ms"] for v in run["cinematic_waits"]], [700, 800])
                self.assertEqual([v["t_ms"] for v in run["confirmations"]], [300, 600])
                self.assertEqual((run["completed"], run["actions"][-1]["t_ms"]), (2, 900))

    @staticmethod
    def _title_marker(image):
        # Isolate the marker just as in film_replay. Actual title, meter,
        # controls, turn and observation timestamps still come from frames.
        if np.all(image == 121):
            return {"caption": "CAST_END", "landmark": 1, "distance": 1}
        if np.all(image == 120):
            return {"caption": "CAST_STAR", "landmark": 1, "distance": 1}

    def test_bound_late_title_order(self):
        job, prefix, title, empty, together, following = self._mana_pair()
        plain = battle(hud.ACTOR_PSYCHE, hud.TURN_2)
        # Positive returns require more than a missing gauge. The original
        # background is exercised separately in test_bound_pre_cutaway_replays.
        plain[210:510, 300:900] = 128
        new_title = title.copy()
        new_title[210:510, 300:900] = 128
        film = film_frame(2)
        for name, middle, landmarks in (
            ("late", [empty, title, film, plain], [800, 900]),
            ("restored_then_caption", [empty, title, film, plain, title], [800, 900]),
            ("new_caption_on_return", [empty, title, film, new_title], [800, 900]),
            ("direct", [empty, title], []),
            ("early", [title, empty, film, plain], [800, 900]),
            ("together", [together, film, plain], [700, 800]),
        ):
            with self.subTest(order=name), patch.object(vision, "_cinematic", side_effect=self._title_marker):
                shots = [*prefix, *middle, following]
                for run in self._bound_plans(job, shots, range(0, len(shots)*100, 100)).values():
                    self.assertEqual([v["t_ms"] for v in run["actions"]], [100, 200, 400, 500, (len(shots)-1)*100])
                    self.assertEqual([v["t_ms"] for v in run["confirmations"]], [300, 600])
                    self.assertEqual(run["completed"], 2)
                    self.assertEqual([v["t_ms"] for v in run["cinematic_waits"]], landmarks)
                    if middle[0] is empty:
                        receipt = run["confirmations"][1]
                        self.assertIsNone(receipt["caption"])
                        self.assertEqual(receipt["target_request"]["t_ms"], 500)
                        delta = receipt["change"]
                        self.assertEqual((delta["before_ms"], delta["after_ms"], delta["net"]), (500, 600, -60))

    def test_bound_late_title_clock(self):
        job, prefix, title, empty, _, following = self._mana_pair()
        plain = fresh_field(battle(hud.ACTOR_PSYCHE, hud.TURN_2))
        # Even a changing backdrop behind the late title cannot restart
        # the interval. Measure all three paths from the 600ms delta.
        moving = title.copy()
        moving[210:510, 300:900] = 128
        for last in (title, moving, frame()):
            for extra in (0, 1):
                shots = [*prefix, empty, title, last, film_frame(2), plain, following]
                items, entry = entry_samples(zip([*range(0, 800, 100), 1600, 2100, 2200, 2300], shots))
                items[9]["return_ns"] += extra
                with self.subTest(extra=extra), patch.object(vision, "_cinematic", side_effect=self._title_marker):
                    result = replay(iter(items), entry=entry, review=job, mode="both", allow_auto=True)
                    for run in result["rehearsals"].values():
                        self.assertEqual((run["completed"], len(run["confirmations"])), (2, 2))
                        self.assertEqual(len(run["actions"]), 4 if extra else 5)
                        self.assertEqual(run["reason"] == "control_gap", bool(extra))
                        self.assertEqual([v["t_ms"] for v in run["cinematic_waits"]], [] if extra else [2100, 2200])
        for extra in (0, 1):
            # No marker: the late banner itself cannot authorize a late hand.
            shots = [*prefix, empty, title, following]
            for run in self._bound_plans(job, shots, [*range(0, 800, 100), 2100], extra).values():
                self.assertEqual(len(run["actions"]), 4 if extra else 5)
                self.assertEqual(run["reason"] == "control_gap", bool(extra))

    def test_bound_late_title_conflict(self):
        job, prefix, title, empty, _, following = self._mana_pair()
        plain = battle(hud.ACTOR_PSYCHE, hud.TURN_2)
        film = film_frame(2)
        original = TacticalArchive.rehearse
        for at, key, value, reason in (
            (700, "repeated_scene", True, "unconfirmed_cinematic"),
            (700, "actor", "eda", "unconfirmed_cinematic"),
            (700, "form", "transcendent", "unconfirmed_cinematic"),
            (700, "skill", 2, "unconfirmed_cinematic"),
            (700, "turn", 1, "turn_reversal"),
            (700, "turn", 3, "unverified_intervening_turn"),
            (700, "battle_id", "other", "wrong_matchup"),
            (700, "caption", "CAST_STAR", "wrong_caption"),
            (700, "change", {"conflict": True}, "cast_conflict"),
            (700, "resource", {"mana": 60}, "unconfirmed_cinematic"),
            (700, "focus", 3, "unconfirmed_cinematic"),
            (700, "attempt", 2, "unconfirmed_cinematic"),
            (800, "attempt", 2, "cinematic_conflict"),
            (900, "change", {"conflict": True}, "cinematic_conflict"),
        ):
            def alter(plan, obs, *, entry_ack=False, image=None, when=at, field=key, data=value):
                if obs["t_ms"] == when:
                    obs = deepcopy(obs)
                    if field == "attempt":
                        plan.engine.confirmations[-1]["attempt"] = data
                    elif field in ("caption", "focus"):
                        obs["evidence"][field] = data
                    else:
                        obs[field] = data
                return original(plan, obs, entry_ack=entry_ack, image=image)

            with (self.subTest(at=at, key=key), patch.object(TacticalArchive, "rehearse", alter),
                  patch.object(vision, "_cinematic", side_effect=self._title_marker)):
                ret = title.copy() if at == 900 else plain
                if at == 900:
                    ret[210:510, 300:900] = 128
                shots = [*prefix, empty, title, film, ret, following]
                for run in self._bound_plans(job, shots, range(0, 1100, 100)).values():
                    self.assertEqual((run["reason"], len(run["actions"]), run["completed"]), (reason, 4, 2))
                    self.assertEqual(len(run["confirmations"]), 2)

    def test_bound_late_title_missing_or_rejected(self):
        job, prefix, title, empty, _, following = self._mana_pair()
        plain = battle(hud.ACTOR_PSYCHE, hud.TURN_2)
        film = film_frame(2)
        other = battle(hud.ACTOR_TAMARINNE, hud.TURN_2)
        for middle, reason in (
            ([plain, film, plain], "unconfirmed_cinematic"),
            ([other, title, film, plain], "unconfirmed_cinematic"),
            ([title, film_frame(), plain], "cinematic_conflict"),
            ([title, film, title], "cinematic_conflict"),
        ):
            shots = [*prefix, empty, *middle, following]
            with patch.object(vision, "_cinematic", side_effect=self._title_marker):
                for run in self._bound_plans(job, shots, range(0, len(shots)*100, 100)).values():
                    self.assertEqual((run["reason"], len(run["actions"]), len(run["confirmations"])), (reason, 4, 2))

        sent = []

        def reject_target(action):
            sent.append(action)
            return len(sent) < 4

        plan = TacticalArchive(load_review(job), armed=True, guard=lambda *_: True, dispatch=reject_target)
        with patch.object(vision, "_cinematic", side_effect=self._title_marker):
            for i, image in enumerate([*prefix, empty, title, film, plain, following]):
                plan.feed(image, t_ms=100*i, return_ns=1_000_000_000 + 100_000_000*i)
                if i == 0:
                    self.assertTrue(plan.confirm_entry(1_000_000_000))
        self.assertEqual((plan.engine.reason, len(sent), len(plan.engine.confirmations)), ("dispatch_failed", 4, 1))
        self.assertFalse(plan._wait_evidence)

    def test_bound_duplicate_sequence(self):
        job, prefix, title, empty, _, following = self._mana_pair()
        restored_title = title.copy()
        restored_title[210:510, 300:900] = 128
        tail = [empty, title, film_frame(2), restored_title, following]
        for pos, picture in enumerate(tail):
            with self.subTest(pos=pos), patch.object(vision, "_cinematic", side_effect=self._title_marker):
                shots = [*prefix, *tail[:pos+1], picture.copy(), *tail[pos+1:]]
                sent = []
                plan = TacticalArchive(load_review(job), armed=True, guard=lambda *_: True,
                                       dispatch=lambda action, calls=sent: calls.append(action) is None)
                snapshots = []
                for i, image in enumerate(shots):
                    plan.feed(image, t_ms=i*100, return_ns=1_000_000_000 + i*100_000_000)
                    if not i:
                        self.assertTrue(plan.confirm_entry(1_000_000_000))
                    snapshots.append((plan._delta_receipt, plan._unseen_ns, plan._banner, plan._hud_restored,
                                      plan._landmark, len(sent), plan.engine.completed, len(plan.engine.confirmations)))
                index = len(prefix) + pos
                self.assertEqual(snapshots[index], snapshots[index+1])
                self.assertEqual((len(sent), plan.engine.completed, len(plan.engine.confirmations)), (5, 2, 2))
                for run in self._bound_plans(job, shots, range(0, len(shots)*100, 100)).values():
                    self.assertEqual([a["t_ms"] for a in run["actions"]], [100, 200, 400, 500, 1000 if pos == 4 else 1100])
                    self.assertEqual([c["t_ms"] for c in run["confirmations"]], [300, 600])
                    self.assertIsNone(run["confirmations"][1]["caption"])
                    self.assertEqual(len(run["cinematic_waits"]), 2)

    def test_bound_pre_cutaway_replays(self):
        job, prefix, title, empty, _, following = self._mana_pair()
        plain = battle(hud.ACTOR_PSYCHE, hud.TURN_2)
        noise = empty.copy()
        noise[301:306, 402:406] = 235
        film = film_frame(2)
        for middle, reason in (
            ([empty, title, film, empty.copy()], "unverified_return"),
            ([empty, title, film, plain], "unverified_return"),
            ([empty, title, film, noise], "unverified_return"),
            ([title, empty, film, plain], "unverified_return"),
            ([empty, title, film, plain, title], "cinematic_conflict"),
            ([empty, title, film, title], "cinematic_conflict"),
        ):
            shots = [*prefix, *middle, following]
            with patch.object(vision, "_cinematic", side_effect=self._title_marker):
                for run in self._bound_plans(job, shots, range(0, len(shots)*100, 100)).values():
                    self.assertEqual((run["reason"], len(run["actions"]), run["completed"]), (reason, 4, 2))
                    self.assertEqual([w["t_ms"] for w in run["cinematic_waits"]], [800])
        moving = title.copy()
        moving[210:510, 300:900] = 128
        for last in (title, moving, frame()):
            shots = [*prefix, empty, title, last, film, plain, following]
            with patch.object(vision, "_cinematic", side_effect=self._title_marker):
                for run in self._bound_plans(job, shots, [*range(0, 800, 100), 1600, 2100, 2200, 2300]).values():
                    self.assertEqual((run["reason"], len(run["actions"])), ("unverified_return", 4))
                    self.assertEqual([w["t_ms"] for w in run["cinematic_waits"]], [2100])

    def test_bound_independent_return_evidence(self):
        job, prefix, title, empty, _, following = self._mana_pair()
        plain = battle(hud.ACTOR_PSYCHE, hud.TURN_2)
        fresh = plain.copy()
        fresh[210:510, 300:900] = 128
        film = film_frame(2)
        # The first required zero on this turn is independently measurable.
        # The same zero played back after the film cannot be used again.
        for middle, times, waits, anchor in (
            ([plain, title, film, empty], [550, 600, 700, 800], [700, 800], 700),
            ([empty, title, film, empty.copy(), fresh, fresh.copy()],
             [600, 700, 800, 900, 1000, 1100], [800, 1000], 1000),
            ([empty, title, film, fresh, empty.copy()], [600, 700, 800, 900, 1000], [800, 900], 900),
        ):
            shots = [*prefix, *middle, following]
            samples = [*range(0, 600, 100), *times, anchor + 1500]
            for extra in (0, 1):
                with self.subTest(waits=waits, extra=extra), patch.object(vision, "_cinematic", side_effect=self._title_marker):
                    for run in self._bound_plans(job, shots, samples, extra).values():
                        self.assertEqual([w["t_ms"] for w in run["cinematic_waits"]], waits)
                        self.assertEqual(len(run["confirmations"]), 2)
                        self.assertEqual(run["completed"], 2)
                        self.assertEqual(len(run["actions"]), 4 if extra else 5)
                        self.assertEqual(run["reason"] == "control_gap", bool(extra))

    def test_bound_field_across_titles(self):
        job, prefix, title, zero, together, following = self._mana_pair()
        plain = battle(hud.ACTOR_PSYCHE, hud.TURN_2)
        noise = plain.copy()
        noise[301:306, 402:406] = 235
        film = film_frame(2)
        for order in ([together], [title, zero], [zero, title]):
            for tail, restored_at in (
                ([plain], None), ([noise], None), ([zero], None), ([order[0].copy()], None),
                ([fresh_field(plain)], 1), ([fresh_field(title)], 1),
                ([plain, fresh_field(plain)], 2), ([fresh_field(plain), plain], 1),
            ):
                mark = 100*(len(prefix)+len(order))
                shots = [*prefix, *order, film, *tail, following]
                expected = [100, 200, 400, 500]
                waits = [mark]
                if restored_at:
                    expected.append(100*(len(shots)-1))
                    waits.append(mark+100*restored_at)
                with (self.subTest(mark=mark, restored_at=restored_at),
                      patch.object(vision, "_cinematic", side_effect=self._title_marker)):
                    for run in self._bound_plans(job, shots, range(0, len(shots)*100, 100)).values():
                        self.assertEqual([a["t_ms"] for a in run["actions"]], expected)
                        self.assertEqual([w["t_ms"] for w in run["cinematic_waits"]], waits)
                        self.assertEqual([c["t_ms"] for c in run["confirmations"]], [300, 600])
                        self.assertEqual(run["completed"], 2)
                        if not restored_at:
                            self.assertIn(run["reason"], ("unverified_return", "cinematic_conflict"))

    def test_bound_field_without_motion(self):
        # Keep the old, caption-only disappearance including the former
        # positive with a moving banner on an otherwise reused backdrop.
        moving = star()
        moving[210:510, 300:900] = 128
        for tail in (
            [(1200, moving), (1801, film_frame()), (2000, restored()), (2100, idol_ready())],
            [(1250, frame()), (1600, film_frame()), (2100, frame()), (2700, restored()), (3100, idol_ready())],
            [(700, film_frame()), (1500, frame()), (2200, restored()), (2400, idol_ready())],
            [(500, film_frame()), (800, restored()), (900, battle(hud.ACTOR_TAMARINNE, hud.TURN_2)),
             (1000, restored()), (1100, idol_ready())],
        ):
            for run in film_replay(*film_inputs(tail))["rehearsals"].values():
                self.assertEqual(len(run["cinematic_waits"]), 1)
                self.assertEqual(len(run["actions"]), 2)
                self.assertIn(run["reason"], ("control_gap", "unverified_return"))
        result, sent = self._host("direct_movie_unchanged", "strict", 1)
        self.assertEqual((result["reason"], len(sent)), ("control_gap", 2))
        job, prefix, title, zero, _, following = self._mana_pair()
        old = battle(hud.ACTOR_PSYCHE, hud.TURN_2)
        old[210:510, 300:900] = 128
        earlier = title.copy()
        earlier[210:510, 300:900] = 128
        shots = [*prefix, zero, title, earlier, film_frame(2), old, following]
        with patch.object(vision, "_cinematic", side_effect=self._title_marker):
            for run in self._bound_plans(job, shots, [*range(0, 800, 100), 1600, 2100, 2200, 2300]).values():
                self.assertEqual((run["reason"], len(run["actions"])), ("unverified_return", 4))

    def test_bound_meter_near_duplicate(self):
        job, prefix, title, zero, together, following = self._mana_pair()
        for first, rest in ((zero, [title]), (title, [zero]), (together, [])):
            noise = first.copy()
            noise[301:306, 402:406] = 235
            for duplicate in (first.copy(), noise):
                shots = [*prefix, first, duplicate, *rest, film_frame(2), fresh_field(title), following]
                times = [*range(0, (len(shots)-3)*100, 100), 2100, 2200, 2300]
                for extra in (0, 1):
                    items, entry = entry_samples(zip(times, shots))
                    items[-3]["return_ns"] += extra
                    with (self.subTest(extra=extra, order=len(rest)),
                          patch.object(vision, "_cinematic", side_effect=self._title_marker)):
                        result = replay(iter(items), entry=entry, review=job, mode="both", allow_auto=True)
                        for run in result["rehearsals"].values():
                            self.assertEqual([a["t_ms"] for a in run["actions"]],
                                             [100, 200, 400, 500] + ([] if extra else [2300]))
                            self.assertEqual([c["t_ms"] for c in run["confirmations"]], [300, 600])
                            self.assertEqual(run["reason"] == "control_gap", bool(extra))
                            self.assertEqual([w["t_ms"] for w in run["cinematic_waits"]], [] if extra else [2100, 2200])
                            if first is zero:
                                receipt = run["confirmations"][1]
                                self.assertIsNone(receipt["caption"])
                                self.assertEqual((receipt["target_request"]["t_ms"], receipt["change"]["net"]), (500, -60))

    def test_bound_meter_near_conflict(self):
        job, prefix, title, zero, _, following = self._mana_pair()
        noise = zero.copy()
        noise[301:306, 402:406] = 235
        original = TacticalArchive.rehearse
        for key, value in (("turn", 3), ("battle_id", "other"), ("current", "eda"), ("focus", 2),
                           ("form", "idol"), ("change", {"conflict": True}), ("attempt", 2)):
            def alter(plan, obs, *, entry_ack=False, image=None, field=key, data=value):
                if obs["t_ms"] == 700:
                    self.assertTrue(obs.get("same_reading") and obs.get("repeated_scene"))
                    obs = deepcopy(obs)
                    if field == "attempt":
                        plan.engine.confirmations[-1]["attempt"] = data
                    elif field in ("current", "focus"):
                        obs["evidence"][field] = data
                    else:
                        obs[field] = data
                return original(plan, obs, entry_ack=entry_ack, image=image)

            shots = [*prefix, zero, noise, title, film_frame(2), fresh_field(title), following]
            with (self.subTest(field=key), patch.object(TacticalArchive, "rehearse", alter),
                  patch.object(vision, "_cinematic", side_effect=self._title_marker)):
                for run in self._bound_plans(job, shots, range(0, 1200, 100)).values():
                    self.assertEqual((len(run["actions"]), len(run["confirmations"])), (4, 2))
                    self.assertFalse(run["cinematic_waits"])

    def test_bound_duplicate_guards(self):
        job, images = self.host_input(hud.TURN_2)
        shots = [*images[:2], images[1].copy(), *images[2:]]
        for fault in ("copy_cancel", "copy_withdraw", "copy_focus"):
            with self.subTest(fault=fault), patch.object(self, "host_input", return_value=(job, shots)):
                summary, sent = self._host(fault)
                self.assertEqual((summary["outcome"], len(sent), len(summary["confirmations"])), ("stopped", 1, 0))

    def test_bound_effect_cutoff_and_delivery(self):
        job, prefix, title, empty, _, following = self._mana_pair()
        # Receipt, effect observation and the next ready frame are separate.
        # The effect cannot restart the original visibility deadline.
        for extra in (0, 1):
            for shots, times in (([*prefix, title, empty], [*range(0, 700, 100), 2100]),
                                 ([*prefix, title, empty, following], [*range(0, 800, 100), 2100])):
                for run in self._bound_plans(job, shots, times, extra).values():
                    self.assertEqual(len(run["confirmations"]), 2)
                    self.assertEqual(run["completed"], 1 if extra and len(shots) == 8 else 2)
                    self.assertEqual(len(run["actions"]), 4 + int(not extra and len(shots) == 9))
                    # Adjacent sample continuity precedes the evidence
                    # deadline when there was no intervening observation.
                    if extra:
                        self.assertEqual(run["reason"], "time_gap" if len(shots) == 8 else "control_gap")
                    else:
                        self.assertEqual(run["reason"], "end_while_ready" if len(shots) == 8 else "end_while_selected")
        sent = []

        def deliver(action):
            sent.append(action)
            return len(sent) < 4

        plan = TacticalArchive(load_review(job), armed=True, guard=lambda *_: True, dispatch=deliver)
        for i, image in enumerate([*prefix, title, empty, following]):
            plan.feed(image, t_ms=100*i, return_ns=1_000_000_000 + 100_000_000*i)
            if i == 0:
                self.assertTrue(plan.confirm_entry(1_000_000_000))
        self.assertEqual((plan.engine.reason, len(sent), len(plan.engine.confirmations), plan.engine.completed),
                         ("dispatch_failed", 4, 1, 1))

    def test_bound_effect_conflicts(self):
        job, prefix, title, empty, _, following = self._mana_pair()
        unreadable = battle(hud.ACTOR_PSYCHE, hud.TURN_2)
        for shot in (unreadable, battle(hud.ACTOR_EDA, hud.TURN_2), battle(hud.ACTOR_PSYCHE, hud.TURN_3, hud.EMPTY_MAGIC)):
            for run in self._bound_plans(job, [*prefix, title, shot, following], range(0, 900, 100)).values():
                self.assertEqual((run["completed"], len(run["actions"]), len(run["confirmations"])), (1, 4, 2))

        from tasks.tactical_archive.changes import Changes
        observe = Changes.observe
        for field, value in (("form", "transcendent"), ("actor", "eda"), ("skill", 2), ("turn", 1),
                             ("battle_id", "elsewhere"), ("conflict", True), ("selected", False),
                             ("before_ms", 400), ("after_ms", 600), ("before", 59), ("net", -59)):
            def altered(changes, obs, t_ms, key=field, wrong=value):
                if t_ms == 700 and key in ("form", "actor", "skill", "turn", "battle_id"):
                    return observe(changes, dict(obs, **{key: wrong}), t_ms)
                result = observe(changes, obs, t_ms)
                if t_ms == 700:
                    self.assertEqual(result["change"]["before_ms"], 500)
                    result["change"][key] = wrong
                return result

            with self.subTest(field=field), patch.object(Changes, "observe", altered):
                for run in self._bound_plans(job, [*prefix, title, empty, following], range(0, 900, 100)).values():
                    self.assertEqual((run["completed"], len(run["actions"]), len(run["confirmations"])), (1, 4, 2))
                    if field == "conflict":
                        self.assertEqual(run["reason"], "cast_conflict")

    def test_bound_transition_actor(self):
        job, shots = self._chapter(2, "trio")
        prefix = [shots[0], *shots[5:8]]
        same_background = battle(hud.ACTOR_EDA, hud.TURN_1)
        own = fresh_field(same_background)
        for name, tail, start, credit in (
            ("other", [restored()], 300, False), ("absent", [battle(hud.TURN_1)], 300, False),
            ("same", [own], 300, True), ("repeated", [own, own.copy()], 400, False),
            ("title_only_removed", [same_background], 300, False),
            ("changed", [own, restored()], 400, False),
        ):
            for extra in (0, 1):
                with self.subTest(scene=name, extra=extra):
                    times = [*range(0, start+1, 100), start+1300, start+1500]
                    for run in self._bound_plans(job, [*prefix, *tail, shots[8]], times, extra).values():
                        self.assertEqual([v["t_ms"] for v in run["confirmations"]], [300])
                        stop = bool(extra and not credit)
                        self.assertEqual(run["reason"] == "control_gap", stop)
                        self.assertEqual([v["t_ms"] for v in run["actions"]], [100, 200] if stop else [100, 200, start+1500])

    def test_bound_cast_ownership(self):
        job, chapter = self._chapter(2, "trio")
        jump = [chapter[i] for i in (0, 5, 6, -2, -1)]
        with patch.object(self, "_chapter", return_value=(job, jump)):
            host, sent = self._host("chapter", number=2)
        self.assertEqual(len(sent), 2)
        for run in [host, *self._bound_plans(job, jump, [0, 100, 200, 300, 400]).values()]:
            self.assertEqual((run["reason"], run["completed"], len(run["actions"])), ("unconfirmed_action", 0, 2))
            self.assertFalse(run["confirmations"])

        shots = [chapter[0], chapter[5], chapter[6], star(), chapter[7]]
        for extra in (0, 1):
            for run in self._bound_plans(job, shots, [0, 100, 200, 1500, 1700], extra).values():
                self.assertEqual(len(run["actions"]), 2)
                self.assertEqual(run["reason"] == "control_gap", bool(extra))
                self.assertEqual([s["caption"] for s in run["confirmations"]], [] if extra else ["CAST_TRY"])

        # A real banner that belongs to another hand cannot update the
        # previous receipt or provide the next cinematic's timing origin.
        for extra in (0, 1):
            items, receipt = film_inputs([(1300, chapter[7]), (1800, film_frame())])
            items[-1]["return_ns"] += extra
            for run in film_replay(items, receipt)["rehearsals"].values():
                self.assertEqual(len(run["cinematic_waits"]), 1-extra)
                self.assertEqual((len(run["actions"]), len(run["confirmations"])), (2, 1))

    def test_bound_cast_identity_fields(self):
        job, images = self._chapter(2, "trio")
        shots = [images[0], images[5], images[6], images[7], images[7]]
        observe = vision.observe
        for key, val in (("skill", 2), ("form", "idol"), ("actor", "laia"), ("current", "psyche"),
                         ("caption", "CAST_END"), ("battle_id", "elsewhere")):
            def altered(image, *, profile, t_ms, field=key, value=val):
                obs = observe(image, profile=profile, t_ms=t_ms)
                if t_ms == 1500:
                    (obs["evidence"] if field in ("caption", "current") else obs)[field] = value
                return obs

            expected = {"caption": "wrong_caption", "battle_id": "wrong_matchup"}.get(key, "control_gap")
            with self.subTest(field=key), patch.object(vision, "observe", altered):
                for run in self._bound_plans(job, shots, [0, 100, 200, 1500, 1700], 1).values():
                    self.assertEqual((run["reason"], len(run["actions"]), len(run["confirmations"])),
                                     (expected, 2, 0))

    def test_bound_finish_motion_history(self):
        job, images = self._chapter(2, "trio")
        old = battle(hud.TURN_8)
        left, right, both = old.copy(), old.copy(), old.copy()
        left[260:390, 185:600] = 125
        right[260:390, 680:1095] = 125
        both[260:390, 185:1095] = 125
        prefix = [images[0], *images[5:-2], old, images[-2]]
        base = [100*i for i in range(len(prefix))]
        start = base[-1]
        for partial, extra, allowed in ((old, 0, True), (old, 1, False), (left, 1, False),
                                         (right, 1, False), (both, 1, True)):
            shots = prefix + [frame(), partial, images[-1]]
            times = base + [start+300, start+1300, start+1500]
            for run in self._bound_plans(job, shots, times, extra).values():
                self.assertEqual(run["reason"], "matched" if allowed else "control_gap")
                self.assertEqual((len(run["confirmations"]), len(run["actions"])), (7, 15))
        for repeat in (old, both, left, right):
            shots = prefix + [both, repeat, images[-1]]
            times = base + [start+300, start+1300, start+1800]
            for run in self._bound_plans(job, shots, times, 1).values():
                self.assertEqual((run["reason"], run["completed"], len(run["actions"])), ("control_gap", 7, 15))

    def test_bound_shared_evidence_clock(self):
        job, images = self._chapter(2, "trio")
        weak = self._unresolved_face(images[6])
        for first in (frame(), images[5], battle(hud.TURN_1)):
            samples = [images[0], images[5], first, weak, images[6]]
            for finish, extra in ((1600, 0), (1600, 1), (1601, 0)):
                late = finish > 1600 or extra
                for run in self._bound_plans(job, samples, [0, 100, 400, 1400, finish], extra).values():
                    self.assertEqual([a["t_ms"] for a in run["actions"]], [100] if late else [100, 1600])
                    self.assertEqual(run["reason"] == "control_gap", bool(late))
        # A blank between a cast and a digit-only transition cannot move
        # the start of an incoming enemy's identity window.
        prefix = [images[0], *images[5:20]]
        times = [100*i for i in range(len(prefix))]
        for extra in (0, 1):
            shots = prefix + [frame(), battle(hud.TURN_6), images[20]]
            for run in self._bound_plans(job, shots, times + [1800, 2500, 3000], extra).values():
                self.assertEqual(len(run["enemy_proof"]), 1-extra)
                self.assertEqual(run["reason"] == "enemy_gap", bool(extra))
                self.assertEqual(len(run["actions"]), 10)

    def test_bound_burn_and_completion_clock(self):
        job, chapter = self._chapter(2, "trio")
        images = [chapter[0], *chapter[5:]]
        # Waiting for a prompt, waiting for burn acknowledgement, then
        # waiting for a result. The previous request / cast anchors each.
        no_prompt = images[-4].copy()
        x, y, u, v = vision._button(hud.BURN_PROMPT).area
        no_prompt[y:v, x:u] = 0
        for n, partial, count in ((4, no_prompt, 13), (3, images[-4], 14), (1, images[-2], 15)):
            prefix = images[:-n]
            samples = prefix + [frame(), partial, images[-n]]
            origin = (len(prefix)-1)*100
            times = [100*i for i in range(len(prefix))] + [origin+300, origin+1300, origin+1500]
            for extra in (0, 1):
                for run in self._bound_plans(job, samples, times, extra).values():
                    self.assertEqual(run["reason"] == "control_gap", bool(extra), (n, run["reason"]))
                    self.assertEqual(len(run["actions"]), count + int(not extra and n > 1))
                    if n == 1 and not extra:
                        self.assertEqual(run["outcome"], "victory")

    def test_bound_result_turn_window(self):
        job, chapter = self._chapter(2, "chapter")
        prefix = [chapter[0], *chapter[5:20]]
        # Same and immediately adjacent terminal observations do not credit
        # any unseen action. A pending identity pins the visible turn.
        for extra, valid in (([], (5, 6)), ([battle(hud.TURN_6)], (6,)), ([chapter[20]], (6,))):
            for digit in (4, 5, 6, 9):
                end = battle(hud.ARCHIVE_VICTORY, hud.ARCHIVE_RETURN, getattr(hud, f"TURN_{digit}"))
                seq = prefix + extra + [end]
                times = [100*i for i in range(len(seq))]
                with patch.object(self, "_chapter", return_value=(job, seq)):
                    host, sent = self._host("chapter", number=2, victory_reason="off_axis")
                self.assertEqual(len(sent), 10)
                for run in [host, *self._bound_plans(job, seq, times).values()]:
                    self.assertEqual(run["reason"], "off_axis" if digit in valid else "unverified_result")
                    self.assertEqual((run["completed"], len(run["actions"])), (5, 10))
        for tail in ([], [(500, film_frame())], [(500, film_frame()), (700, restored())]):
            for digit in (hud.TURN_1, hud.TURN_3):
                end = battle(hud.ARCHIVE_VICTORY, hud.ARCHIVE_RETURN, digit)
                for run in film_replay(*film_inputs(tail + [(900, end)]))["rehearsals"].values():
                    self.assertEqual(run["reason"], "off_axis" if digit is hud.TURN_1 else "unverified_result")
                    self.assertEqual((run["completed"], len(run["actions"])), (0, 2))

    def test_bound_selection_deadline(self):
        job, images = self._chapter(2, "trio")
        uncertain = self._unresolved_face(images[6])
        self.assertLess(vision._charlotte_face(uncertain)[1], 0.8)
        shots = [images[0], images[5], uncertain, uncertain, images[6]]
        for extra in (0, 1):
            for run in self._bound_plans(job, shots, [0, 100, 400, 1400, 1600], extra).values():
                self.assertEqual([a["t_ms"] for a in run["actions"]], [100] if extra else [100, 1600])
                if extra:
                    self.assertEqual(run["reason"], "control_gap")
        for bad in ("shift", "duplicate", "change", "wrong_actor", "wrong_turn", "wrong_skill"):
            other = images[6].copy()
            if bad == "shift":
                other[302:397, 1060:1230] = 0
                place(other, hud.CHARLOTTE_FACE, (1124, 320))
            elif bad == "duplicate":
                place(other, hud.CHARLOTTE_FACE, (1064, 320))
            elif bad == "change":
                enemy_marker(other, hud.BADGE_2, (773, 285))
                enemy_marker(other, hud.BADGE_1, (903, 208))
            elif bad == "wrong_actor":
                other = control(3)
            elif bad == "wrong_turn":
                place(other, hud.TURN_2)
            else:
                other = images[5]
            with self.subTest(bad=bad):
                seq = [*shots[:3], other, images[6]]
                for run in self._bound_plans(job, seq, [0, 100, 200, 300, 400]).values():
                    self.assertEqual([a["action"] for a in run["actions"]], ["skill"])
                    self.assertIn(run["reason"], ("guard_denied", "selection_changed"))

    def test_bound_enemy_deadline(self):
        job, images = self._chapter(2, "trio")
        prefix = [images[0], *images[5:20]]
        base = [100*i for i in range(len(prefix))]
        transfer = battle(hud.TURN_6)
        enemy = images[20]
        for extra in (0, 1):
            for tail in ([transfer, transfer, enemy], [enemy, enemy, images[21]]):
                # The first case is timed from the last known turn. The second
                # is timed from the only fresh actor proof, not its duplicate.
                finish = 3000 if tail[0] is transfer else 3100
                plans = self._bound_plans(job, prefix + tail, base + [1600, 2700, finish], extra)
                for run in plans.values():
                    self.assertEqual(run["reason"] == "enemy_gap", bool(extra))
                    self.assertEqual(len(run["enemy_proof"]), int(not extra or finish == 3100))
                    self.assertEqual(len(run["actions"]), 10 + int(not extra and finish == 3100))
        # Keep the old actor and all pixels except the turn digit. The next
        # ready control cannot manufacture a second witnessed enemy turn.
        first_job, first = self._chapter(1, "chapter")
        same = first[20].copy()
        place(same, hud.TURN_7)
        shots = [first[0], *first[5:21], same, first[22]]
        for run in self._bound_plans(first_job, shots, [100*i for i in range(len(shots))]).values():
            self.assertEqual([item["turn"] for item in run["enemy_proof"]], [6])
            self.assertEqual((run["reason"], len(run["actions"])), ("unverified_intervening_turn", 10))

    def test_bound_interleaved_turns(self):
        for fault, count in (("ok", 15), ("missing", 10), ("switched", 10), ("regression", 10),
                             ("control", 10), ("covered", 10), ("trio_four", 14), ("trio_changed", 14)):
            with self.subTest(fault=fault):
                job, images = self._chapter(2, fault if fault.startswith("trio") else "trio")
                enemy = [battle(hud.TURN_6), images[20]]
                if fault == "missing":
                    enemy = [battle(hud.TURN_6, hud.CAST_LIGHT)]
                elif fault == "switched":
                    enemy.append(battle(hud.TURN_6, hud.ACTOR_RAS))
                elif fault == "regression":
                    enemy.append(battle(hud.TURN_5, hud.ACTOR_DORIS))
                elif fault == "control":
                    place(enemy[-1], hud.BAR_IDOL)
                elif fault == "covered":
                    enemy[-1][20:74, 220:270] = 0
                images[20:21] = enemy
                images.insert(6, self._unresolved_face(images[6]))
                shots = [images[0], *images[5:]]
                plans = self._bound_plans(job, shots, [600*i for i in range(len(shots))])
                with patch.object(self, "_chapter", return_value=(job, shots)):
                    actual, sent = self._host("chapter", "strict", 2)
                self.assertEqual(len(sent), count)
                self.assertEqual(actual["receipts"][1]["frame"], 3)
                for plan in plans.values():
                    self.assertEqual(plan["reason"], actual["reason"])
                    self.assertEqual([a["action"] for a in plan["actions"]], [a.action for a in sent])
                    self.assertEqual(plan["reason"] == "matched", fault == "ok")

    def test_bound_original_turn_chain(self):
        for mode in ("strict", "clear"):
            for n, fault, reason in (
                    (1, "skip_enemy", "unverified_intervening_turn"), (2, "skip_enemy", "guard_denied"),
                    (1, "bar_enemy", "unverified_intervening_turn"), (2, "hidden_enemy", "enemy_gap"),
                    (1, "frozen_enemy", "enemy_gap"),
                    (2, "ally", "budget_exhausted" if mode == "strict" else "auto_not_authorized")):
                with self.subTest(n=n, mode=mode, fault=fault):
                    result, sent = self._host(fault, mode, n)
                    self.assertEqual((result["reason"], len(sent), result["completed"]), (reason, 10, 5))

    def test_bound_original_owner(self):
        for mode in ("strict", "clear"):
            result, sent = self._host("contender", mode, 1)
            self.assertEqual((result["reason"], len(sent)), ("matched", 15))
            result, sent = self._host("unknown", mode, 2)
            self.assertEqual((result["reason"], len(sent)), ("dispatch_failed", 2))
            self.assertFalse(result["receipts"][-1]["acknowledged"])

    def test_bound_single_identity(self):
        for fault in ("single_before", "single_absent", "single_label", "single_wrong", "single_shift",
                      "single_double"):
            with self.subTest(fault=fault):
                result, sent = self._host(fault)
                self.assertEqual((result["reason"], len(sent)),
                                 ("guard_denied", 3 if fault == "single_before" else 4))

    def test_bound_production_gate_rejects_gray(self):
        result, sent = self._host("unpatched_gate", "strict", 1)
        self.assertEqual((result["reason"], sent), ("control_gap", []))

    def test_bound_cinematic(self):
        for suffix, reason in (("", "matched"), ("wrong_clip", "cinematic_conflict"),
                               ("absent", "control_gap"), ("stale", "control_gap"),
                               ("pending", "unconfirmed_cinematic"), ("manual", "unverified_return")):
            with self.subTest(suffix=suffix):
                result, sent = self._host("direct_movie_" + suffix, "strict", 1)
                self.assertEqual((result["reason"], len(sent)), (reason, 2 if suffix else 15))
                if not suffix:
                    self.assertEqual([item["turn"] for item in result["cinematic_waits"]], [1, 1])
                    self.assertEqual([r["frame"] for r in result["receipts"][:3]], [1, 2, 8])

    def test_bound_process_claim(self):
        def probe(token, code, expected):
            child = subprocess.run(
                [sys.executable, "-B", "-c",
                 "import tests.tactical_archive.test_replay as t; token=t.sys.argv[1]; " + code, token],
                cwd=EXAMPLES.parents[2], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30)
            record_action(("process", expected, child.returncode))
            self.assertEqual(child.returncode, expected, child.stdout[-500:])
            return child.stdout

        token = uuid4().hex
        check = "t.check_owner(token, 'clear')"
        with self.subTest(phase="active"):
            result, sent = self._host("unknown", token=token, on_claim=lambda: probe(token, check, 0))
            self.assertEqual((result["reason"], len(sent)), ("dispatch_failed", 2))
            self.assertFalse(result["receipts"][-1]["acknowledged"])
        with self.subTest(phase="unknown"):
            probe(token, check, 0)
        with self.subTest(phase="accepted"):
            token = uuid4().hex
            self.assertEqual(self._host(token=token)[0]["reason"], "matched")
            probe(token, check, 0)
        with self.subTest(phase="abnormal"):
            token = uuid4().hex
            output = probe(token, "t.ArchiveReplayTests()._host(token=token, on_send=lambda s,r: "
                           "(print('called', flush=True), t.os._exit(37)))", 37)
            self.assertIn(b"called", output)
            check_owner(token)

    def test_bound_callback_and_coordinates(self):
        from dev_tools.tactical_archive import host

        for fault in ("last_reenter", "reenter_foreground", "reenter_scope", "postdated"):
            with self.subTest(fault=fault):
                result, sent = self._host(fault)
                if fault == "postdated":
                    self.assertEqual((result["reason"], sent), ("unpaired_entry", []))
                else:
                    self.assertEqual((result["reason"], len(sent)), ("dispatch_failed", 1))
                    self.assertFalse(result["receipts"][-1]["called"])

        def during_send(session, request):
            with self.assertRaisesRegex(RuntimeError, "callback reentry"):
                session._capture.dispatch(validate=self.fail, send=self.fail)

        result, sent = self._host("reenter_send", on_send=during_send)
        self.assertEqual((result["reason"], len(sent)), ("dispatch_failed", 1))
        self.assertTrue(result["receipts"][0]["acknowledged"])
        self.assertFalse(result["receipts"][0]["accepted"])
        from dev_tools.tactical_archive import sequence

        gate = sequence.FrameGate()
        gate._start(lambda: 0, 1, lambda: True)
        with gate._locked("capture"):
            with self.assertRaisesRegex(RuntimeError, "callback reentry"):
                _ = gate.latest
        self.assertFalse(gate.before_limit(0))
        with patch.object(host, "_raw_point", wraps=host._raw_point) as convert:
            result, sent = self._host()
            self.assertEqual(convert.call_count, len(sent))
            self.assertEqual([c.args[1] for c in convert.call_args_list], [r.point for r in sent])
            self.assertEqual([r.point for r in sent], [
                (1220, 662), (136, 370), (1121, 662), (689, 660), (1147, 395)])
        with self.assertRaises(ValueError):
            host._raw_point(frame()[1:], (136, 370))

    def test_entry_transport_deadline(self):
        """Run the real entry, framing and command writer against a memory channel."""
        import struct
        from dev_tools.tactical_archive import capture, entry, host, sequence
        from tasks.tactical_archive.engine import STAGE

        pixels = np.pad(lineup(), ((0, 0), (0, 0), (0, 1))).tobytes()
        packet = b"OKAYOKAY" + struct.pack("<IIII", 1280, 720, 1, 0) + pixels
        for monitored in (False, True):
            for case, over, counts in (
                ("precheck", 1_000_000, (0, 0, 0, 0)),
                ("precheck", 1, (0, 0, 0, 0)),
                ("precheck", 0, (0, 0, 0, 0)),
                ("precheck", -1, (1, 1, 2, 1)),
                ("connect", 1, (1, 1, 0, 0)),
                ("select", 1, (1, 1, 1, 0)),
                ("send", 1, (1, 1, 1, 0)),
                ("cancel", -1, (1, 1, 1, 0)),
                ("guard", 1, (1, 1, 1, 0)),
                ("timeout_cancel", -1, (1, 1, 1, 0)),
                ("final_cancel", -1, (1, 1, 1, 0)),
                ("final_select_cancel", -1, (1, 1, 0, 0)),
                ("final_expiry", -1, (1, 1, 1, 0)),
                ("final_cutoff", 0, (1, 1, 1, 0)),
                ("repeat", 1, (0, 0, 0, 0)),
                ("return", 1, (1, 1, 2, 1)),
            ):
                with self.subTest(monitored=monitored, case=case, over=over):
                    token = uuid4().hex
                    root = claim_sandbox().parent / "entry_tests" / token
                    root.parent.mkdir(parents=True, exist_ok=True)
                    now = [100_000_000]
                    current, calls, commands, waits, connections = [], [], [], [], []
                    events = []
                    state = dict(attempt=token, authorized=True, private=True, exclusive=True, bound=True,
                                 lease=True, foreground=True, stopped=True, serial="offline", watching=True,
                                 idle=True, generation=0, valid_until_ns=60_000_000_000)

                    def clock():
                        if not current:
                            now[0] += 1
                        return now[0]

                    def check_guard():
                        if "second_set" in events:
                            self.fail("External check after the last timeout setting")
                        if events and events[-1] == "first_set":
                            events.append("authorized")
                        if case == "guard" and current and commands[-1].startswith(b"host:"):
                            now[0] = current[0] + over

                    def live():
                        check_guard()
                        state["source_seq"] = state.get("source_seq", 0) + 1
                        return dict(state, source_ns=clock(), checked_ns=clock())

                    def foreground(_):
                        check_guard()
                        if current and case in ("precheck", "repeat"):
                            now[0] = current[0] + over
                        return True

                    def connect(address, timeout):
                        connections.append(timeout)
                        if current:
                            waits.append(timeout)
                            if case == "connect":
                                now[0] = current[0] + over
                        incoming = io.BytesIO(packet)
                        adapter = MagicMock()
                        link = adapter.__enter__.return_value

                        def receive(view):
                            if current and incoming.tell() == 0:
                                if case == "select":
                                    now[0] = current[0] + over
                                if case == "cancel":
                                    owner.cancel()
                            return incoming.readinto(view)

                        def timeout_set(value):
                            if current:
                                waits.append(value)
                                # Only touch the intended command. Offset four means
                                # the complete OKAY for device selection was read.
                                offset = 0 if case == "final_select_cancel" else 4
                                if case.startswith("final_") and incoming.tell() == offset and len(events) < 3:
                                    if not events:
                                        events.append("first_set")
                                    else:
                                        self.assertEqual(events, ["first_set", "authorized"])
                                        events.append("second_set")
                                        if case == "final_expiry":
                                            now[0] = state["valid_until_ns"]
                                        elif case == "final_cutoff":
                                            now[0] = current[0]
                                        else:
                                            owner.cancel()
                                            events.append("cancelled")
                                if case == "send" and incoming.tell() == 4:
                                    now[0] = current[0] + over
                                if case == "timeout_cancel" and incoming.tell() == 4:
                                    owner.cancel()

                        link.settimeout.side_effect = timeout_set

                        def send(data):
                            commands.append(data[4:])
                            if current and commands[-1] == b"exec:screencap":
                                now[0] += 2
                                # Bound the negative test even if a broken sender
                                # ignores expiry and the fixture clock is frozen.
                                if case == "final_expiry":
                                    owner.cancel()

                        link.sendall.side_effect = send
                        link.recv_into.side_effect = receive

                        def finish(size):
                            if current and case == "return":
                                now[0] = current[0] + over
                            return incoming.read(size)

                        link.recv.side_effect = finish
                        return adapter

                    def approve(sample):
                        proof = entry.EntryApproval(token, STAGE, sample.returned_ns,
                                                    (640, 655), True, True, True, True)
                        return entry.PreviewChecks(proof, False, False, False, False)

                    def enter(call):
                        self.assertTrue((root / "request.json").is_file())
                        calls.append(call)
                        return entry.EntryReply(call, True)

                    owner = entry.EntryObservation(
                        "offline", attempt=token, authority=state.copy, foreground=foreground,
                        live=live if monitored else None, approve=approve, enter=enter,
                        in_scope=lambda s: s.requested_ns < s.returned_ns)
                    take = owner._capture
                    baseline = 2 if case == "repeat" else 1

                    def capture_one():
                        if len(owner._frames) == baseline:
                            self.assertIs(json.loads((root / "response.json").read_bytes())["delivered"], True)
                            current.append(owner._opening.last_positive + 1_500_000_000)
                            now[0] = current[0] - 1_000_000
                            if case == "final_expiry":
                                state["valid_until_ns"] = now[0] + 100
                        return take()

                    with (patch.object(host, "_CLAIM_ROOT", claim_sandbox()),
                          patch.object(owner, "_capture", capture_one),
                          patch.object(capture.socket, "create_connection", connect),
                          patch.object(capture, "_read_rgba", wraps=capture._read_rgba) as backend,
                          patch.object(capture.time, "perf_counter_ns", clock),
                          patch.object(entry, "monotonic_ns", clock)):
                        expected = PermissionError if case in (
                            "cancel", "timeout_cancel", "final_cancel", "final_select_cancel", "final_expiry"
                        ) else TimeoutError
                        with self.assertRaises((TimeoutError, PermissionError)) as failure:
                            owner.run(root)
                    raw = (root / "private/raw.partial").read_bytes()
                    position, stored = len(sequence._MAGIC), 0
                    while position < len(raw):
                        size = sequence._HEADER.unpack_from(raw, position)[-1]
                        position += sequence._HEADER.size + size
                        stored += 1
                    self.assertEqual(position, len(raw))
                    self.assertEqual(len(current), 1)
                    if case == "return":
                        self.assertEqual(owner.trace[-2]["phase"], "before_copy")
                    after = commands[2 * baseline:]
                    self.assertEqual(commands[:2 * baseline], [b"host:transport:offline", b"exec:screencap"] * baseline)
                    observed = (backend.call_count - baseline, len(connections) - baseline,
                                len(after), after.count(b"exec:screencap"))
                    record_action((monitored, case, over, observed, stored, len(calls), waits,
                                   type(failure.exception).__name__, events, current[0] - now[0]))
                    self.assertEqual(observed, counts)
                    self.assertIsInstance(failure.exception, expected)
                    if case.startswith("final_"):
                        self.assertEqual(events[:3], ["first_set", "authorized", "second_set"])
                        self.assertEqual(after, [] if case == "final_select_cancel" else [b"host:transport:offline"])
                        if case == "final_expiry":
                            self.assertEqual(waits[-1], 100 / 1e9)
                        if case in ("final_cancel", "final_select_cancel"):
                            self.assertEqual(events[-1], "cancelled")
                            self.assertGreater(current[0], now[0])
                    self.assertEqual((stored, len(calls)), (baseline, 1))
                    self.assertFalse((root / "seal.json").exists())
                    if waits:
                        self.assertLessEqual(max(waits), 1e-9 if case == "precheck" else 0.001)

    def test_entry_supervised_decision(self):
        """Exercise the production observation and transfer boundary, without device I/O."""
        from hashlib import sha256
        from dev_tools.tactical_archive import capture, entry, host
        from tasks.tactical_archive.engine import STAGE

        # Detached test assets, not approved preview artwork. These digests
        # exercise equality only. They have no authority outside this test.
        source = lineup()
        templates = entry.PreviewTemplates(*(sha256(source[y:v, x:u].tobytes()).hexdigest()
                                            for x, y, u, v in entry._REGIONS))
        for x, y, _, _ in entry._REGIONS:
            other = source.copy()
            other[y, x] ^= 1
            self.assertFalse(templates.matches(other))
        for case in ("accepted", "unpaired", "cost", "reward", "account", "unknown", "dots",
                     "mismatch", "review_limit", "heavy_denied", "focus", "lease", "idle",
                     "foreground", "bound", "private", "watching", "generation", "stopped",
                     "clock", "snapshot", "restamped", "old_source", "same_seq", "untrusted_template",
                     "late", "cancel", "after_call"):
            with self.subTest(case=case):
                token = uuid4().hex
                root = claim_sandbox().parent / "entry_tests" / token
                root.parent.mkdir(parents=True, exist_ok=True)
                state = dict(attempt=token, authorized=True, private=True, exclusive=True, bound=True,
                             lease=True, foreground=True, stopped=True, serial="offline", watching=True,
                             idle=True, generation=0, valid_until_ns=60_000_000_000)
                audit = []
                sent, reads, reviews = [], [], []
                now = [100_000_000]

                def clock():
                    now[0] += 1
                    return now[0]

                def live():
                    audit.append("live")
                    if not reviews or case not in ("restamped", "old_source"):
                        state["source_ns"] = clock()
                    if not reviews or case not in ("restamped", "same_seq"):
                        state["source_seq"] = state.get("source_seq", 0) + 1
                    return dict(state, checked_ns=1 if case == "snapshot" and reviews else clock())

                def authority():
                    audit.append("external")
                    if case == "heavy_denied" and reviews:
                        return dict(state, exclusive=False)
                    return state.copy()

                def foreground(serial):
                    self.assertEqual(serial, "offline")
                    audit.append("foreground")
                    if reviews and not sent:
                        if case == "focus":
                            return False
                        if case == "cancel":
                            worker = threading.Thread(target=owner.cancel)
                            worker.start()
                            worker.join(2)
                            self.assertFalse(worker.is_alive())
                        if case in ("lease", "idle", "foreground", "bound", "private", "watching", "stopped"):
                            state[case] = False
                        if case == "generation":
                            state["generation"] += 1
                        if case == "clock":
                            state["valid_until_ns"] = now[0] + 1
                        if case == "late":
                            now[0] += 1_500_000_001
                    return True

                def transfer(serial, deadline, counter, *, command_guard):
                    if reads:
                        self.assertEqual(case, "accepted")
                        response = json.loads((root / "response.json").read_bytes())
                        self.assertIs(response["delivered"], True)
                        self.assertLess(response["response_ns"], now[0])
                    reads.append(now[0])
                    now[0] += 200_000_000
                    return np.pad(source if len(reads) == 1 else control(),
                                  ((0, 0), (0, 0), (0, 1))).tobytes()

                def approve(sample):
                    reviews.append(sample.returned_ns)
                    self.assertFalse(sample.image.flags.writeable)
                    proof = entry.EntryApproval(token, STAGE, sample.returned_ns, (640, 655),
                                                True, True, True, True)
                    if case == "review_limit":
                        now[0] += 149_999_999  # clock() contributes the last ns
                    if case == "accepted":
                        now[0] += 149_999_998
                    return entry.PreviewChecks(proof, case == "cost", case == "reward",
                                               case == "account", None if case == "dots" else case == "unknown")

                def enter(call):
                    audit.append("send")
                    intent = json.loads((root / "request.json").read_bytes())
                    self.assertEqual(intent["preview"]["templates"], templates._asdict())
                    self.assertEqual(intent["request"], call.request._asdict())
                    self.assertEqual(call.point, (640, 655))
                    binding = entry.EntryApproval(**intent["approval"])
                    entry._verify_preview(intent, templates, binding, call.request)
                    with self.assertRaises(ValueError):
                        entry._verify_preview(intent, None, binding, call.request)
                    intent["preview"]["vetoes"][0] = True
                    with self.assertRaises(ValueError):
                        entry._verify_preview(intent, templates, binding, call.request)
                    sent.append(call)
                    if case == "after_call":
                        owner.cancel()
                    if case == "unpaired":
                        call = call._replace(request=call.request._replace(attempt="other"))
                    return entry.EntryReply(call, True)

                owner = entry.EntryObservation(
                    "offline", attempt=token, authority=authority, foreground=foreground,
                    in_scope=lambda s: s.requested_ns < s.returned_ns, approve=approve, live=live,
                    templates=templates if case != "mismatch" else templates._replace(versus=""),
                    enter=enter)
                raw = capture.raw_screenshot

                def capture_one(*args, **kw):
                    result = raw(*args, **kw)
                    audit.append("return")
                    return result

                allow = frozenset({templates}) if case != "untrusted_template" else entry._REVIEWED_TEMPLATES
                with patch.object(entry, "_REVIEWED_TEMPLATES", allow), patch.object(
                        host, "_CLAIM_ROOT", claim_sandbox()), patch.object(
                        entry, "raw_screenshot", capture_one), patch.object(capture, "_read_rgba", transfer), \
                        patch.object(capture.time, "perf_counter_ns", clock), patch.object(entry, "monotonic_ns", clock):
                    reason = (ValueError if case == "accepted" else
                              TimeoutError if case == "review_limit" else PermissionError)
                    with self.assertRaisesRegex(reason, "Missing gate" if case == "accepted" else "."):
                        owner.run(root)
                    with self.assertRaises(RuntimeError):
                        owner.run(root)
                self.assertEqual(len(reviews), 1)
                self.assertEqual(len(sent), int(case in ("accepted", "unpaired", "after_call")))
                self.assertEqual(len(reads), 1 + int(case == "accepted"))
                self.assertFalse((root / "seal.json").exists())
                self.assertTrue((root / "rejected.json").exists())
                if case in ("cost", "reward", "account", "unknown", "dots", "review_limit", "mismatch",
                            "restamped", "old_source", "same_seq", "untrusted_template"):
                    from dev_tools.tactical_archive.sequence import _MAGIC
                    self.assertEqual((root / "private/raw.partial").stat().st_size, len(_MAGIC))
                    self.assertFalse((root / "request.json").exists())
                    self.assertFalse(owner._frames)
                if sent:
                    reply = json.loads((root / "response.json").read_bytes())
                    self.assertEqual(reply["delivered"], case != "unpaired")
                if case == "accepted":
                    first = audit.index("return")
                    decision = audit[first + 1:audit.index("send")]
                    self.assertEqual((decision.count("external"), decision.count("foreground")), (1, 1))
                    record_action(("return_to_call", decision))
                    # Each physical transfer retains all three independent heavy checks.
                    self.assertEqual((audit[:first].count("external"), audit[:first].count("foreground")), (3, 3))
                    self.assertEqual((audit.count("external"), audit.count("foreground")), (7, 7))
                    self.assertTrue(next(row for row in owner.trace if row["phase"] == "dispatch")["accepted"])
                record_action((case, audit.count("external"), audit.count("foreground"),
                               audit.count("live"), len(reads), len(sent)))

    def test_entry_receipt_continuity(self):
        from dev_tools.tactical_archive.entry import _Opening

        preview = lineup()
        shifted = frame(hud.ARCHIVE_TITLE)
        for asset in (hud.ARCHIVE_ALLIES, hud.ARCHIVE_ENEMIES):
            x, y, _, _ = asset.data_buttons["global_cn"].area
            place(shifted, asset, (x + 2, y))
        origin = 600_000_000
        opening = _Opening()
        opening.accept(preview, 1, origin)
        opening.begin_loading(origin + 300_000_000)
        with self.assertRaises(ValueError):
            opening.begin_loading(origin + 300_000_001)
        with self.assertRaises(ValueError):
            opening.before_next(origin + 300_000_000)
        self.assertEqual(opening.accept(preview, origin + 981_835_800, origin + 1_488_291_200),
                         "repeated_matchup")
        opening.before_next(origin + 1_500_000_000)
        for delay in (1_500_000_001, 1_768_164_600):
            with self.assertRaises(TimeoutError):
                opening.before_next(origin + delay)
        with self.assertRaises(TimeoutError):
            opening.accept(shifted, origin + 1_768_164_600, origin + 2_350_164_600)
        fresh = _Opening()
        fresh.accept(preview, 1, origin)
        fresh.begin_loading(origin + 100_000_000)
        self.assertEqual(fresh.accept(shifted, origin + 200_000_000, origin + 1_500_000_000), "waiting")
        self.assertEqual(fresh.last_positive, origin)
        with self.assertRaises(TimeoutError):
            fresh.before_next(origin + 1_500_000_001)
        record_action(("loading", opening.last_positive, fresh.last_positive))

    def test_bound_entry_journal(self):
        # Durable ordering and negative paths only. Never substitute a gate.
        from dev_tools.tactical_archive import capture, entry, host
        from tasks.tactical_archive.engine import STAGE

        for case, calls, samples, reason in (
            ("reward", 0, 1, PermissionError), ("unknown", 0, 1, PermissionError),
            ("cost", 0, 1, PermissionError), ("account", 0, 1, PermissionError),
            ("private", 0, 1, PermissionError), ("unreviewed", 0, 1, PermissionError),
            ("wrong_frame", 0, 1, PermissionError),
            ("fee", 0, 1, PermissionError), ("revoked", 0, 1, PermissionError),
            ("unpaired", 1, 1, PermissionError), ("error", 1, 1, OSError),
            ("late", 1, 1, PermissionError), ("miss_gate", 1, 2, ValueError),
        ):
            with self.subTest(case=case):
                token = uuid4().hex
                root = claim_sandbox().parent / "entry_tests" / token
                root.parent.mkdir(parents=True, exist_ok=True)
                now, reads, sent = [100_000_000], [], []
                state = dict(attempt=token, authorized=True, private=True, exclusive=True, bound=True,
                             valid_until_ns=60_000_000_000)
                request, reply = root / "request.json", root / "response.json"
                reviews = []

                def clock():
                    now[0] += 1000
                    return now[0]

                def transfer(serial, deadline, counter, *, command_guard):
                    self.assertEqual(serial, "offline")
                    self.assertIs(counter, clock)
                    if reads:
                        self.assertTrue(json.loads(reply.read_bytes())["delivered"])
                        self.assertLess(json.loads(reply.read_bytes())["response_ns"], clock())
                    reads.append(clock())
                    now[0] += 200_000_000
                    return np.pad(lineup() if len(reads) == 1 else control(),
                                  ((0, 0), (0, 0), (0, 1))).tobytes()

                def approve(sample):
                    self.assertTrue(vision.verify_lineup(sample.image))
                    self.assertFalse(request.exists() or reply.exists())
                    reviews.append(sample.returned_ns)
                    proof = entry.EntryApproval(token, STAGE, sample.returned_ns, (123, 456),
                                                True, case != "fee", True, True)
                    if case in ("cost", "reward", "account", "unknown"):
                        return entry.PreviewChecks(proof, case == "cost", case == "reward",
                                                   case == "account", case == "unknown")
                    if case == "private":
                        state["private"] = False
                    if case == "unreviewed":
                        return proof
                    if case == "wrong_frame":
                        proof = proof._replace(source_ns=sample.returned_ns - 1)
                    return entry.PreviewChecks(proof, False, False, False, False)

                def foreground(serial):
                    if case == "revoked" and request.exists():
                        owner.cancel()
                    return serial == "offline"

                def enter(call):
                    stored = json.loads(request.read_bytes())
                    binding = entry.EntryApproval(**stored["approval"])
                    entry._verify_preview(stored, None, binding, call.request)
                    self.assertEqual(stored["request"], call.request._asdict())
                    self.assertEqual(stored["point"], [123, 456])
                    self.assertFalse(reply.exists())
                    sent.append(clock())
                    if case == "error":
                        raise OSError("offline")
                    if case == "late":
                        now[0] += 1_500_000_001
                    if case == "unpaired":
                        call = call._replace(point=call.point)
                    return entry.EntryReply(call, True)

                owner = entry.EntryObservation(
                    "offline", attempt=token, authority=state.copy, foreground=foreground,
                    in_scope=lambda s: s.requested_ns < s.returned_ns, approve=approve, enter=enter)
                with patch.object(host, "_CLAIM_ROOT", claim_sandbox()), patch.object(
                        capture, "_read_rgba", side_effect=transfer), patch.object(
                        capture.time, "perf_counter_ns", clock), patch.object(entry, "monotonic_ns", clock):
                    with self.assertRaises(reason):
                        owner.run(root)
                    with self.assertRaisesRegex(RuntimeError, "already used"):
                        owner.run(root)
                self.assertEqual((len(sent), len(reads)), (calls, samples))
                partial = (root / "private/raw.partial").stat().st_size
                record_action((case, partial, len(reviews), len(sent)))
                self.assertEqual(len(reviews), 1)
                denied = case in ("fee", "reward", "unknown", "private", "unreviewed", "cost", "account",
                                  "wrong_frame")
                if denied:
                    from dev_tools.tactical_archive.sequence import _MAGIC
                    self.assertEqual(partial, len(_MAGIC))
                self.assertEqual(request.exists(), not denied)
                self.assertEqual(reply.exists(), bool(calls))
                self.assertTrue((root / "rejected.json").exists())
                self.assertFalse((root / "seal.json").exists())
                self.assertFalse((root / "private/entry.e7frames").exists())
                if calls:
                    receipt = json.loads(reply.read_bytes())
                    self.assertLess(receipt["saved_ns"], receipt["started_ns"])
                    self.assertLess(receipt["started_ns"], sent[0])
                    self.assertLess(sent[0], receipt["ended_ns"])
                    self.assertLess(receipt["ended_ns"], receipt["response_ns"])
                    self.assertEqual(receipt["delivered"], case in ("late", "miss_gate"))
                    self.assertEqual(receipt["request_hash"], entry._digest(request))
                with self.assertRaisesRegex(ValueError, "rejected"):
                    entry.verify_entry(root, seal="none", attempt=token)
                record_action((case, calls, samples, reason.__name__))

    def test_entry_wait_requires_distinct_verified_lineup(self):
        """Detached approved components only. No gate or entry receipt is supplied."""
        from time import perf_counter_ns
        from dev_tools.tactical_archive.entry import _Opening

        original = lineup()
        shifted = frame(hud.ARCHIVE_TITLE)
        for asset in (hud.ARCHIVE_ALLIES, hud.ARCHIVE_ENEMIES):
            x, y, _, _ = asset.data_buttons["global_cn"].area
            place(shifted, asset, (x + 2, y))
        self.assertTrue(vision.verify_lineup(shifted))
        unrelated = original.copy()
        place(unrelated, hud.ARCHIVE_ALLIES, (300, 300))
        invalid = shifted.copy()
        invalid[618:672, 133:214] = 0
        transition = battle(hud.TURN_1)
        opening = _Opening()

        def check(image):
            start = perf_counter_ns()
            snapshot = image.copy()
            end = perf_counter_ns()
            result = opening.accept(snapshot, start, end)
            record_action((result, start, end, opening.last_positive))
            return result, end

        stage, first = check(original)
        self.assertEqual(stage, "matchup")
        for image in (original, unrelated):
            check(image)
            self.assertEqual(opening.last_positive, first)
        stage, second = check(shifted)
        self.assertEqual((stage, opening.last_positive), ("waiting", second))
        for image in (original, shifted):
            check(image)
            self.assertEqual(opening.last_positive, second)
        with self.assertRaisesRegex(ValueError, "Missing gate"):
            check(transition)
        self.assertIsNone(opening.ready)
        opening = _Opening()
        check(original)
        with self.assertRaisesRegex(ValueError, "Matchup changed"):
            check(invalid)

    def test_dual_rehearsal_isolates_diversion(self):
        report = replay(frames(lineup(), control(), control(), victory()),
                        mode="both", allow_auto=True, review=example(2))
        strict, clear = report["rehearsals"].values()
        self.assertEqual(strict["actions"], [])
        self.assertEqual([a["action"] for a in clear["actions"]], ["auto"])
        self.assertTrue(strict["offline"] and clear["offline"])
        self.assertEqual(report["steps"], [])

    def test_net_souls_with_missing_title_toggle_and_flashes(self):
        def gauge(image, total):
            image[693:695, 864:870] = 39
            image[701:704, 864:870] = 95
            for x in (517, 549):
                image[652:659, x:x + 20] = 90
            if total >= 10:
                image[636:680, 517:537] = [10, 170, 240]
            for i in range(10):
                x = 521 + round(36.35 * i)
                image[696:700, x:x + 16] = [40, 110, 210] if i < total % 10 else 40
            return image

        before = gauge(control(2, hud.ACTOR_PSYCHE, hud.BAR_TRANSCENDENT, hud.TURN_8), 13)
        after = gauge(battle(hud.ACTOR_PSYCHE, hud.TURN_8), 3)
        flash = after.copy()
        place(flash, hud.CAST_TORRENT, (97, 78))
        flash[636:680, 517:537] = 255
        for between in ([], [flash]):
            step, = replay(frames(before, *between, after, victory()))["steps"]
            self.assertIs(step["soulburn"], True)
            self.assertEqual(step["evidence"]["burn"]["basis"], "net_souls")
            self.assertIsNone(step["evidence"]["target_hit"])
            self.assertIsNone(step["evidence"]["gross_soul_cost"])
            delta = step["evidence"]["changes"][0]
            self.assertEqual((delta["before"], delta["after"], delta["net"]), (13, 3, -10))
            self.assertEqual(delta["after_ms"], 200 if between else 100)
            self.assertIsNone(step["target"])
        self.assertIsNone(replay(frames(before, flash))["steps"][0]["soulburn"])
        self.assertEqual(replay(frames(before, after, times=[0, 1501]))["steps"], [])
        # Non-contiguous cells or a second lit orb must not round to an exact loss.
        for x, y in [(521, 696), (549, 636)]:
            changed = after.copy()
            changed[y:y + 44, x:x + 20] = 40 if x == 521 else [10, 170, 240]
            self.assertEqual(replay(frames(before, changed))["steps"], [])

    def test_command_draft_review_and_rehearsal(self):
        files = {}
        sequence = [lineup(), control(), control(3), star(), victory()]

        def save(path, document):
            files[Path(path).name] = json.loads(json.dumps(document, allow_nan=False))

        with (
            patch.object(server, "lang", server.lang),
            patch.object(server, "server", server.server),
            patch("dev_tools.tactical_archive.replay.read_frames", side_effect=lambda _: frames(*sequence)),
            patch("dev_tools.tactical_archive.replay._write", side_effect=save),
            patch("dev_tools.tactical_archive.replay.cv2.setNumThreads"),
            patch.object(Path, "exists", return_value=False),
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(main(["clip.mp4", "--out", "report", "--draft", "review"]), 0)
            review = files["review"]
            self.assertFalse(review["reviewed"])
            self.assertIsNone(files["report"]["rehearsal"])
            args = ["clip.mp4", "--out", "rehearsal", "--job", "review"]
            with (
                patch.object(Path, "read_text", return_value=json.dumps(review)),
                self.assertRaises(SystemExit),
            ):
                main(args)
            review["reviewed"] = True
            review["steps"][0]["confirmed"] = list(FIELDS)
            row = review["steps"][0]
            self.assertEqual(row["unknown"], ["soulburn"])
            self.assertEqual(row["review_flags"], ["burn_unconfirmed"])
            self.assertIsNone(row["soulburn"])
            self.assertIs(row["evidence"]["burn"]["selected"], False)
            with (
                patch.object(Path, "read_text", return_value=json.dumps(review)),
                self.assertRaises(SystemExit) as refused,
            ):
                main(args)
            self.assertEqual(refused.exception.code, 2)
            self.assertNotIn("rehearsal", files)
            # An explicit operator input for this synthetic exercise. The
            # selection and the cast caption alone cannot supply this value.
            row["soulburn"] = False
            with patch.object(Path, "read_text", return_value=json.dumps(review)):
                self.assertEqual(main(args), 0)
            self.assertEqual(files["rehearsal"]["rehearsal"]["reason"], "matched")
            self.assertEqual(files["rehearsal"]["steps"], files["report"]["steps"])
            self.assertIsNone(files["rehearsal"]["steps"][0]["soulburn"])
            with patch.object(Path, "read_text", return_value=json.dumps(example(2))):
                self.assertEqual(main(args), 1)
            self.assertEqual(files["rehearsal"]["rehearsal"]["actions"], [])

    def test_missing_opening_and_changed_geometry_cannot_plan(self):
        for image in [control(3), control(turn=hud.TURN_2)]:
            result = replay(frames(lineup(), image), review=example(1))["rehearsal"]
            self.assertIn(result["reason"], ("missing_ready", "missing_opening"))
            self.assertEqual(result["actions"], [])
        padded = np.pad(control(3), ((34, 34), (32, 32), (0, 0)))
        report = replay(frames(lineup(), control(), padded), review=example(1))
        self.assertIn(report["rehearsal"]["reason"], ("invalid_frame", "layout_change"))
        self.assertEqual([a["action"] for a in report["rehearsal"]["actions"]], ["skill"])

    def test_both_examples_are_complete_and_only_differ_in_opening_order(self):
        a, b = [load_review(example(n))["steps"] for n in (1, 2)]
        self.assertEqual(
            [s["actor"] for s in a],
            ["tamarinne", "tamarinne", "eda", "psyche", "laia", "tamarinne", "psyche"],
        )
        self.assertEqual(b, a[2:4] + a[:2] + a[4:])
        self.assertEqual([s["skill"] for s in a], [3, 2, 3, 3, 2, 2, 2])
        self.assertEqual(
            [s["target"] for s in a],
            ["tamarinne", "psyche", "charlotte", "psyche", "psyche", "psyche", "charlotte"],
        )
        self.assertEqual([s["soulburn"] for s in a], [False] * 6 + [True])
        self.assertEqual([s["evidence"]["soulburn_plan"] for s in a], ["manual_notes"] * 6 + ["selected_on"])

    def test_review_requires_each_field_and_unknown_is_not_false(self):
        report = replay(frames(lineup(), control(), star(), victory()))
        self.assertIsNone(report["rehearsal"])
        self.assertFalse(report["executable"])
        self.assertEqual(report["steps"][0]["unknown"], ["soulburn", "target"])
        # Keep only the last pre-burn frame and the cast. Never copy a
        # negative from the earlier selection into an editable review job.
        selected = control(2, hud.ACTOR_PSYCHE, hud.BAR_TRANSCENDENT, hud.TURN_8)
        caption = battle(hud.ACTOR_PSYCHE, hud.TURN_8)
        place(caption, hud.CAST_TORRENT, (97, 78))
        dropped = replay(frames(selected, caption))
        self.assertEqual(dropped["steps"][0]["review_flags"], ["burn_unconfirmed"])
        self.assertIsNone(draft(dropped)["steps"][0]["soulburn"])

    def test_candidate_evidence_matches_video_including_all_review_flags(self):
        sequence = [lineup(), control(), control(3), star(), victory()]
        direct = analyze_frames(frames(*sequence), observer=vision.observe, profile=vision.DEFAULT_PROFILE)
        integrated = replay(frames(*sequence), review=example(1))
        self.assertEqual(direct["steps"], integrated["steps"])
        direct["steps"][0]["review_flags"].append("additional_review")
        original = deepcopy(direct["steps"])
        with patch("dev_tools.tactical_archive.replay.analyze_frames", return_value=direct):
            report = replay([])
        self.assertEqual(report["steps"], original)
        proposal = draft(report)
        for key in (*FIELDS, "unknown", "review_flags", "evidence"):
            self.assertEqual(proposal["steps"][0][key], original[0][key])
        proposal["steps"][0]["review_flags"].clear()
        proposal["steps"][0]["unknown"].clear()
        proposal["steps"][0]["evidence"]["burn"].clear()
        self.assertEqual(report["steps"], original)

    def test_required_mana_change_needs_independent_pixels(self):
        job = example(2)
        job["steps"] = job["steps"][1:2]
        base = battle(hud.ACTOR_PSYCHE, hud.TURN_1, hud.BAR_PSYCHE, hud.FULL_MAGIC)
        base[695:700, 408:468] = [41, 104, 185]
        ready, selected = base.copy(), base.copy()
        place(ready, hud.BADGE_1, (1065, 271))
        focus(ready, 1)
        place(selected, hud.BADGE_2, (66, 232))
        focus(selected, 3)
        caption = battle(hud.ACTOR_PSYCHE, hud.TURN_1)
        place(caption, hud.CAST_END, (97, 78))
        observed = caption.copy()
        place(observed, hud.EMPTY_MAGIC)
        observed[695:700, 408:468] = 30
        for image, expected in [(caption, "off_axis"), (observed, "matched")]:
            report = replay(frames(lineup(), ready, selected, image, victory()), review=job)
            self.assertEqual([a["action"] for a in report["rehearsal"]["actions"]], ["skill", "target"])
            self.assertEqual(report["rehearsal"]["reason"], expected)
        job["steps"][0]["require"] = ["unverified_effect"]
        with self.assertRaises(ValueError):
            replay(frames(lineup(), ready), review=job)

    def test_confirming_every_field_does_not_supply_a_missing_value(self):
        report = replay(frames(lineup(), control(), star(), victory()))
        with self.assertRaises(ValueError):
            load_review(report)
        review = draft(report)
        review["reviewed"] = True
        row = review["steps"][0]
        row["confirmed"] = list(FIELDS)
        for extra in ({}, {"target": "tamarinne"}, {"soulburn": 0}):
            row.update(extra)
            with self.assertRaises(ValueError):
                load_review(review)
        row["soulburn"] = False
        self.assertEqual(load_review(review)["steps"][0]["skill"], 3)
        row["confirmed"].pop()
        with self.assertRaises(ValueError):
            load_review(review)
        self.assertEqual(report["steps"][0]["unknown"], ["soulburn", "target"])

    def test_matchup_or_battle_id_cannot_be_supplied_by_plan(self):
        report = replay(frames(control(), control(3), star()), review=example(1))
        self.assertEqual(report["rehearsal"]["reason"], "missing_matchup")
        self.assertEqual(report["rehearsal"]["actions"], [])
        self.assertEqual(len(report["steps"]), 1)
        with self.assertRaises(ValueError):
            replay(frames(control()), review=example(1), matchup=control())
        changed = lineup()
        changed[618:672, 996:1074] = 0
        run = replay(frames(changed, control()), review=example(1))["rehearsal"]
        self.assertEqual(run["actions"], [])
        self.assertEqual(run["reason"], "wrong_matchup")

    def test_transform_caption_duplicate_counter_and_early_victory(self):
        counter = battle(hud.ACTOR_DORIS, hud.CAST_LIGHT)
        idol = control(actor=hud.ACTOR_TAMARINNE, bar=hud.BAR_IDOL, turn=hud.TURN_2)
        sequence = frames(
            lineup(), control(), control(), control(3), star(), star(), counter, idol, victory(), control()
        )
        report = replay(sequence, review=example(1))
        run = report["rehearsal"]
        self.assertEqual(len(report["frames"]), 9)
        self.assertEqual(report["frames"][2]["duplicate_of"], 1)
        self.assertEqual(report["frames"][6]["event"], "counter")
        self.assertEqual(report["frames"][7]["detail"]["effects"], {"idol": True})
        self.assertEqual([a["point"] for a in run["actions"]], [(1220, 662), (304, 468), (1121, 662)])
        self.assertEqual((run["outcome"], run["reason"], run["completed"]), ("victory", "off_axis", 1))
        self.assertEqual(len(report["steps"]), 1)
        step = report["steps"][0]
        self.assertEqual(step["target"], "tamarinne")
        options = report["frames"][step["evidence"]["fields"]["target"]]["detail"]["targets"]
        self.assertEqual(options, {"tamarinne": [304, 468]})
        self.assertEqual(report["steps"][0]["t_ms"], 400)

    def test_dropped_selection_is_a_candidate_not_a_target_request(self):
        report = replay(frames(control(), star(), victory()), review=example(1), matchup=lineup())
        run = report["rehearsal"]
        self.assertEqual((run["reason"], run["completed"]), ("missing_selection", 0))
        self.assertEqual([a["action"] for a in run["actions"]], ["skill"])
        self.assertEqual(report["result"]["event"], "victory")
        self.assertIsNone(report["steps"][0]["target"])

    def test_opening_mismatch_modes_never_select_a_skill(self):
        for mode, allowed, names in [("strict", False, []), ("clear", False, []), ("clear", True, ["auto"])]:
            report = replay(
                frames(lineup(), control(), control(), victory()),
                review=example(2),
                mode=mode,
                allow_auto=allowed,
            )
            run = report["rehearsal"]
            self.assertEqual([a["action"] for a in run["actions"]], names)
            self.assertEqual(run["first_deviation"]["step"], 1)
            self.assertEqual(run["first_deviation"]["t_ms"], 100)
            self.assertNotIn("auto", [r["state"] for r in run["history"]])

    def test_reversal_gap_cut_corrupt_and_unknown_stop_pending_input(self):
        for t, change, reason in [
            (80, {}, "time_reversal"),
            (1800, {}, "time_gap"),
            (200, {"cut": True}, "cut"),
            (200, {"corrupt": True}, "invalid_frame"),
            (200, {"image": np.zeros((720, 1280, 3), np.uint8)}, "end_while_selected"),
        ]:
            sequence = list(frames(lineup(), control(), control(3), times=[0, 100, t]))
            sequence[-1].update(change)
            run = replay(sequence, review=example(1))["rehearsal"]
            self.assertEqual(run["reason"], reason)
            self.assertEqual([a["action"] for a in run["actions"]], ["skill"])

    def test_sustained_static_frames_are_not_missing_input(self):
        sequence = frames(
            lineup(),
            control(),
            control(),
            control(),
            control(3),
            star(),
            times=[0, 400, 1400, 2400, 3400, 4400],
        )
        run = replay(sequence, review=example(1))["rehearsal"]
        self.assertEqual([a["action"] for a in run["actions"]], ["skill", "target"])
        self.assertEqual(run["reason"], "end_while_effects")

    def test_unknown_duplicates_at_wait_boundary_and_eof(self):
        blank = frame()
        clock = ControlledClock()
        for mode, end, reason in [
            ("strict", 59999, "missing_matchup"),
            ("clear", 60000, "timeout"),
            ("strict", 60001, "timeout"),
        ]:
            times = [*range(0, 60000, 1500), 59999]
            if end != times[-1]:
                times.append(end)
            with (
                patch("tasks.tactical_archive.engine.monotonic", lambda: clock.now),
                patch.object(vision, "observe", wraps=vision.observe) as observer,
            ):
                report = replay(
                    frames(*([blank] * len(times)), times=times),
                    review=example(1),
                    mode=mode,
                    allow_auto=mode == "clear",
                    crop=(0, 0, 1280, 720),
                )
            run = report["rehearsal"]
            self.assertEqual(observer.call_count, 1)
            self.assertEqual((run["reason"], run["actions"], run["confirmations"]), (reason, [], []))
            self.assertEqual(run["history"][-1]["t_ms"], end)
            self.assertEqual(report["frames"][-1]["duplicate_of"], 0)

    def test_duplicate_timeout_keeps_parsing_fresh_evidence(self):
        times = list(range(0, 62500, 1300))
        images = [frame()] * len(times) + [lineup(), control(), control(3), star(), victory()]
        times.extend(range(62500, 63000, 100))
        report = replay(
            frames(*images, times=times),
            review=example(2),
            mode="clear",
            allow_auto=True,
            crop=(0, 0, 1280, 720),
        )
        run = report["rehearsal"]
        self.assertEqual((run["reason"], run["history"][-1]["t_ms"]), ("timeout", 61100))
        self.assertEqual((run["actions"], run["confirmations"], run["first_deviation"]), ([], [], None))
        self.assertEqual((len(report["frames"]), report["result"]["event"]), (len(times), "victory"))
        direct = analyze_frames(
            frames(*images, times=times),
            observer=vision.observe,
            profile=vision.DEFAULT_PROFILE,
            crop=(0, 0, 1280, 720),
        )
        self.assertEqual(report["steps"], direct["steps"])
        self.assertEqual([step["t_ms"] for step in report["steps"]], [62800])

    def test_static_matchup_and_pending_control_do_not_refresh_wait(self):
        times = list(range(0, 60001, 1500))
        for image, matchup, expected in [(lineup(), None, []), (control(), lineup(), ["skill"])]:
            run = replay(
                frames(*([image] * len(times)), times=times),
                review=example(1),
                matchup=matchup,
                crop=(0, 0, 1280, 720),
            )["rehearsal"]
            self.assertEqual((run["reason"], run["history"][-1]["t_ms"]), ("timeout", 60000))
            self.assertEqual([a["action"] for a in run["actions"]], expected)
            self.assertEqual(run["confirmations"], [])

    def test_fresh_victory_on_duplicate_deadline_has_priority(self):
        times = list(range(0, 60001, 1500))
        images = [control()] * (len(times) - 1) + [victory()]
        clock = ControlledClock()
        with patch("tasks.tactical_archive.engine.monotonic", lambda: clock.now):
            run = replay(
                frames(*images, times=times),
                review=example(1),
                matchup=lineup(),
                crop=(0, 0, 1280, 720),
            )["rehearsal"]
        self.assertEqual((run["outcome"], run["history"][-1]["t_ms"]), ("victory", 60000))
        self.assertEqual([a["action"] for a in run["actions"]], ["skill"])

    def test_duplicate_wall_deadline_and_source_faults(self):
        clock = ControlledClock()
        blank = frame()

        def stalled():
            yield {"image": blank, "t_ms": 0}
            clock.advance(59)
            yield {"image": blank, "t_ms": 1}
            clock.advance(1)
            yield {"image": blank, "t_ms": 2}
            yield {"image": blank, "t_ms": 3000}

        with patch("tasks.tactical_archive.engine.monotonic", lambda: clock.now):
            run = replay(stalled(), review=example(1))["rehearsal"]
        self.assertEqual((run["reason"], run["history"][-1]["t_ms"]), ("timeout", 2))
        for times, reason in [
            ([0] * 32 + [1], "missing_matchup"),
            ([0] * 33, "stale_stream"),
            ([0, 33, 32], "time_reversal"),
            ([0, 33, 1534], "time_gap"),
        ]:
            run = replay(frames(*([blank] * len(times)), times=times), review=example(1))["rehearsal"]
            self.assertEqual((run["reason"], run["actions"]), (reason, []))

    def test_long_blank_cannot_resume_pending_control_or_cast(self):
        # Each 500 ms interval is within budget. The whole blank is not.
        for gap, requests in [(1, []), (2, ["skill"]), (3, ["skill", "target"])]:
            images = [lineup(), control(), control(3), star(), victory()]
            images[gap:gap] = [frame()] * 4
            sequence = frames(*images, times=[i * 500 for i in range(len(images))])
            report = replay(sequence, review=example(1))
            run = report["rehearsal"]
            self.assertEqual(run["reason"], "control_gap")
            self.assertEqual(run["confirmations"], [])
            self.assertEqual([a["action"] for a in run["actions"]], requests)
            self.assertEqual(report["result"]["event"], "victory")
            for step in report["steps"]:
                self.assertGreaterEqual(step["evidence"]["manual"], gap + 4)
            if gap == 3:
                self.assertEqual(report["steps"], [])
        # A brief flash can be followed by a fresh same-turn selection.
        short = frames(lineup(), control(), frame(), control(3), star(), victory())
        run = replay(short, review=example(1))["rehearsal"]
        self.assertEqual(len(run["confirmations"]), 1)
        self.assertEqual([a["action"] for a in run["actions"]], ["skill", "target"])

    def assert_halted(self, report, reason, accepted, actions=()):
        run = report["rehearsal"]
        self.assertTrue(run["offline"])
        self.assertEqual((run["outcome"], run["reason"]), ("stopped", reason))
        self.assertEqual((run["completed"], run["confirmations"]), (0, []))
        self.assertEqual([(a["action"], a["t_ms"]) for a in run["actions"]], list(actions))
        history = run["history"]
        self.assertEqual({row["attempt"] for row in history}, {1})
        self.assertEqual([row["t_ms"] for row in history if row["state"] == "finished"], [accepted])
        self.assertEqual(history[-1]["state"], "finished")

    def test_matchup_unknown_first_rejected_frame_and_last_accepted_time(self):
        blank, changed = frame(), frame()
        changed[0, 0] = 1
        opening = [(3450, lineup()), (3483, blank), (4947, changed)]
        tail = [
            (6000, blank),
            (6616, battle()),
            (7800, battle()),
            (8381, control()),
            (8414, control(3)),
            (8447, star()),
            (8480, victory()),
        ]
        for mode in ("strict", "clear"):
            # The history records the previous accepted timestamp. Replay
            # prefixes separately to locate the first rejected input.
            for prefix, stop, repeat in [
                (opening, (4980, blank), False),
                (opening + [(4950, blank)], (4951, blank), True),
            ]:
                with self.subTest(mode=mode, first_rejected=stop[0]):
                    accepted = prefix[-1][0]
                    before = timed_replay(mode, prefix)
                    self.assert_halted(before, "end_while_ready", accepted)
                    self.assertEqual(before["matchup"], {"source": "video", "t_ms": 3450})
                    self.assertTrue(before["frames"][0]["detail"]["lineup_verified"])
                    self.assertTrue(all(row["phase"] == "unknown" for row in before["frames"][1:]))
                    stopped = timed_replay(mode, prefix + [stop])
                    self.assert_halted(stopped, "control_gap", accepted)
                    self.assertEqual("duplicate_of" in stopped["frames"][-1], repeat)
                    full = timed_replay(mode, prefix + [stop] + tail)
                    self.assertEqual(full["rehearsal"], stopped["rehearsal"])
                    self.assertEqual([step["t_ms"] for step in full["steps"]], [8447])
                    self.assertEqual(full["result"]["event"], "victory")

            # 74 synthetic unknowns after a trusted matchup. Preserve the
            # observed rejection pair, not a reconstruction of the full clip.
            unknowns = [(t, blank) for t in range(3483, 4947, 33)]
            unknowns.append((4947, changed))
            unknowns.extend((4980 + 33 * i, blank) for i in range(28))
            self.assertEqual(len(unknowns), 74)
            report = timed_replay(mode, [(3450, lineup())] + unknowns + tail[1:])
            self.assertTrue(all(row["phase"] == "unknown" for row in report["frames"][1:75]))
            self.assertEqual(report["frames"][75]["phase"], "transition")
            self.assertEqual(report["frames"][77]["event"], "ready")
            self.assert_halted(report, "control_gap", 4947)
            self.assertEqual(report["result"]["event"], "victory")
            # Seeing the same roster again cannot establish continuity.
            again = timed_replay(mode, opening + [(4980, blank), (5540, lineup())] + tail)
            self.assertTrue(again["frames"][4]["detail"]["lineup_verified"])
            self.assert_halted(again, "control_gap", 4947)
            self.assertEqual(again["result"]["event"], "victory")

    def test_unknown_before_matchup_and_fresh_control_at_exact_limit(self):
        job = example(2)
        job["steps"] = job["steps"][:1]
        ready, selected, cast = eda_turn(hud.TURN_1)
        blank = frame()
        opening = [(0, blank), (1300, blank), (2600, blank), (3450, lineup())]
        tail = [(4980, selected), (5010, cast), (5040, victory())]
        # Reject the first late ready frame, even if the recording then
        # contains a valid selection and cast. A gap in the source takes
        # precedence over a continuously observed loss of control.
        for mode in ("strict", "clear"):
            for prefix, reason, accepted in [
                (opening, "time_gap", 3450),
                (opening + [(3483, blank), (4947, blank)], "control_gap", 4947),
            ]:
                with self.subTest(mode=mode, gap=reason):
                    report = timed_replay(mode, prefix + [(4950, ready)] + tail, review=job)
                    run = report["rehearsal"]
                    self.assertEqual(
                        (run["outcome"], run["reason"], run["completed"]), ("victory", "matched", 1)
                    )
                    self.assertEqual(
                        [(a["action"], a["t_ms"]) for a in run["actions"]],
                        [("skill", 4950), ("target", 4980)],
                    )
                    self.assertEqual([r["t_ms"] for r in run["confirmations"]], [5010])
                    self.assertEqual([step["t_ms"] for step in report["steps"]], [5010])

                    late = prefix + [(4951, ready)]
                    first = timed_replay(mode, late, review=job)
                    self.assertEqual(first["frames"][-1]["event"], "ready")
                    self.assert_halted(first, reason, accepted)
                    full = timed_replay(mode, late + tail, review=job)
                    self.assertEqual(full["rehearsal"], first["rehearsal"])
                    self.assertEqual([step["t_ms"] for step in full["steps"]], [5010])
                    self.assertEqual(full["result"]["event"], "victory")

    def test_active_gap_prior_stop_and_standalone_tail(self):
        tail = [(242978, battle()), (243011, control(3)), (243044, star()), (243077, victory())]
        active = [(176600, lineup()), (176779, control())]
        halted = [(175249, lineup()), (175282, frame()), (176746, frame()), (176779, frame())]
        for mode in ("strict", "clear"):
            standalone = timed_replay(mode, [(t - 242978, image) for t, image in tail])
            self.assert_halted(standalone, "missing_matchup", None)
            self.assertIsNone(standalone["matchup"])
            self.assertEqual(standalone["frames"][0]["phase"], "transition")
            self.assertEqual(standalone["result"]["event"], "victory")
            for prefix, reason, accepted, actions in [
                (active, "time_gap", 176779, [("skill", 176779)]),
                (halted, "control_gap", 176746, []),
            ]:
                with self.subTest(mode=mode, reason=reason):
                    report = timed_replay(mode, prefix + tail)
                    self.assert_halted(report, reason, accepted, actions)
                    gaps = [g["t_ms"] for g in report["gaps"] if g["reason"] == "time_gap"]
                    self.assertEqual(gaps, [242978])
                    self.assertEqual(report["result"]["event"], "victory")
                    self.assertEqual(len(report["frames"]), len(prefix) + len(tail))

    def test_selection_expires_before_gap_and_two_later_titles(self):
        selected = battle(hud.ACTOR_PSYCHE, hud.TURN_8, hud.BAR_BURNING, hud.BURN_CANCEL)
        place(selected, hud.BADGE_1, (1065, 271))
        caption = battle(hud.ACTOR_PSYCHE, hud.TURN_8)
        place(caption, hud.CAST_TORRENT, (97, 78))
        transition = battle()
        changed = transition.copy()
        changed[0, 0] = 1
        # Local excerpt, no matchup. Preserve the last selection and
        # the observation at +1468 ms, with no large inter-frame gap.
        prefix = [(144412, selected), (144446, transition), (145880, changed)]
        expired = prefix + [(145913, transition)]
        bridge = [(t, transition) for t in range(147000, 176779, 1400)]
        tail = [
            (176779, transition),
            (242978, transition),
            (244300, transition),
            (245500, transition),
            (246144, caption),
            (246711, transition),
            (247615, caption),
            (247700, battle(hud.ARCHIVE_VICTORY, hud.ARCHIVE_RETURN, hud.TURN_8)),
        ]
        for mode in ("strict", "clear"):
            for samples, end in [(prefix, "end"), (expired, "control_gap")]:
                report = timed_replay(mode, samples)
                misses = [g for g in report["gaps"] if g["reason"] == "missing_cast"]
                self.assertEqual([(g["t_ms"], g["ended_by"]) for g in misses], [(144412, end)])
                self.assert_halted(report, "missing_matchup", None)
            # Direct title and first title after a transition. Test each
            # endpoint with a fresh window. Neither excerpt has a matchup.
            for window, reason in [(prefix[:1], "time_gap"), (prefix, "control_gap")]:
                with self.subTest(mode=mode, gap=reason):
                    on_time = timed_replay(mode, window + [(145912, caption)])
                    self.assert_halted(on_time, "missing_matchup", None)
                    self.assertEqual([(s["turn"], s["t_ms"]) for s in on_time["steps"]], [(8, 145912)])
                    self.assertFalse(on_time["steps"][0]["executable"])
                    late = timed_replay(mode, window + [(145913, caption)])
                    self.assert_halted(late, "missing_matchup", None)
                    self.assertEqual(late["frames"][-1]["event"], "cast")
                    self.assertEqual(late["steps"], [])
                    self.assertEqual(
                        [(g["t_ms"], g["ended_by"]) for g in late["gaps"] if g["reason"] == "missing_cast"],
                        [(144412, reason)],
                    )
                    self.assertEqual(
                        [g["t_ms"] for g in late["gaps"] if g["reason"] == "missing_manual"], [145913]
                    )
            report = timed_replay(mode, expired + bridge + tail)
            self.assert_halted(report, "missing_matchup", None)
            self.assertEqual(report["steps"], [])
            self.assertEqual(report["result"]["event"], "victory")
            self.assertEqual(
                [
                    (g["reason"], g["t_ms"], g.get("ended_by"))
                    for g in report["gaps"]
                    if g["reason"] in ("missing_cast", "time_gap", "missing_manual")
                ],
                [
                    ("missing_cast", 144412, "control_gap"),
                    ("time_gap", 242978, None),
                    ("missing_manual", 246144, None),
                    ("missing_manual", 247615, None),
                ],
            )

    def test_rounded_media_timestamp_and_wall_wait_are_independent(self):
        first = lineup()
        different = first.copy()
        different[0, 0] = 1
        for second in (different, first):
            # Replace only the external decoder. Keep the production
            # timestamp conversion and use the actual review entry point.
            packets = []
            for pts, image in ((0, first), (613557, second)):
                packet = Mock(pts=pts, time_base=Fraction(1, 1000000), is_corrupt=False)
                packet.to_ndarray.return_value = image
                packets.append(packet)
            with patch("dev_tools.tactical_archive.media.av.open") as opened:
                container = opened.return_value.__enter__.return_value
                container.streams.video = [object()]
                container.decode.return_value = packets
                decoded = list(decode(io.BytesIO()))
            samples = [(row["t_ms"], row["image"]) for row in decoded]
            self.assertEqual([t for t, _ in samples], [0, 614])
            for mode in ("strict", "clear"):
                # Fresh clocks, no earlier sample at the limit in the overrun case.
                for wall, reason in [(59999, "end_while_ready"), (60000, "timeout"), (60001, "timeout")]:
                    with self.subTest(mode=mode, wall=wall, repeat=second is first):
                        report = timed_replay(mode, samples, wall_ms={614: wall})
                        self.assertEqual("duplicate_of" in report["frames"][1], second is first)
                        self.assert_halted(report, reason, 614)
                        full = samples + [(650, control()), (700, victory())]
                        continued = timed_replay(mode, full, wall_ms={614: wall})
                        self.assertEqual(continued["result"]["event"], "victory")
                        if reason == "timeout":
                            self.assertEqual(continued["rehearsal"], report["rehearsal"])
                        else:
                            run = continued["rehearsal"]
                            self.assertEqual(run["outcome"], "victory")
                            self.assertEqual(
                                [(a["action"], a["t_ms"]) for a in run["actions"]], [("skill", 650)]
                            )

    def test_global_wall_deadline_despite_regular_progress(self):
        # Synthetic timing exercise only. Each 50 s interval advances the
        # state, keeping the 60 s wait inactive until the global deadline.
        job = example(2)
        job["steps"] = [deepcopy(job["steps"][0]) for _ in range(4)]
        samples = [(0, lineup())]
        for turn in (hud.TURN_1, hud.TURN_2, hud.TURN_3, hud.TURN_4):
            for image in eda_turn(turn):
                samples.append((len(samples) * 100, image))
        samples.append((1300, battle(hud.ARCHIVE_VICTORY, hud.ARCHIVE_RETURN, hud.TURN_4)))
        wall = {t: t * 500 for t, _ in samples[:-2]}
        for mode in ("strict", "clear"):
            for limit, result, reason, completed, last in [
                (599999, "victory", "matched", 4, 1300),
                (600000, "stopped", "timeout", 3, 1200),
                (600001, "stopped", "timeout", 3, 1200),
            ]:
                with self.subTest(mode=mode, limit=limit):
                    report = timed_replay(mode, samples, review=job, wall_ms={**wall, 1200: limit})
                    run = report["rehearsal"]
                    self.assertEqual((run["outcome"], run["reason"]), (result, reason))
                    self.assertEqual((run["completed"], len(run["confirmations"])), (completed, completed))
                    self.assertEqual(run["history"][-1]["t_ms"], last)
                    self.assertEqual(
                        [(a["action"], a["t_ms"]) for a in run["actions"]],
                        [
                            ("skill", 100),
                            ("target", 200),
                            ("skill", 400),
                            ("target", 500),
                            ("skill", 700),
                            ("target", 800),
                            ("skill", 1000),
                            ("target", 1100),
                        ],
                    )
                    self.assertEqual(
                        [r["t_ms"] for r in run["confirmations"]], [300, 600, 900, 1200][:completed]
                    )
                    self.assertEqual([r["t_ms"] for r in run["history"] if r["state"] == "finished"], [last])
                    self.assertEqual(len(report["steps"]), 4)
                    self.assertEqual(report["result"]["event"], "victory")

    def test_wrong_opening_reversal_and_verified_result_at_deadline(self):
        ready = control()
        samples = [(0, lineup()), (100, ready), (133, ready), (166, victory())]
        for mode in ("strict", "clear"):
            report = timed_replay(mode, samples, review=example(2), wall_ms={166: 60000})
            run = report["rehearsal"]
            self.assertEqual(run["first_deviation"]["reason"], "actor_or_form")
            self.assertEqual(run["first_deviation"]["t_ms"], 100)
            self.assertEqual(report["result"]["event"], "victory")
            if mode == "strict":
                self.assert_halted(report, "budget_exhausted", 100)
            else:
                self.assertEqual((run["outcome"], run["reason"]), ("victory", "off_axis"))
                self.assertEqual([(a["action"], a["t_ms"]) for a in run["actions"]], [("auto", 100)])
                self.assertEqual([r["state"] for r in run["history"]], ["ready", "auto_sent", "finished"])
            reversed_time = samples[:3] + [(132, control(3)), (200, star()), (233, victory())]
            report = timed_replay(mode, reversed_time)
            self.assert_halted(report, "time_reversal", 133, [("skill", 100)])
            self.assertEqual(report["result"]["event"], "victory")
            # With no prior stop, a fresh verified victory beats the wait.
            run = timed_replay(mode, samples, wall_ms={166: 60000})["rehearsal"]
            self.assertEqual((run["outcome"], run["reason"]), ("victory", "off_axis"))
            self.assertEqual([a["action"] for a in run["actions"]], ["skill"])
            self.assertEqual(run["confirmations"], [])

    def test_retry_wait_requires_new_evidence_and_preserves_first_stop(self):
        # The pixel adapter does not verify defeat/retry. Exercise the
        # production engine separately with explicit synthetic evidence.
        job = load_review(example(1))
        result = {
            "stage": job["stage"],
            "lineup": job["lineup"],
            "battle_id": "single",
            "phase": "result",
            "event": "defeat",
            "evidence": {"result_confirmed": True},
            "eligible": True,
            "same_stage": True,
            "free": True,
            "retry_entry": "retry",
        }
        for mode in ("strict", "clear"):
            for verified, expired in [(False, False), (True, False), (True, True)]:
                clock = ControlledClock(start=0)
                with patch("tasks.tactical_archive.engine.monotonic", lambda clock=clock: clock.now):
                    # Local call recorder only. Check delivery as well as the
                    # request ledger, including the first possible retry.
                    dispatch = Mock(return_value=True)
                    run = Engine(
                        job,
                        battle_id="single",
                        mode=mode,
                        max_attempts=2,
                        armed=True,
                        guard=Mock(return_value=True),
                        dispatch=dispatch,
                    )
                    run.feed(dict(result, t_ms=0, free=verified))
                    if verified:
                        dispatch.assert_called_once_with(run.actions[0])
                        self.assertEqual((run.actions[0]["action"], run.actions[0]["t_ms"]), ("retry", 0))
                        self.assertIsNone(run.outcome)
                    else:
                        dispatch.assert_not_called()
                        self.assertEqual((run.outcome, run.reason), ("stopped", "retry_not_verified"))
                    run.feed(dict(result, t_ms=33))
                    self.assertEqual(dispatch.call_count, int(verified))
                    clock.advance(60)
                    if expired:
                        run.advance_time(66)
                        self.assertEqual((run.outcome, run.reason), ("stopped", "timeout"))
                    run.feed(dict(result, t_ms=99, event="victory"))
                    if not verified:
                        expected = ("stopped", "retry_not_verified", 0)
                    elif expired:
                        expected = ("stopped", "timeout", 66)
                    else:
                        expected = ("victory", "off_axis", 99)
                    self.assertEqual((run.outcome, run.reason, run.history[-1]["t_ms"]), expected)
                    self.assertEqual(
                        [r["t_ms"] for r in run.history if r["state"] == "finished"], [expected[2]]
                    )
                    history = deepcopy(run.history)
                    run.feed(dict(result, t_ms=132, retry_entry="confirm"))
                    run.feed(dict(result, t_ms=165))
                    run.advance_time(600000)
                    run.stop("late_stop")
                    self.assertEqual((run.outcome, run.reason, run.history), (*expected[:2], history))
                    self.assertEqual((run.attempt, run.completed, run.confirmations), (1, 0, []))
                    self.assertEqual(
                        [(a["action"], a["t_ms"]) for a in run.actions], [("retry", 0)] if verified else []
                    )
                    self.assertEqual([call.args[0] for call in dispatch.call_args_list], run.actions)

    def test_armed_requires_guard_on_each_frame_and_never_enables_unverified_controls(self):
        job = load_review(example(1))
        dispatch = Mock(side_effect=lambda a: record_action(a) is not None)
        with self.assertRaises(ValueError):
            TacticalArchive(job, armed=True, dispatch=dispatch)
        with self.assertRaises(ValueError):
            TacticalArchive(job, armed=True, allow_auto=True, guard=Mock(), dispatch=dispatch)
        session = TacticalArchive(
            job, armed=True, guard=lambda obs, a: a["point"] == (1220, 662), dispatch=dispatch
        )
        for item in frames(lineup(), control(), control(3), star()):
            session.feed(**item)
        self.assertEqual(session.finish()["reason"], "guard_denied")
        self.assertEqual(dispatch.call_count, 1)
        self.assertEqual(dispatch.call_args.args[0]["point"], (1220, 662))
        session = TacticalArchive(deepcopy(job), dispatch=dispatch)
        session.feed(lineup(), t_ms=0)
        session.feed(control(), t_ms=100)
        self.assertTrue(session.finish()["offline"])
        self.assertEqual(dispatch.call_count, 1)

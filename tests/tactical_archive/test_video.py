"""In-memory recordings and injected observations; no device or account data."""

import io
import json
import unittest
from contextlib import redirect_stdout
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

import av
import cv2
import numpy as np

from dev_tools.tactical_archive.__main__ import main
from dev_tools.tactical_archive.media import decode, local_path, normalize, read_frames
from dev_tools.tactical_archive.video import analyze_frames


def _picture(code):
    return np.full((180, 320, 3), (code, 102, 53), np.uint8)


def _movie(sequence):
    """Encode a real VFR clip with black bars and a non-zero presentation origin."""
    data = io.BytesIO()
    with av.open(data, 'w', format='matroska') as container:
        stream = container.add_stream('ffv1', rate=1000)
        stream.thread_count = 1
        stream.width, stream.height, stream.pix_fmt = 352, 224, 'bgr0'
        for t_ms, code in sequence:
            image = np.pad(_picture(code), ((22, 22), (16, 16), (0, 0)))
            frame = av.VideoFrame.from_ndarray(image, format='rgb24')
            frame.time_base = Fraction(1, 1000)
            frame.pts = t_ms
            container.mux(stream.encode(frame))
        container.mux(stream.encode())
    data.seek(0)
    return data


def _event(event, actor='eda', **fields):
    phase = {'ready': 'manual', 'selected': 'manual', 'victory': 'result', 'defeat': 'result'}
    return dict(phase=phase.get(event, 'transition'), event=event, actor=actor, **fields)


def _replay(*observations, times=None, cuts=()):
    frames = ({'t_ms': times[i] if times else i * 100, 'image': _picture(i), 'cut': i in cuts}
              for i in range(len(observations)))

    def observe(image, *, profile, t_ms):
        return observations[int(image[0, 0, 0])]

    return analyze_frames(frames, observer=observe, profile={})


class VideoTests(unittest.TestCase):
    def test_net_burn_conflicts_and_actor_boundaries(self):
        fields = dict(actor="psyche", form="transcendent", skill=2, turn=8)
        hud = dict(current="psyche", bar_absent=True)
        off = _event("selected", **fields, resource={"souls": 12}, evidence=hud,
                     available={2: True}, soulburn=False)
        on = dict(off, soulburn=True)
        cast = _event("cast", **fields, resource={"souls": 2}, evidence=hud)
        for bad in (dict(cast, soulburn=False), dict(cast, resource={"souls": 3}),
                    dict(cast, resource={"souls": 12})):
            step, = _replay(off, on, bad, cast)["steps"]
            self.assertIsNone(step["soulburn"])
            self.assertEqual(step["evidence"]["burn"]["basis"], "conflict")
        for interrupt in (_event("counter"), dict(off, turn=9), dict(off, actor="laia"),
                          dict(off, phase="auto"), dict(off, skill=1)):
            self.assertFalse(any(s["soulburn"] for s in _replay(off, interrupt, cast)["steps"]))
        step, = _replay(off, dict(cast, evidence={"current": "psyche"}))["steps"]
        self.assertIsNone(step["soulburn"])
        self.assertEqual(_replay(off, cast, cuts=[1])["steps"], [])

    def test_padded_dim_frame_and_real_layout_change(self):
        image = np.full((720, 1280, 3), 100, np.uint8)
        dark = image.copy()
        dark[:3] = 5
        dark[:, -13:] = 5
        sequence = [np.pad(frame, ((16, 16), (16, 16), (0, 0))) for frame in (image, dark)]
        sequence.append(np.pad(image, ((0, 32), (32, 0), (0, 0))))
        frames = ({'image': frame, 't_ms': i} for i, frame in enumerate(sequence))
        report = analyze_frames(frames, observer=lambda *a, **k: {}, profile={})
        self.assertEqual([r['bounds'] for r in report['frames']],
                         [[16, 16, 1296, 736], [16, 16, 1296, 736], [32, 0, 1312, 720]])
        self.assertEqual([g['frame'] for g in report['gaps'] if g['reason'] == 'layout_change'], [2])

    def test_dimmed_skill_banner_keeps_native_coordinates(self):
        image = np.full((720, 1280, 3), 65, np.uint8)
        image[-5:] = 5
        frame, box = normalize(image)
        self.assertEqual(box, [0, 0, 1280, 720])
        np.testing.assert_array_equal(frame, image)
        image[20:700, 40:1240] = 5
        image[:20] = 0
        image[700:] = 0
        image[:, :40] = 0
        image[:, 1240:] = 0
        image[36:684, 64:1216] = 65
        self.assertEqual(normalize(image)[1], [64, 36, 1216, 684])

    def test_vfr_bounds_rgb_and_frame_refs(self):
        seen = []
        profile = {'stage': 'test'}
        sequence = [(213, 1), (245, 1), (311, 2), (321, 3), (427, 4), (488, 5), (605, 6), (668, 7)]
        observations = {
            1: _event('ready', form='base', turn=1),
            2: _event('selected', skill=3, soulburn=False, soulburn_available=False),
            3: _event('selected', target='charlotte'),
            4: _event('cast', skill=3), 5: _event('cast', skill=3), 6: _event('victory'),
        }

        def observe(image, *, profile, t_ms):
            self.assertEqual(profile['stage'], 'test')
            self.assertEqual(image.shape, (720, 1280, 3))
            self.assertEqual(tuple(image[-1, -1, 1:]), (102, 53))
            seen.append(t_ms)
            return dict(observations[int(image[0, 0, 0])], t_ms=t_ms)

        report = analyze_frames(decode(_movie(sequence)), observer=observe, profile=profile)
        self.assertEqual(seen, [213, 311, 321, 427, 488, 605])
        self.assertEqual([r['pts'] for r in report['frames']], [213, 245, 311, 321, 427, 488, 605])
        self.assertEqual(report['frames'][0]['time_base'], '1/1000')
        self.assertEqual(report['frames'][1]['duplicate_of'], 0)
        self.assertEqual(report['frames'][0]['bounds'], [16, 22, 336, 202])
        self.assertEqual(report['gaps'], [])
        step, = report['steps']
        self.assertFalse(step['executable'])
        self.assertFalse(report['executable'])
        self.assertEqual((step['t_ms'], step['actor'], step['form'], step['skill'], step['target']),
                         (427, 'eda', 'base', 3, 'charlotte'))
        self.assertIs(step['soulburn'], False)
        self.assertEqual(step['evidence']['fields']['soulburn'], 2)
        self.assertEqual(step['evidence']['fields']['target'], 3)
        self.assertEqual(step['evidence']['cast'], 4)
        self.assertEqual(report['result']['event'], 'victory')

    def test_off_selection_is_not_final_without_confirmation(self):
        for actor, form, skill in [('psyche', 'transcendent', 2), ('eda', 'base', 3)]:
            for prompt in (True, None):
                with self.subTest(actor=actor, prompt=prompt):
                    identity = {'actor': actor, 'form': form, 'skill': skill, 'turn': 8}
                    off = _event('selected', **identity, soulburn=False, soulburn_available=prompt)
                    banner = _event('cast', **identity)
                    report = _replay(off, banner, banner, times=[7411, 7643, 7786])
                    step, = report['steps']
                    self.assertEqual(step['t_ms'], 7643)
                    self.assertIsNone(step['soulburn'])
                    self.assertEqual(step['unknown'], ['soulburn', 'target'])
                    self.assertEqual(step['review_flags'], ['burn_unconfirmed'])
                    self.assertNotIn('soulburn', step['evidence']['fields'])
                    burn = step['evidence']['burn']
                    self.assertEqual(burn['basis'], 'unconfirmed')
                    self.assertIs(burn['selected'], False)
                    self.assertEqual(burn['selection_frame'], 0)
                    self.assertIs(burn.get('available'), prompt)
                    self.assertIs(report['frames'][0].get('soulburn_available'), prompt)
                    if prompt:
                        self.assertEqual(burn['availability_frame'], 0)

    def test_confirmation_keeps_earlier_opportunity_and_independent_target(self):
        report = _replay(
            _event('selected', skill=3, soulburn_available=True, soulburn=False),
            _event('selected', skill=3, soulburn=True),
            _event('selected', target='charlotte'),
            _event('cast', skill=3), _event('cast', skill=3),
        )
        step, = report['steps']
        self.assertIsNone(step['soulburn'])
        self.assertEqual(step['review_flags'], ['burn_unconfirmed'])
        self.assertEqual(step['evidence']['fields']['target'], 2)
        self.assertNotIn('soulburn', step['evidence']['fields'])
        self.assertEqual(step['evidence']['burn'], {
            'available': True, 'availability_frame': 0,
            'selected': True, 'selection_frame': 1, 'basis': 'unconfirmed',
        })

    def test_direct_cast_burn_overrides_selection_and_updates_unknowns(self):
        off = _event('selected', skill=3, soulburn_available=True, soulburn=False)
        for value in (False, True):
            for delay in (0, 1):
                with self.subTest(value=value, delay=delay):
                    banner = _event('cast', skill=3, soulburn=value)
                    rows = [_event('cast', skill=3)] * delay
                    report = _replay(off, *rows, banner, banner)
                    step, = report['steps']
                    self.assertIs(step['soulburn'], value)
                    self.assertEqual(step['unknown'], ['form', 'target'])
                    self.assertEqual(step['review_flags'], [])
                    self.assertEqual(step['t_ms'], 100)
                    self.assertEqual(step['evidence']['fields']['soulburn'], delay + 1)
                    self.assertEqual(step['evidence']['burn']['basis'], 'cast')
                    self.assertEqual(step['evidence']['burn']['cast_frame'], delay + 1)

    def test_contradictory_banner_readings_cannot_confirm(self):
        report = _replay(
            _event('selected', skill=3, soulburn=True),
            _event('cast', skill=3, soulburn=False),
            _event('cast', skill=3, soulburn=True),
            _event('cast', skill=3, soulburn=False),
        )
        step, = report['steps']
        self.assertIsNone(step['soulburn'])
        self.assertIn('soulburn', step['unknown'])
        self.assertNotIn('soulburn', step['evidence']['fields'])
        self.assertEqual(step['evidence']['burn']['conflict_frame'], 2)

    def test_burn_evidence_does_not_survive_window_changes(self):
        selected = _event('selected', skill=3, turn=1, soulburn_available=True, soulburn=True)
        for change, actor, turn, skill in (
            ([_event('selected', skill=2)], 'eda', 1, 2),
            ([_event('ready')], 'eda', 1, 3),
            ([_event('counter'), _event('ready')], 'eda', 1, 3),
            ([_event('selected', 'laia', skill=2)], 'laia', 1, 2),
            ([_event('selected', turn=2, skill=3)], 'eda', 2, 3),
        ):
            with self.subTest(change=change):
                step, = _replay(selected, *change, _event('cast', actor, skill=skill, turn=turn))['steps']
                self.assertIsNone(step['soulburn'])
                self.assertEqual(step['evidence']['burn'], {'basis': 'unknown'})
                self.assertNotIn('soulburn', step['evidence']['fields'])
        self.assertEqual(_replay(selected, _event('counter'), _event('cast', skill=3))['steps'], [])

    def test_reliable_negative_requires_same_selection_or_cast(self):
        off = _event('selected', skill=3, soulburn=False, soulburn_available=False)
        cast = _event('cast', skill=3)
        step, = _replay(off, cast)['steps']
        self.assertIs(step['soulburn'], False)
        self.assertEqual(step['evidence']['burn']['basis'], 'unavailable')
        step, = _replay(off, _event('selected', skill=3, soulburn=False), cast)['steps']
        self.assertIsNone(step['soulburn'])
        step, = _replay(off, _event('selected', skill=3, soulburn_available=True), cast)['steps']
        self.assertIsNone(step['soulburn'])
        self.assertIs(step['evidence']['burn']['available'], True)
        with self.assertRaises(ValueError):
            _replay(_event('selected', skill=3, soulburn_available=0))

    def test_unconfirmed_burn_is_rejected_even_when_review_boxes_are_checked(self):
        from dev_tools.tactical_archive.replay import draft, replay
        from dev_tools.tactical_archive.video import FIELDS

        report = _replay(
            _event('selected', form='base', skill=3, target='charlotte', soulburn=False, soulburn_available=True),
            _event('cast', skill=3),
        )
        self.assertEqual(report['steps'][0]['unknown'], ['soulburn'])
        review = draft(report)
        self.assertIsNone(review['steps'][0]['soulburn'])
        review['reviewed'] = True
        review['steps'][0]['confirmed'] = list(FIELDS)
        with self.assertRaisesRegex(ValueError, 'Unverified skill, burn or target'):
            replay([], review=review)

    def test_seven_actions_two_orders_with_counter_and_interpolation(self):
        # Structured simulations of the two historical orders, not vision accuracy tests.
        for actors, turns, skills in (
            ('tamarinne tamarinne eda psyche laia tamarinne psyche', [1, 2, 3, 4, 5, 8, 9], [3, 2, 3, 3, 2, 2, 2]),
            ('eda psyche tamarinne tamarinne laia tamarinne psyche', [1, 2, 3, 4, 5, 7, 8], [3, 3, 3, 2, 2, 2, 2]),
        ):
            rows = []
            for actor, turn, skill in zip(actors.split(), turns, skills):
                rows.extend([_event('ready', actor, turn=turn), _event('selected', actor, skill=skill),
                             {}, _event('cast', actor, skill=skill), _event('cast', actor, skill=skill)])
                if turn == 5:
                    rows.extend([_event('counter', 'psyche'), _event('counter', 'psyche')])
            report = _replay(*rows, _event('victory', turn=turns[-1]))
            self.assertEqual([s['actor'] for s in report['steps']], actors.split())
            self.assertEqual([s['turn'] for s in report['steps']], turns)
            self.assertEqual([s['skill'] for s in report['steps']], skills)
            self.assertEqual([s['t_ms'] for s in report['steps']], [300, 800, 1300, 1800, 2300, 3000, 3500])
            self.assertEqual(report['result']['turn'], turns[-1])
            self.assertEqual(report['gaps'], [])

    def test_cast_required_burn_target_and_cancellation(self):
        report = _replay(
            _event('ready', 'psyche', form='transcendent'),
            _event('selected', 'psyche', skill=2, soulburn=False),
            _event('selected', 'psyche', soulburn=True),
            _event('selected', 'psyche', target='charlotte'),
            _event('cast', 'psyche', skill=2),
            _event('selected', skill=2, target='psyche', soulburn=True),
            _event('ready', skill=2, target='psyche', soulburn=True),
            _event('cast', skill=3), _event('selected', 'laia', skill=2),
            _event('defeat'), _event('cast', 'laia', skill=2),
        )
        a, b = report['steps']
        self.assertEqual((a['form'], a['target'], a['soulburn']), ('transcendent', 'charlotte', None))
        self.assertEqual(a['evidence']['burn']['selection_frame'], 2)
        self.assertIsNone(b['target'])
        self.assertIsNone(b['soulburn'])
        self.assertEqual([g['reason'] for g in report['gaps']], ['selection_cleared', 'missing_cast'])
        self.assertEqual(report['result']['event'], 'defeat')

    def test_cut_gap_and_reversal_separate_selections(self):
        for times, cuts, reason in (
            ([0, 1550], (), 'time_gap'), ([90, 80], (), 'time_reversal'), ([0, 40], (1,), 'cut'),
        ):
            report = _replay(_event('selected', skill=3), _event('cast', skill=3), times=times, cuts=cuts)
            self.assertEqual(report['steps'], [])
            self.assertEqual([g['reason'] for g in report['gaps']],
                             ['missing_cast', reason, 'missing_manual', 'missing_result'])
        report = _replay(_event('ready'), {}, {}, _event('cast'), times=[0, 600, 1200, 1800])
        self.assertEqual(report['steps'], [])
        self.assertIn('control_gap', [g.get('ended_by') for g in report['gaps']])

    def test_repeated_turn_and_uncontrolled_frames(self):
        report = _replay(
            _event('subtitle', skill=2), _event('counter'), _event('cast', skill=1),
            {'phase': 'auto', 'event': 'cast', 'actor': 'eda', 'skill': 3},
            _event('ready', turn=1), _event('selected', skill=3), _event('cast', turn=1),
            _event('ready', turn=1), _event('cast', skill=3, turn=1), _event('victory'),
        )
        step, = report['steps']
        self.assertEqual((step['skill'], step['turn'], step['t_ms']), (3, 1, 600))
        self.assertEqual(report['frames'][0]['confidence'], 'low')
        self.assertTrue(report['frames'][7]['repeat_turn'])

    def test_actor_and_slot_conflicts(self):
        report = _replay(
            _event('selected', skill=2), _event('cast', 'laia', skill=2),
            _event('selected', skill=2, target='psyche', soulburn=True),
            _event('cast', skill=3), _event('victory'),
        )
        step, = report['steps']
        self.assertEqual(step['skill'], 3)
        self.assertIsNone(step['target'])
        self.assertIsNone(step['soulburn'])
        self.assertEqual([g['reason'] for g in report['gaps']], ['cast_mismatch', 'missing_cast', 'selection_mismatch'])

    def test_manifest_cli_with_separate_hints(self):
        manifest = {'frames': [{'file': f'{i}.png', 't_ms': time} for i, time in enumerate([4, 188, 312])]}
        observations = [{**_event('selected', soulburn=False, soulburn_available=True), 't_ms': 4},
                        {**_event('cast'), 't_ms': 188},
                        {**_event('defeat'), 't_ms': 312}]

        def load(path):
            image = _picture(int(path.stem))
            return cv2.imencode('.png', image[:, :, ::-1])[1].tobytes()

        output = io.StringIO()
        with patch.object(Path, 'read_text', side_effect=[json.dumps(observations), json.dumps(manifest)]), \
                patch.object(Path, 'read_bytes', load), redirect_stdout(output):
            main(['frames.json', '--observations', 'events.json', '--preview-hints'])
        report = json.loads(output.getvalue())
        self.assertEqual(report['observer'], 'recorded')
        self.assertEqual(report['preview']['confidence'], 'low')
        self.assertEqual(report['result']['event'], 'defeat')
        step, = report['steps']
        self.assertIsNone(step['skill'])
        self.assertIsNone(step['soulburn'])
        self.assertIn('soulburn', step['unknown'])
        self.assertEqual(step['review_flags'], ['burn_unconfirmed'])
        self.assertIs(step['evidence']['burn']['available'], True)
        self.assertNotIn('frames.json', output.getvalue())

    def test_invalid_input_and_review_boundaries(self):
        for name in ('https://host/video', '//host/folder/video', r'\\host\folder\video'):
            with self.assertRaises(ValueError):
                local_path(name)
        manifest = '{"frames":[{"file":"../private.png","t_ms":0}]}'
        with patch.object(Path, 'read_text', return_value=manifest), self.assertRaises(ValueError):
            list(read_frames('frames.json'))
        with self.assertRaises(ValueError):
            _replay(_event('cast', t_ms=90))
        with self.assertRaises(ValueError):
            _replay(_event('selected', soulburn=0))
        with self.assertRaises(ValueError):
            _replay()
        image = np.full((220, 320, 3), 101, np.uint8)
        self.assertEqual(normalize(image), (None, None))
        self.assertEqual(normalize(image, (0, 20, 320, 200))[0].shape, (720, 1280, 3))
        with self.assertRaises(ValueError):
            normalize(image, (1, 20, 321, 200))
        report = analyze_frames([{'t_ms': 12, 'image': image}], observer=None, profile={})
        self.assertEqual(report['steps'], [])
        self.assertEqual(report['gaps'][0]['reason'], 'invalid_frame')

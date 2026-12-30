"""Review-only action candidates from local battle footage, never executable jobs."""

import cv2
import numpy as np

from tasks.tactical_archive.changes import Changes

from .media import normalize, read_frames

FIELDS = ('actor', 'form', 'skill', 'soulburn', 'target')


def preview_hints():
    """Historical public preview notes, approximate times on a separate video clock."""
    return {
        'source': 'BV1HLCHz9EFR', 'cid': '44374559663', 'confidence': 'low',
        'clock': 'preview', 'uncertainty_ms': 5000,
        'hints': [
            {'t_ms': 35000, 'actor': 'eda', 'skill': 3},
            {'t_ms': 40000, 'actor': 'psyche', 'skill': 3},
            {'t_ms': 70000, 'actor': 'psyche', 'soulburn': True},
            {'t_ms': 80000, 'event': 'victory'},
        ],
    }


def _observed(row, obs):
    if obs.get('t_ms', row['t_ms']) != row['t_ms']:
        raise ValueError('观察时标与源帧不一致')
    for field in (*FIELDS, 'turn', 'soulburn_available'):
        value = obs.get(field)
        if value is None:
            continue
        if field in ('soulburn', 'soulburn_available'):
            if type(value) is not bool:
                raise ValueError('烧魂只接受布尔值或未知')
        elif field in ('turn', 'skill'):
            if type(value) is not int or value < 0 or (field == 'skill' and value not in (1, 2, 3)):
                raise ValueError('无效的回合或技能编号')
        elif not isinstance(value, str) or not value.strip():
            raise ValueError('角色、形态和目标应使用标识符')
        row[field] = value
    row.update(phase=obs.get('phase', 'unknown'), event=obs.get('event', 'unknown'))
    if 'change' in obs:
        row['change'] = obs['change']
    evidence = obs.get('evidence', {})
    if evidence.get('current') == obs.get('actor') and obs.get('actor'):
        if row['phase'] == 'manual' and row['event'] in ('ready', 'selected') and evidence.get('focus'):
            row['bar'] = 'visible'
        if row['event'] == 'cast' and evidence.get('bar_absent') is True:
            row['bar'] = 'dismissed'


def _burn_evidence(choice):
    """Keep button state separate from what can be attributed to the cast."""
    state = choice.get('soulburn')
    capability = choice.get('soulburn_available')
    burn = {'basis': 'unknown'}
    if capability:
        burn.update(available=capability['soulburn_available'], availability_frame=capability['frame'])
    if state:
        burn.update(selected=state['soulburn'], selection_frame=state['frame'])
    # An off toggle can be the frame immediately before tapping burn. Even
    # adjacent timestamps and repeated cast titles cannot exclude that tap.
    # A missing prompt is not a negative capability observation. Require
    # an explicit denial on the very same off frame, or direct cast evidence.
    if state and not state['soulburn'] and state is capability and state['soulburn_available'] is False:
        burn['basis'] = 'unavailable'
    elif state or burn.get('available'):
        burn['basis'] = 'unconfirmed'
    return burn


def _selection_changed(choice, row):
    return any(k in row and k in choice and choice[k][k] != row[k] for k in ('skill', 'form'))


def _cast_burn(step, row):
    """Later banner frames may supply a direct reading, never another action."""
    evidence = step['evidence']
    burn = evidence['burn']
    change = row.get('change', {})
    if change:
        evidence.setdefault('changes', []).append(dict(change, frame=row['frame']))
    if burn['basis'] == 'conflict':
        return
    if change.get('conflict') or (change.get('meter') == 'souls' and (
            change.get('confirmed') and burn.get('available') is False
            or burn['basis'] == 'net_souls' and not change.get('confirmed'))):
        burn.update(basis='conflict', conflict_frame=row['frame'])
        step['soulburn'] = None
        evidence['fields'].pop('soulburn', None)
        return
    if 'soulburn' not in row:
        return
    if burn['basis'] in ('cast', 'net_souls'):
        if row['soulburn'] != step['soulburn']:
            burn.update(basis='conflict', conflict_frame=row['frame'])
            step['soulburn'] = None
            evidence['fields'].pop('soulburn')
        return
    step['soulburn'] = row['soulburn']
    evidence['fields']['soulburn'] = row['frame']
    basis = 'net_souls' if change.get('meter') == 'souls' else 'cast'
    burn.update(basis=basis, cast_frame=row['frame'])


class _Timeline:
    """A manual window can authorize at most one candidate, never an input."""

    def __init__(self):
        self.report = {'kind': 'tactical_archive_candidates', 'executable': False,
                       'frames': [], 'steps': [], 'gaps': [], 'result': None}
        self.manual = None
        self.selected = None
        self.choice = {}
        self.last_control = None
        self.turn = None
        self.cast = None
        self.last_event = None
        self.last_turn = None
        self.changes = Changes()

    def gap(self, reason, row, **extra):
        self.report['gaps'].append({'reason': reason, 'frame': row['frame'], 't_ms': row['t_ms'], **extra})

    def reset(self, reason):
        self.changes = Changes()
        if self.manual:
            row = self.selected or self.manual
            self.gap('missing_cast', row, ended_by=reason, manual=self.manual['frame'])
        self.manual = self.selected = self.cast = self.turn = self.last_event = None
        self.choice.clear()
        if reason in ('cut', 'time_reversal', 'time_gap', 'layout_change'):
            self.last_turn = None

    def consume(self, row):
        event, phase = row['event'], row['phase']
        if phase == 'result' or event in ('victory', 'defeat'):
            self.reset('result')
            self.report['result'] = row
            return
        if phase == 'auto' or event == 'counter':
            self.reset('counter' if event == 'counter' else 'auto')
            return
        if event in ('subtitle', 'hint'):
            row['confidence'] = 'low'
            return
        if 'turn' in row and self.last_turn is not None and row['turn'] < self.last_turn:
            self.gap('turn_reversal', row)
            self.reset('cut')
        if event == 'cast' and phase in ('transition', 'manual'):
            self._cast(row)
        elif phase == 'manual' and event in ('ready', 'selected'):
            self._manual(row)
        self.last_event = event

    def _manual(self, row):
        # Only an identified, controllable actor opens a window. A manual
        # ready frame describes availability, not a selected skill or target.
        if not row.get('actor'):
            self.reset('unknown_actor')
            self.gap('unknown_actor', row)
            return
        if 'turn' in row and self.last_turn == row['turn']:
            row['repeat_turn'] = True
            return
        if self.manual and (row['actor'] != self.manual['actor']
                            or ('turn' in row and self.turn is not None and self.turn != row['turn'])):
            self.reset('manual_changed')
        self.cast = None
        self.last_control = row
        if self.manual is None:
            self.manual = row
        self.turn = row.get('turn', self.turn)
        if row['event'] == 'selected':
            # Selection can span multiple frames. Burning and tapping a target
            # may be visible at different times. A new slot invalidates both.
            if _selection_changed(self.choice, row):
                self.choice.clear()
            for field in (*FIELDS, 'soulburn_available'):
                if field in row:
                    self.choice[field] = row
            self.selected = row
        elif self.selected:
            # A return to ready may be cancellation. Do not transfer its
            # previous burn/target to a later cast, even by the same actor.
            self.gap('selection_cleared', self.selected)
            self.selected = None
            self.choice.clear()

    def _cast(self, row):
        # Repeated banner frames cannot open another action. Preserve a
        # missing-manual gap when a clip begins during a cast or after a cut.
        if not self.manual:
            if self.cast and all(
                k not in row or self.cast.get(k) in (None, row[k]) for k in ('turn', 'actor', 'form', 'skill')
            ):
                if self.last_event == 'cast' or 'change' in row:
                    for key in FIELDS:
                        if key != 'soulburn' and key in row and self.cast[key] is None:
                            self.cast[key] = row[key]
                            self.cast['evidence']['fields'][key] = row['frame']
                    _cast_burn(self.cast, row)
                return
            if self.last_event != 'cast' or self.cast:
                self.gap('missing_manual', row)
            self.cast = None
            return

        manual, selected = self.manual, self.selected
        if row.get('actor') not in (None, manual['actor']) or (
            'turn' in row and self.turn is not None and self.turn != row['turn']
        ):
            self.gap('cast_mismatch', row, manual=manual['frame'])
            self.reset('cast_mismatch')
            return

        # Cast evidence wins over a prior selection. A different skill
        # invalidates all selection-specific fields; an absent value is
        # unknown, never proof of a negative or a default target.
        refs = {'manual': manual['frame'], 'cast': row['frame']}
        values = dict.fromkeys(FIELDS)
        origins = {}
        for key in ('actor', 'form'):
            if key in manual:
                values[key], origins[key] = manual[key], manual['frame']
        if selected:
            refs['selected'] = selected['frame']
            if _selection_changed(self.choice, row):
                self.gap('selection_mismatch', row, selected=selected['frame'])
                self.choice.clear()
        burn = _burn_evidence(self.choice)
        for key in FIELDS:
            if key == 'soulburn':
                if burn['basis'] == 'unavailable':
                    values[key], origins[key] = burn['selected'], burn['selection_frame']
                continue
            if key in self.choice:
                source = self.choice[key]
                values[key], origins[key] = source[key], source['frame']
            if key in row:
                values[key], origins[key] = row[key], row['frame']
        evidence = {**refs, 'fields': origins, 'burn': burn, 'cast_actor_visible': 'actor' in row,
                    'target_hit': None, 'gross_soul_cost': None,
                    'cast_skill_visible': 'skill' in row and not row.get('change', {}).get('inferred')}
        source = selected or manual
        if (source.get('bar') == 'visible' and row.get('bar') == 'dismissed'
                and source.get('turn') is not None and source.get('turn') == row.get('turn')
                and source.get('form') == row.get('form') and row['t_ms'] > source['t_ms']
                and (not selected or selected.get('skill') == row.get('skill'))):
            evidence['skill_state'] = {
                'before': source['frame'], 'after': row['frame'], 'from': source['event'],
                'to': row['bar'], 'before_ms': source['t_ms'], 'after_ms': row['t_ms'],
            }
        self.last_turn = row.get('turn', self.turn)
        self.cast = {
            **values, 't_ms': row['t_ms'], 'turn': self.last_turn, 'evidence': evidence,
            'executable': False,
        }
        _cast_burn(self.cast, row)
        self.report['steps'].append(self.cast)
        self.manual = self.selected = self.turn = None
        self.choice.clear()


def over_interval(current, previous, limit_ms):
    """Preserve the submillisecond part of host intervals when available."""
    return (current['t_ms'] - previous['t_ms'] > limit_ms or (
        'return_ns' in current and 'return_ns' in previous
        and current['return_ns'] - previous['return_ns'] > limit_ms * 1_000_000
    ))


def analyze_frames(frames, *, observer, profile, max_gap_ms=1500, crop=None, on_observation=None):
    """Analyze ordered {t_ms, image, cut?} records. Frame references are zero-based.

    A discontinuity starts a fresh manual window. Missing or unreadable input
    is never replaced by synthetic time or inferred actions. The first result
    ends the clip, so trailing account screens are not passed to the observer.
    """
    if type(max_gap_ms) is not int or max_gap_ms <= 0:
        raise ValueError('最大间隔应为正整数毫秒')
    timeline = _Timeline()
    previous = thumbnail = None
    previous_image = None
    source_shape = None
    for index, frame in enumerate(frames):
        time = frame['t_ms']
        if type(time) is not int or type(frame.get('cut', False)) is not bool:
            raise ValueError('帧时标应为整数毫秒，剪辑标记应为布尔值')
        row = {'frame': index, 't_ms': time, 'phase': 'unknown', 'event': 'unknown'}
        if 'request_ns' in frame:
            row.update(request_ns=frame['request_ns'], return_ns=frame['return_ns'])
        if 'pts' in frame:
            row.update(pts=frame['pts'], time_base=frame['time_base'])
        timeline.report['frames'].append(row)
        image, box = (None, None)
        if frame.get('image') is not None and not frame.get('corrupt'):
            prior = None
            if (previous and not frame.get('cut') and source_shape == frame['image'].shape
                    and 0 <= time - previous['t_ms'] <= max_gap_ms):
                prior = previous.get('bounds')
            source_shape = frame['image'].shape
            image, box = normalize(frame['image'], crop, previous=prior)
            if box:
                row['bounds'] = box

        reason = None
        if frame.get('cut'):
            reason = 'cut'
        elif previous:
            delta = time - previous['t_ms']
            if delta < 0:
                reason = 'time_reversal'
            elif over_interval(row, previous, max_gap_ms):
                reason = 'time_gap'
            elif previous.get('bounds') != box:
                reason = 'layout_change'
            elif delta > 500:
                timeline.gap('sparse', row, interval_ms=delta)

        if reason:
            timeline.reset(reason)
            timeline.gap(reason, row, previous=index - 1 if index else None)
            previous_image = thumbnail = None
        if timeline.manual and over_interval(row, timeline.last_control, max_gap_ms):
            timeline.gap('control_gap', row, previous=timeline.last_control['frame'],
                         interval_ms=time - timeline.last_control['t_ms'])
            timeline.reset('control_gap')
        if image is None:
            timeline.reset('invalid_frame')
            timeline.gap('invalid_frame', row)
        elif previous_image is not None and np.array_equal(previous_image, image):
            row['duplicate_of'] = previous.get('duplicate_of', index - 1)
            row.update(phase=previous['phase'], event=previous['event'])
            if timeline.manual and row['phase'] == 'manual' and row['event'] in ('ready', 'selected'):
                timeline.last_control = row
        else:
            thumb = cv2.resize(image, (32, 18), interpolation=cv2.INTER_AREA)
            if thumbnail is not None and np.mean(cv2.absdiff(thumb, thumbnail)) > 85:
                # Flashes are common during skill animations. Preserve a review
                # flag rather than claiming an edit based only on pixel change.
                timeline.gap('possible_cut', row, previous=index - 1)
            thumbnail = thumb
            obs = observer(image, profile=profile, t_ms=time)
            if obs.get('cut') is True:
                timeline.reset('cut')
                timeline.gap('cut', row)
            obs = timeline.changes.observe(obs, time)
            _observed(row, obs)
            if on_observation is not None:
                on_observation(obs)
            timeline.consume(row)
        if timeline.report['result']:
            break
        previous = row
        previous_image = image
    if not timeline.report['frames']:
        raise ValueError('未读取到视频帧')
    timeline.reset('end')
    if not timeline.report['result']:
        timeline.gap('missing_result', previous)
    # Finalize only after processing any additional frames of the same cast.
    for step in timeline.report['steps']:
        step['unknown'] = [field for field in FIELDS if step[field] is None]
        pending = step['evidence']['burn']['basis'] in ('unconfirmed', 'conflict')
        step['review_flags'] = ['burn_unconfirmed'] if pending else []
    return timeline.report


def analyze(source, **kwargs):
    """Analyze a local recording or a JSON frame manifest."""
    frames = read_frames(source)
    try:
        return analyze_frames(frames, **kwargs)
    finally:
        frames.close()

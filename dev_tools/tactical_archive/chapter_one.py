"""Tier 3, chapter 1. Play from the verified matchup, never a timer-based tap list."""

import json
from pathlib import Path

from tasks.tactical_archive import vision
from tasks.tactical_archive.changes import Changes
from tasks.tactical_archive.engine import Engine

from .replay import load_review


def rotations():
    folder = Path(__file__).with_name('examples')
    return [load_review(json.loads((folder / f'round{i}.json').read_bytes())) for i in (1, 2)]


class _Rotation(Engine):
    """Only reorder opening actions; never turn a later finisher into an opener."""

    def __init__(self, job, **kwargs):
        super().__init__(job, **kwargs)
        # Engine owns a validated private copy. Reflect the actual order in
        # target review without changing either plan for the next attempt.
        self.job = dict(job, steps=self._steps)

    def _manual(self, f):
        if (self.state == 'ready' and f['event'] == 'ready' and f['turn'] > self._turn
                and self.completed < 5 and f['form'] == 'base'):
            # Let the mana gauge decide when Psyche can transform. Laia must
            # reset an already used idol S2 or the second S2 stays on cooldown.
            for i in range(self.completed, 5):
                step = self._steps[i]
                if f['actor'] == 'laia' and step['actor'] == 'tamarinne':
                    break
                if step['actor'] == f['actor'] and step['form'] == f['form']:
                    if i != self.completed and f['available'].get(step['skill']):
                        count = 2 if f['actor'] == 'tamarinne' else 1
                        for offset in range(count):
                            self._steps.insert(self.completed + offset, self._steps.pop(i + offset))
                    break
        return super()._manual(f)


class ChapterOne:
    """One attempt. The caller owns entry, session checks, input and restarts."""

    def __init__(self, matchup, jobs, tap, *, read_turn=None):
        if not vision.verify_lineup(matchup):
            raise ValueError('Expected Psyche vs Charlotte, tier 3 chapter 1')
        self.jobs = jobs
        self.tap = tap
        self.profile = dict(vision.DEFAULT_PROFILE, battle_id='chapter-one')
        self.changes = Changes()
        self.engine = None
        self.job = {}
        self.position = None
        self.last_turn = 0
        self.burn_targets = None
        self.extra_actors = set()
        self.read_turn = read_turn
        self.outcome = self.reason = None
        self.waiting = 'opening'

    def _dispatch(self, action):
        kind = action['action']
        if kind == 'skill':
            point = self.profile['skills'][action['skill'] - 1]
        elif kind == 'soulburn':
            point = self.profile['burn']
        else:
            point = action['point']
        return self.tap(kind, tuple(point))

    def _guard(self, obs, action):
        if obs['phase'] != 'manual' or not vision.matches_full_bar(obs):
            return False
        if action['action'] == 'skill':
            return obs['event'] == 'ready' and obs['turn'] > self.last_turn
        if obs['event'] != 'selected' or obs['turn'] != self.last_turn:
            return False
        if action['action'] == 'soulburn':
            self.burn_targets = set(obs['targets'])
            return True
        return (action['action'] == 'target' and tuple(action['point']) == self.position
                and (not action['soulburn'] or self.burn_targets == obs['targets'].keys()))

    def _retry(self, reason):
        self.outcome, self.reason = 'retry', reason

    def feed(self, image, t_ms):
        """Only the current frame can authorize input. Unknown frames consume wait time."""
        if self.outcome:
            return
        obs = vision.observe(image, profile=self.profile, t_ms=t_ms)
        if (self.read_turn and self.last_turn >= 8 and obs['turn'] is None
                and (obs['phase'] in ('manual', 'result') or obs['event'] == 'cast')):
            obs['turn'] = self.read_turn(image)
        self._step(image, obs)
        return obs

    def _step(self, image, obs):
        turn, event = obs['turn'], obs['event']
        manual = obs['phase'] == 'manual' and turn and vision.matches_full_bar(obs)
        if not self.engine:
            if not manual or event != 'ready':
                return
            self.job = next((j for j in self.jobs if all(
                j['steps'][0][key] == obs[key] for key in ('actor', 'form'))), {})
            if turn != 1 or not self.job:
                return self._retry('off_axis_opening')
            self.engine = _Rotation(self.job, battle_id=self.profile['battle_id'], armed=True,
                                    guard=self._guard, dispatch=self._dispatch)
            self.job = self.engine.job
        run = self.engine
        obs = self.changes.observe(obs, obs['t_ms'])
        self.waiting = run.state
        actor = obs['evidence'].get('current')
        if (run.state == 'ready' and run.completed == 6 and actor in ('eda', 'laia')
                and actor not in self.extra_actors and turn and turn > self.last_turn):
            point = vision.late_basic(image, obs)
            if point:
                if self.tap(actor + '_basic', point) is not True:
                    raise RuntimeError('Unconfirmed basic attack')
                self.extra_actors.add(actor)
                self.last_turn = turn
                return
        if obs['phase'] == 'manual':
            if not manual or turn < self.last_turn:
                return
            if turn > self.last_turn and run.state in ('selected', 'burn', 'cast'):
                return self._retry('unconfirmed_action')
            if run.state == 'effects' and event == 'ready' and turn > self.last_turn:
                if (run.confirmations[-1]['caption'] != 'CAST_STAR'
                        or (obs['actor'], obs['form']) != ('tamarinne', 'idol')):
                    return self._retry('unconfirmed_effect')
                obs.update(effects_turn=self.last_turn, effects={'idol': True})
            if run.state in ('selected', 'burn') and event == 'selected':
                step = self.job['steps'][run.completed]
                if any(step[k] != obs[k] for k in ('actor', 'form', 'skill')):
                    return self._retry('wrong_selection')
                if obs['soulburn'] != (run.state == 'burn'):
                    return
                if step['soulburn'] and run.state == 'selected':
                    # The calibrated meter stops at 19. An unreadable fraction
                    # is not zero; the active burn prompt is the game's gate.
                    souls = obs['resource'].get('souls')
                    if not obs['soulburn_available'] or (souls is not None and souls < 10):
                        self.waiting = 'souls'
                        return
                self.position = vision.live_position(image, obs, step['target'])
                if not self.position:
                    self.waiting = 'recipient'
                    return
        if (obs['event'] == 'cast' and obs['actor'] == 'psyche' and obs['form'] == 'base'
                and obs['resource'].get('mana') == 0 and turn == self.last_turn):
            obs.update(effects_turn=turn, effects={'mana_zero': True})
        action = run.feed(obs)
        if action and action['action'] == 'skill':
            self.last_turn = turn
        if run.outcome:
            if run.deviation or run.outcome == 'defeat':
                self._retry(run.deviation or 'defeat')
            else:
                self.outcome, self.reason = run.outcome, run.reason

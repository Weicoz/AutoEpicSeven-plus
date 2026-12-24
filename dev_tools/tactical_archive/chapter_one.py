"""Tier 3, chapter 1. Play only from a verified matchup and reviewed controls."""

import json

from tasks.tactical_archive import vision
from tasks.tactical_archive.changes import Changes
from tasks.tactical_archive.engine import Engine

from .plan import EXAMPLES, OffAxis, plans
from .replay import load_review


def rotations(selected=None):
    """YAML may schedule reviewed actions, never authorize new ones."""
    jobs = []
    for plan in plans(1):
        if selected and plan.name != selected:
            continue
        if plan.name not in ('round1', 'round2') or plan.turn_limit != 10:
            raise ValueError('未经核对的第一章作业或三星条件')
        job = load_review(json.loads((EXAMPLES / f'{plan.name}.json').read_bytes()))
        if plan.lineup != job['lineup']:
            raise ValueError('作业阵容与审核记录不符')
        for key, reviewed in zip(plan.order, job['steps'], strict=True):
            step = {'form': 'base', 'soulburn': False, 'require': []} | plan.steps[key]
            del step['intent']
            if step != {k: v for k, v in reviewed.items() if k != 'evidence'}:
                raise ValueError(f'{plan.name} {key} 与审核记录不符')
        if plan.basics and plan.basics['target'] != 'charlotte':
            raise ValueError('第一章只核准对夏绿蒂补普攻')
        jobs.append((plan, job))
    if not jobs:
        raise ValueError(f'找不到已审核作业：{selected}')
    return jobs


class _Rotation(Engine):
    def __init__(self, plan, job, **kwargs):
        super().__init__(job, **kwargs)
        self.plan = plan
        self.order = plan.order
        self.by_key = dict(zip(self.order, self._steps))
        self.job = dict(job, steps=self._steps)
        self.explanation = ''

    def _manual(self, f):
        if (self.state == 'ready' and f['event'] == 'ready' and f['turn'] > self._turn
                and self.completed < len(self.order)):
            try:
                order = self.plan.arrange(self.order, self.completed, f['actor'], f['form'])
            except OffAxis as exc:
                self.explanation = str(exc)
                return self._divert(f, 'actor_or_form')
            key = order[self.completed]
            moved = order != self.order
            if moved:
                self._steps[:] = [self.by_key[k] for k in order]
                self.order = order
            self.explanation = ('允许换序：' if moved else '按序：') + self.plan.describe(key)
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
        self.outcome = self.reason = self.three_stars = None
        self.waiting = '等待第一回合完整技能栏'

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
        # Single-digit templates cannot establish two-digit counts. A clipped
        # '1' after T8 is not a new opening, nor proof of a three-star win.
        if (self.read_turn and self.last_turn and (obs['turn'] or 0) < self.last_turn
                and (obs['phase'] in ('manual', 'result') or obs['event'] == 'cast'
                     or obs['evidence'].get('bar_rejected') == 'icons')):
            obs['turn'] = self.read_turn(image)
        self._step(image, obs)
        return obs

    def _step(self, image, obs):
        turn, event = obs['turn'], obs['event']
        manual = obs['phase'] == 'manual' and turn and vision.matches_full_bar(obs)
        if not self.engine:
            if not manual or event != 'ready':
                return
            for plan, job in self.jobs:
                if all(job['steps'][0][key] == obs[key] for key in ('actor', 'form')):
                    break
            else:
                return self._retry('off_axis_opening')
            if turn != 1:
                return self._retry('off_axis_opening')
            self.engine = _Rotation(plan, job, battle_id=self.profile['battle_id'], armed=True,
                                    guard=self._guard, dispatch=self._dispatch)
            self.job = self.engine.job
        run = self.engine
        obs = self.changes.observe(obs, obs['t_ms'])
        actor = obs['evidence'].get('current')
        # A result always goes to Engine first. Never abandon mid-animation,
        # on a pending input, or because the last permitted turn has begun.
        if run.state == 'ready' and turn and turn > self.last_turn:
            if manual and event == 'ready' and turn > run.plan.turn_limit:
                return self._retry('turn_limit')
            cooling = run.plan.basic_skill(run.order, run.completed, actor)
            if cooling and actor not in self.extra_actors:
                point = vision.late_basic(image, obs, cooling)
                if point:
                    if turn > run.plan.turn_limit:
                        return self._retry('turn_limit')
                    if self.tap(actor + '_basic', point) is not True:
                        raise RuntimeError('补普攻输入结果不明，停止')
                    self.extra_actors.add(actor)
                    self.last_turn = turn
                    self.waiting = f'{run.plan.names[actor]} S{cooling} 冷却，补一次普攻，等待新回合'
                    return
        if obs['phase'] == 'manual':
            if not manual or turn < self.last_turn or (run.state == 'ready' and turn == self.last_turn):
                return
            if turn > self.last_turn and run.state in ('selected', 'burn', 'cast'):
                self.outcome, self.reason = 'stopped', 'unconfirmed_action'
                return
            if run.state == 'effects' and event == 'ready' and turn > self.last_turn:
                if (run.confirmations[-1]['caption'] != 'CAST_STAR'
                        or (obs['actor'], obs['form']) != ('tamarinne', 'idol')):
                    self.outcome, self.reason = 'stopped', 'unconfirmed_effect'
                    return
                obs.update(effects_turn=self.last_turn, effects={'idol': True})
            if run.state in ('selected', 'burn') and event == 'selected':
                step = self.job['steps'][run.completed]
                if any(step[k] != obs[k] for k in ('actor', 'form', 'skill')):
                    self.outcome, self.reason = 'stopped', 'wrong_selection'
                    return
                if obs['soulburn'] != (run.state == 'burn'):
                    return
                if step['soulburn'] and run.state == 'selected':
                    souls = obs['resource'].get('souls')
                    if not obs['soulburn_available'] or (souls is not None and souls < 10):
                        self.waiting = '等待烧魂可用且魂量无冲突'
                        return
                self.position = vision.live_position(image, obs, step['target'])
                if not self.position:
                    self.waiting = f"等待确认目标：{run.plan.names[step['target']]}"
                    return
        if (obs['event'] == 'cast' and obs['actor'] == 'psyche' and obs['form'] == 'base'
                and obs['resource'].get('mana') == 0 and turn == self.last_turn):
            obs.update(effects_turn=turn, effects={'mana_zero': True})
        action = run.feed(obs)
        if action and action['action'] == 'skill':
            self.last_turn = turn
        if run.outcome == 'victory':
            self.outcome, self.reason = run.outcome, run.reason
            # Objective ticks can predate this run. Only the verified final
            # counter plus victory establishes the current attempt's goal.
            if turn and turn >= self.last_turn:
                self.three_stars = turn <= run.plan.turn_limit
        elif run.outcome:
            if run.deviation or run.outcome == 'defeat':
                self._retry(run.deviation or 'defeat')
            else:
                self.outcome, self.reason = run.outcome, run.reason
        elif action or event in ('cast', 'ready'):
            self.waiting = {'ready': '等待下一手或结算', 'selected': '等待选技确认', 'burn': '等待烧魂确认',
                            'cast': '等待施放证据', 'effects': '等待技能效果'}[run.state]

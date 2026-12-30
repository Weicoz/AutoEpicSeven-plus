"""Human strategy, independent of screenshots, server locale and input authority."""

from dataclasses import dataclass
from pathlib import Path

import yaml

from tasks.tactical_archive.engine import EVENT_ID

EXAMPLES = Path(__file__).with_name('examples') / EVENT_ID
TIERS = {3: '三级', 2: '二级', 1: '一级', 'special': '特殊', 'forbidden': '禁忌'}


class OffAxis(ValueError):
    """A recognized actor cannot take the next step in the selected order."""


@dataclass(frozen=True)
class Plan:
    name: str
    event_id: str
    source: str
    chapter: int
    tier: int | str
    turn_limit: int | None
    lineup: dict
    names: dict
    steps: dict
    order: tuple
    exchange: tuple = ()
    after: dict | None = None
    basics: dict | None = None
    mode: str = 'manual'
    video: dict | None = None

    @property
    def title(self):
        return f'{TIERS[self.tier]}档案第{self.chapter}章'

    def __post_init__(self):
        if type(self.tier) is int:
            if type(self.turn_limit) is not int or self.turn_limit < 1:
                raise ValueError('普通章节需要正整数回合上限')
        elif self.turn_limit is not None:
            raise ValueError('特殊和禁忌档案没有回合任务')
        if not self.source or self.mode not in ('manual', 'auto') or bool(self.order) != (self.mode == 'manual'):
            raise ValueError('需要来源；手动作业须有步骤，自动实录不能推测手动步骤')
        actors = self.lineup['allies'] + self.lineup['enemies']
        if len(set(actors)) != len(actors) or any(not self.names.get(key) for key in actors):
            raise ValueError('阵容标识不得重复或缺少名称')
        if len(set(self.order)) != len(self.order) or set(self.order) != self.steps.keys():
            raise ValueError(f'{self.name}：每手须且只能出现一次')
        for key, step in self.steps.items():
            if (step['actor'] not in self.lineup['allies'] or not step['intent']
                    or type(step['skill']) is not int or not 1 <= step['skill'] <= 3
                    or step['target'] not in [None, *self.lineup['allies'], *self.lineup['enemies']]
                    or type(step.get('soulburn', False)) not in (bool, type(None))):
                raise ValueError(f'{key}：角色、技能、目标或说明无效')
        if self.video is not None:
            self._check_timeline()
        movable = [key for block in self.exchange for key in block]
        if len(set(movable)) != len(movable) or set(movable) != set(self.order[:len(movable)]):
            raise ValueError('可交换块必须恰好覆盖连续的开局步骤')
        for block in self.exchange:
            if not block:
                raise ValueError('可交换块不得为空')
            start = self.order.index(block[0])
            if self.order[start:start + len(block)] != block:
                raise ValueError(f'不可拆分连招 {block}')
        for key, previous in (self.after or {}).items():
            if self.order.index(previous) >= self.order.index(key):
                raise ValueError(f'{key} 必须在 {previous} 之后')
        if self.basics:
            before = self.order.index(self.basics['before'])
            if (before < len(movable) or self.basics['target'] not in self.lineup['enemies']
                    or any(self.order.index(key) >= before for key in self.basics['cooling'])):
                raise ValueError('补普攻必须在指定技能之后、固定步骤之前')

    def _check_timeline(self):
        video = self.video
        previous, turn = video['preview_ms'], 0
        for key in self.order:
            step = self.steps[key]
            at = step['at_ms']
            if (not step['caption'] or not turn < step['turn'] <= video['result_turn']
                    or not previous < at < video['result_ms']):
                raise ValueError(f'{key}：施放字幕、回合或时标顺序不符')
            if ('burn_ms' in step) != (step.get('soulburn') is True):
                raise ValueError(f'{key}：烧魂需要独立开关画面')
            for field in ('turn_ms', 'burn_ms'):
                if field in step and not previous < step[field] < at:
                    raise ValueError(f'{key}：{field} 必须在本手施放前且在前一手后')
            previous, turn = at, step['turn']
        if not video['preview_ms'] < video['result_ms'] or video['result_turn'] < 1:
            raise ValueError('预览和结算时标或回合无效')

    def describe(self, key):
        step = self.steps[key]
        target = self.names[step['target']] if step['target'] else '目标待核'
        burn = {True: '烧魂', False: '', None: '烧魂待核 '}[step.get('soulburn', False)]
        return f"{self.names[step['actor']]} {burn}S{step['skill']} → {target}：{step['intent']}"

    def arrange(self, order, completed, actor, form):
        """Move one whole pending block; the confirmed prefix never changes."""
        def matches(key):
            step = self.steps[key]
            return (step['actor'], step.get('form', 'base')) == (actor, form)

        current = order[completed]
        if matches(current):
            return order
        # Only block heads may trade places. In particular, a transformation
        # already in progress locks its follow-up, regardless of speed rolls.
        if any(current == block[0] for block in self.exchange):
            for block in self.exchange:
                if block[0] not in order[completed + 1:] or not matches(block[0]):
                    continue
                for key in block:
                    previous = (self.after or {}).get(key)
                    if previous and previous not in order[:completed] and previous not in block:
                        raise OffAxis(f'前置未完成：{self.describe(previous)}')
                i = order.index(block[0])
                return order[:completed] + block + order[completed:i] + order[i + len(block):]
        raise OffAxis(f'不可换序，下一手应为 {self.describe(current)}')

    def basic_skill(self, order, completed, actor):
        if self.basics and order[completed:completed + 1] == (self.basics['before'],):
            for key in self.basics['cooling']:
                if self.steps[key]['actor'] == actor:
                    return self.steps[key]['skill']
        return None


def plans(chapter, *, tier=3):
    if tier not in TIERS or type(chapter) is not int or chapter not in (1, 2, 3):
        raise ValueError('未知档案等级或章节')
    prefix = f'tier{tier}' if isinstance(tier, int) else tier
    data = yaml.safe_load((EXAMPLES / f'{prefix}_chapter{chapter}.yaml').read_text(encoding='utf-8'))
    if (data.get('event_id'), data.get('tier'), data.get('chapter')) != (EVENT_ID, tier, chapter):
        raise ValueError(f'作业期次、等级或章节不符：应为 {EVENT_ID} {TIERS[tier]}档案第{chapter}章')
    orders = data.pop('orders')
    data['exchange'] = tuple(map(tuple, data.get('exchange', ())))
    return [Plan(name=name, order=tuple(order), **data) for name, order in orders.items()]

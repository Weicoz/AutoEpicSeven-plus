"""Human strategy, independent of screenshots, server locale and input authority."""

from dataclasses import dataclass
from pathlib import Path

import yaml

from tasks.tactical_archive.engine import EVENT_ID

EXAMPLES = Path(__file__).with_name('examples') / EVENT_ID


class OffAxis(ValueError):
    """A recognized actor cannot take the next step in the selected order."""


@dataclass(frozen=True)
class Plan:
    name: str
    event_id: str
    source: str
    chapter: int
    turn_limit: int
    lineup: dict
    names: dict
    steps: dict
    order: tuple
    exchange: tuple = ()
    after: dict | None = None
    basics: dict | None = None

    def __post_init__(self):
        if type(self.turn_limit) is not int or self.turn_limit < 1 or not self.source:
            raise ValueError('作业需要来源和正整数回合上限')
        if not self.order or len(set(self.order)) != len(self.order) or set(self.order) != self.steps.keys():
            raise ValueError(f'{self.name}：每手须且只能出现一次')
        for key, step in self.steps.items():
            if (step['actor'] not in self.lineup['allies'] or not step['intent']
                    or type(step['skill']) is not int or not 1 <= step['skill'] <= 3
                    or step['target'] not in [None, *self.lineup['allies'], *self.lineup['enemies']]
                    or type(step.get('soulburn', False)) not in (bool, type(None))):
                raise ValueError(f'{key}：角色、技能、目标或说明无效')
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


def plans(chapter):
    data = yaml.safe_load((EXAMPLES / f'chapter{chapter}.yaml').read_text(encoding='utf-8'))
    if data.get('event_id') != EVENT_ID or data['chapter'] != chapter:
        raise ValueError(f'作业期次或章节不符：应为 {EVENT_ID} 第 {chapter} 章')
    orders = data.pop('orders')
    data['exchange'] = tuple(map(tuple, data.get('exchange', ())))
    return [Plan(name=name, order=tuple(order), **data) for name, order in orders.items()]

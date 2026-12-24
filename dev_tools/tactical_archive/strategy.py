"""Resolve a manual archive strategy before connecting to a device."""

from pathlib import Path

import yaml

from .plan import Plan


def resolve_strategy(plan: Plan, path: str | Path | None) -> Plan:
    if path is None:
        if plan.tier in ('special', 'forbidden'):
            preset = '、'.join(plan.names[key] for key in plan.lineup['allies'])
            raise ValueError(f'{plan.title}需要自有英雄，仅提供阵容预设：{preset}。'
                             '请自行编队并用 --strategy 指定个人 YAML 策略，不会自动出战。')
        return plan

    try:
        data = yaml.safe_load(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise ValueError(f'无法读取策略 {path}：{exc}') from exc
    if not isinstance(data, dict) or data.keys() - {'event_id', 'tier', 'chapter', 'allies', 'actions'}:
        raise ValueError('策略仅支持 event_id、tier、chapter、allies 和 actions')
    if (data.get('event_id') != plan.event_id or type(data.get('tier')) is not type(plan.tier)
            or data['tier'] != plan.tier or type(data.get('chapter')) is not int
            or data['chapter'] != plan.chapter):
        raise ValueError(f'策略期次、等级或章节不符：应为 {plan.event_id} {plan.title}')

    # A replacement team is an ordered alias -> display name mapping. Opponent
    # aliases and labels belong to the stage, not the user's party.
    lineup, names = plan.lineup, plan.names
    if 'allies' in data:
        allies = data['allies']
        if (not isinstance(allies, dict) or len(allies) != len(lineup['allies'])
                or any(not isinstance(text, str) or not text.strip()
                       for pair in allies.items() for text in pair)
                or len(set(allies.values())) != len(allies)):
            raise ValueError('allies 须按站位填写完整且不重复的我方英雄标识和名称')
        lineup = {'allies': list(allies), 'enemies': lineup['enemies']}
        names = {key: names[key] for key in lineup['enemies']} | allies

    actions = data.get('actions')
    if not isinstance(actions, list) or not actions:
        raise ValueError('actions 须按出手顺序填写至少一手')
    steps = {}
    for index, action in enumerate(actions, 1):
        if (not isinstance(action, dict) or not {'actor', 'skill', 'target'} <= action.keys()
                or action.keys() - {'actor', 'skill', 'target', 'soulburn', 'intent'}
                or type(action.get('soulburn', False)) is not bool
                or not isinstance(action.get('intent', ''), str)):
            raise ValueError(f'第{index}手须填写 actor、skill、target，可选布尔值 soulburn 和文字 intent')
        steps[f'action{index}'] = {'intent': f'第{index}手', 'soulburn': False, **action}

    return Plan(name='user', event_id=plan.event_id, source=str(path), chapter=plan.chapter,
                tier=plan.tier, turn_limit=plan.turn_limit, lineup=lineup, names=names,
                steps=steps, order=tuple(steps))

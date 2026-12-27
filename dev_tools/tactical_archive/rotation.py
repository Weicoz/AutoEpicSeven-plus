"""Play a guide on a confirmed matchup, using the visible turn and formation, not video timing."""

import time

from tasks.tactical_archive import vision
from tasks.tactical_archive.assets import assets_tactical_archive_vision as hud

from .auto_battle import _network_overlay, _opponent, _turn, auto_state, settlement
from .labels import read_label
from .plan import OffAxis

# Same ordering as the preview portraits. The badge number changes on deaths.
# Badge heights depend on the hero, so separate the middle lanes by depth.
LANES = {
    'allies': ((330, 130, 433, 490), (170, 287, 318, 500), (155, 126, 310, 287), (61, 126, 150, 490)),
    'enemies': ((1000, 126, 1170, 480), (852, 126, 990, 285), (855, 285, 992, 510), (698, 126, 850, 490)),
}


def marker(image, box):
    x, y, right, bottom = box
    region = image[y:bottom, x:right]
    best = .88
    point = None
    for badge in vision._BADGES:
        template = vision._button(badge).image
        score, (u, v) = vision._match(region, template)
        if score > best:
            best = score
            point = x + u + template.shape[1] // 2, y + v + template.shape[0] // 2
    return point


def target_point(image, plan, target):
    for side, lanes in LANES.items():
        if target is not None:
            if target in plan.lineup[side]:
                return marker(image, lanes[plan.lineup[side].index(target)])
        else:
            # Untargeted casts accept any illuminated unit on the legal side.
            for box in lanes:
                point = marker(image, box)
                if point:
                    return point
    return None


def actor_key(image, plan):
    # The CN recognizer consistently reads 庆典艾妲 as 庆典艾姐.
    if 'eda' in plan.lineup['allies']:
        score, actor, offset = vision._actor(image)
        if score >= .78 and abs(offset) <= 3 and actor in plan.lineup['allies']:
            return actor
        if plan.tier == 3 and plan.chapter == 1:
            return None
    for rect in ((281, 622, 435, 667), (290, 628, 405, 663), (241, 625, 410, 666),
                 (213, 628, 405, 663), (146, 628, 427, 663)):
        name = read_label(image, rect)
        for key in plan.lineup['allies']:
            if name == plan.names[key] or (key == 'cartuja' and plan.names[key] == '杀手卡尔图哈'
                                           and name == '暗行者卡尔图哈'):
                return key
    return None


def _next(plan, order, completed, actor, form):
    # An optional pull is unnecessary if its beneficiary is already acting.
    # Never skip a required cast or infer that an unseen unit has died.
    current = plan.steps[order[completed]]
    if current.get('optional') and completed + 1 < len(order):
        following = plan.steps[order[completed + 1]]
        if (actor, form) == (following['actor'], following.get('form', 'base')):
            completed += 1
    return plan.arrange(order, completed, actor, form), completed


def _target(image, plan, step):
    for key in (step['target'], *step.get('alternatives', ())):
        point = target_point(image, plan, key)
        if point:
            return point
    return None


def _send(device, name, point):
    if device.tap(name, point) is not True:
        raise RuntimeError(f'{name} 回执不明，不重复点击')


def execute(device, plan):
    first = plan.tier == 3 and plan.chapter == 1
    order = plan.order
    completed = 0
    last_turn = None
    selected = None
    since = time.monotonic()
    while time.monotonic() - since < (15 if selected else 85):
        image = device.screen()
        if _network_overlay(image):
            raise ConnectionError('网络提示遮挡，停止作业')
        result = settlement(image, plan)
        if result:
            if result.victory and plan.turn_limit and (result.turn is None or result.turn < (last_turn or 1)):
                continue
            return result
        if vision._score(image, hud.MANUAL_TOGGLE) < .9:
            continue
        turn = _turn(image)
        if turn is None or turn == last_turn or not _opponent(image, plan):
            continue
        if not selected and (auto_state(image) is not False or vision._glow(image, 1022) < 190):
            continue
        actor = actor_key(image, plan)
        if actor is None:
            continue
        if not selected:
            if plan.turn_limit and turn > plan.turn_limit:
                raise OffAxis('超过三星回合限制')
            if completed == len(order):
                raise OffAxis('作业已用尽，尚未结算')
            form = 'base'
            if actor == 'tamarinne' and vision._score(image, hud.BAR_IDOL) > .75:
                form = 'idol'
            if actor == 'psyche' and vision._score(image, hud.BAR_TRANSCENDENT) > .75:
                form = 'transcendent'
            if plan.basic_skill(order, completed, actor) is not None:
                point = target_point(image, plan, plan.basics['target'])
                if not point:
                    raise OffAxis('收尾前补普攻目标不在场')
                print(f'T{turn} {plan.names[actor]}：收尾前补普攻', flush=True)
                _send(device, 'basic', point)
                last_turn = turn
                since = time.monotonic()
                continue
            if plan.turn_limit:
                try:
                    order, completed = _next(plan, order, completed, actor, form)
                except OffAxis as exc:
                    raise OffAxis(f'T{turn} {plan.names[actor]}（{form}）：{exc}') from exc
            elif actor != plan.steps[order[completed]]['actor']:
                raise OffAxis(f'{plan.names[actor]}：个人策略下一手应为 {plan.describe(order[completed])}')
            step = plan.steps[order[completed]]
            skill = step['skill']
            # The prompt pulses and slides into place after the bar appears.
            if step.get('soulburn') and vision._score(image, hud.BURN_PROMPT, 12) < .8:
                continue
            print(f"T{turn} {plan.names[actor]} S{skill}：{step['intent']}", flush=True)
            if step.get('soulburn'):
                _send(device, 'burn', (695, 656))
            elif skill != 1:
                _send(device, 'skill', (1022 + 99 * (skill - 1), 663))
            selected = turn, actor
            since = time.monotonic()
            continue
        if selected != (turn, actor):
            raise RuntimeError('选技后行动者变化，停止输入')
        if step.get('soulburn'):
            if vision._score(image, hud.BURN_CANCEL, 16) < .8:
                continue
            if actor == 'psyche' and skill == 2:
                if vision._score(image, hud.BAR_BURNING) < .55:
                    continue
            elif vision._glow(image, 1022 + 99 * (skill - 1)) < 180:
                continue
        elif vision._glow(image, 1022 + 99 * (skill - 1)) < 190:
            continue
        # After transformation Psyche's badge sits above the clickable body.
        if first and step['target'] == 'psyche' and actor != 'psyche':
            obs = vision.observe(image, profile=vision.DEFAULT_PROFILE, t_ms=0)
            if obs['actor'] != actor or obs['skill'] != skill:
                continue
            point = vision.live_position(image, obs, 'psyche')
        else:
            point = _target(image, plan, step)
        if point:
            _send(device, 'target', point)
            last_turn = turn
            completed += 1
            selected = None
            since = time.monotonic()
    raise TimeoutError('未能确认技能或目标' if selected else '未能确认下一回合或结算')

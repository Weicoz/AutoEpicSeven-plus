"""核对落叶残华的三级档案第2章分段录像。仅离线取证，不生成实机授权。"""

import argparse

import cv2

from .labels import read_label
from .media import read_frames
from .plan import plans

# Presentation times in the original 960x676 clip, not delays or game inputs.
# The same turn can contain several other heroes' captions. The lower name
# is the owner of the turn; never consume a plan step on the banner alone.
_SAMPLES = (
    (500, 'preview', None), (6800, 'enemy', 1), (15000, 'cast', 2),
    (25000, 'cast', 3), (33500, 'cast', 4), (42000, 'enemy', 5),
    (46000, 'enemy', 6), (53000, 'enemy', 6), (55000, 'enemy', 6),
    (61000, 'cast', 7), (68700, 'burn', 8), (71000, 'cast', 8),
    (81900, 'result', 8),
)


def _sample(frames, at):
    for frame in frames:
        if frame.get('cut') or frame.get('corrupt') or frame['image'] is None:
            raise ValueError(f"{frame['t_ms']}ms：录像中断或画面损坏")
        if frame['t_ms'] >= at:
            if frame['t_ms'] - at > 40 or frame['image'].shape != (676, 960, 3):
                raise ValueError(f'{at}ms：时标或画幅与来源不符')
            return frame['image']
    raise ValueError(f'{at}ms：录像提前结束')


def review(frames):
    plan, = plans(2)
    print(f'[{plan.event_id}] 三级档案第{plan.chapter}章：{plan.source}')
    completed = 0
    burn_turn = None
    enemies = {plan.names[key] for key in plan.lineup['enemies']}
    for at, event, turn in _SAMPLES:
        image = _sample(frames, at)

        def require(field, rect, expected, image=image, at=at):
            value = read_label(image, rect)
            if value != expected:
                raise ValueError(f'{at}ms {field}：应为 {expected}，读到 {value or "未知"}')

        if event == 'preview':
            require('章节', (394, 127, 565, 161), f'三级档案第{plan.chapter}章')
            require('对手', (825, 150, 945, 176), plan.names[plan.lineup['enemies'][0]])
            continue
        require('回合', (898, 122, 919, 145), str(turn))
        if event == 'result':
            require('结算', (334, 219, 628, 279), 'VICTORY')
            require('三星条件', (684, 433, 816, 461), f'在{plan.turn_limit}回合内完成')
            if completed != len(plan.order) or turn > plan.turn_limit:
                raise ValueError('作业未完成或结算回合超限')
            print(f'T{turn} 胜利，满足 {plan.turn_limit} 回合条件；不推断新获星数、命中或扣魂')
            return completed
        # Short names are right-aligned; the wide crop includes Diene's
        # portrait during her prayer. Do not normalize look-alike glyphs.
        actor = read_label(image, (223 if turn == 1 else 166, 539, 309, 566))
        if event == 'enemy':
            if actor not in enemies:
                raise ValueError(f'{at}ms：敌方行动者未核实：{actor or "未知"}')
            print(f'T{turn} {actor} 行动，字幕不计作我方手数')
            continue
        key = plan.order[completed]
        step = plan.steps[key]
        name = plan.names[step['actor']]
        if actor != name:
            raise ValueError(f'{at}ms：应轮到 {name}，读到 {actor or "未知"}')
        if event == 'burn':
            require('烧魂开关', (450, 535, 610, 590), 'Cancel')
            burn_turn = turn
            continue
        require('施放者', (55, 104, 166, 124), name)
        caption = step['caption']
        require('技能标题', (54, 123, 65 + 14 * len(caption), 145), caption)
        if step.get('soulburn') is True and burn_turn != turn:
            raise ValueError(f'T{turn}：未核实烧魂开关')
        completed += 1
        print(f'T{turn} 第{completed}手 {caption}：{plan.describe(key)}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('video', help='原始分段视频路径')
    args = parser.parse_args()
    cv2.setNumThreads(1)
    try:
        review(read_frames(args.video))
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()

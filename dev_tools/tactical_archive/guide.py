"""按本期作业核对原片；录像时标不是操作延时，复核结果不能授权输入。"""

import argparse
import hashlib
from itertools import pairwise
from pathlib import Path

import cv2
import numpy as np

from .labels import read_label
from .media import sample_video
from .plan import TIERS, plans


def markers(plan):
    video = plan.video
    if not video:
        raise ValueError('本作业没有分段录像时标，请使用已审核的实录回放')
    points = [(video['preview_ms'], 'preview', None, None),
              (video['result_ms'], 'result', video['result_turn'], None)]
    for at, turn in video.get('enemy_turns', {}).items():
        points.append((at, 'enemy', turn, None))
    for key in plan.order:
        step = plan.steps[key]
        for field, event in (('turn_ms', 'owner'), ('burn_ms', 'burn'), ('at_ms', 'cast')):
            if field in step:
                points.append((step[field], event, step['turn'], key))
    points.sort()
    if (points[0][1] != 'preview' or points[-1][1] != 'result'
            or any(a[0] >= b[0] or a[2] is not None and a[2] > b[2] for a, b in pairwise(points))):
        raise ValueError('录像时标重复或回合倒退')
    return points


class _View:
    """960×676 reference. Long screens keep the HUD on the respective edge."""

    def __init__(self, image):
        self.image = image
        h, w = image.shape[:2]
        self.scale = min(w / 960, h / 600)
        self.extra = w - 960 * self.scale
        self.top = h / 2 - 338 * self.scale
        self.inset = 9 if self.extra else 0

    def box(self, rect, anchor):
        dx = self.extra * anchor
        return tuple(round(value * self.scale + offset)
                     for value, offset in zip(rect, (dx, self.top, dx, self.top)))

    def read(self, rect, anchor=0, *, enhance=None):
        box = self.box(rect, anchor)
        if not enhance:
            return read_label(self.image, box)
        x, y, u, v = box
        crop = self.image[y:v, x:u]
        if enhance == 'sharpen':
            crop = cv2.addWeighted(crop, 2, cv2.GaussianBlur(crop, (0, 0), 1), -1, 0)
        else:
            gray = cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY)
            crop = cv2.cvtColor(cv2.normalize(gray, None, 0, 255, cv2.NORM_MINMAX), cv2.COLOR_GRAY2RGB)
        return read_label(crop, (0, 0, u - x, v - y))

    def strip(self, at, event, turn):
        def part(rect, anchor=0):
            x, y, u, v = self.box(rect, anchor)
            return cv2.resize(self.image[y:v, x:u], (rect[2] - rect[0], 72), interpolation=cv2.INTER_AREA)

        stamp = np.zeros((72, 128, 3), np.uint8)
        cv2.putText(stamp, str(at), (3, 28), 0, .57, (255, 255, 255))
        cv2.putText(stamp, f'{event} {turn or ""}', (3, 56), 0, .57, (255, 255, 255))
        if event == 'preview':
            parts = [part((369, 105, 591, 177), .5), part((733, 115, 955, 187), 1), part((0, 432, 250, 524))]
        elif event == 'result':
            parts = [part((300, 205, 660, 314), .5), part((613, 404, 837, 476), .5)]
        else:
            parts = [part((0, 90, 230, 162)), part((100, 514, 332, 586)), part((438, 524, 622, 596), .5)]
        parts.append(part((821, 98, 960, 170), 1))
        row = np.hstack([stamp, *parts])
        return cv2.copyMakeBorder(row, 0, 1, 0, 970 - row.shape[1], cv2.BORDER_CONSTANT)


def _check(view, plan, event, turn, key, annotation):
    def require(field, expected, *boxes, anchor=0, enhance=None):
        for rect in boxes:
            value = view.read(rect, anchor)
            if value == expected:
                return
        if enhance and view.read(boxes[-1], anchor, enhance=enhance) == expected:
            return
        raise ValueError(f'{field}：应为 {expected}，读到 {value or "未知"}')

    def caption(field, expected, *boxes):
        # Transcribed text belongs to this exact source frame, never a replacement
        # rule for similar glyphs. Timers, opponents, burn and results stay OCR-only.
        if field not in annotation:
            require(field, expected, *boxes)
        elif annotation[field] != expected:
            raise ValueError(f'{field}：作业与逐帧标注不符，标注为 {annotation[field]}')

    enemies = plan.lineup['enemies']
    if event == 'preview':
        require('章节', plan.title, (394, 127, 565, 161), (404, 129, 556, 161), anchor=.5)
        name = plan.names[enemies[0]]
        right = 944 - view.inset
        require('对手', name, (right - 119, 150, right + 1, 176),
                (right - 10 - 16 * len(name), 151, right, 175), anchor=1, enhance='sharpen')
        if plan.turn_limit and not plan.video.get('result_tasks', True):
            require('预览回合任务', f'在{plan.turn_limit}回合内完成', (45, 495, 152, 520))
        return
    step = plan.steps.get(key)
    if event != 'cast' or 'turn_ms' not in step:
        i = view.inset
        x = (898 if turn < 10 else 895) - i
        digits = ((899 - i, 125, 916 - i, 143), (897 - i, 122, 916 - i, 144)) if turn < 10 else (
            (897 - i, 121, 920 - i, 146), (892 - i, 122, 922 - i, 144))
        require('回合', str(turn), (x, 122, 919 - i, 145), (x, 124, 917 - i, 143),
                *digits, anchor=1, enhance='contrast')
    if event == 'result':
        require('结算', 'VICTORY', (334, 219, 628, 279), (332, 232, 628, 296), anchor=.5)
        if plan.turn_limit is not None:
            if turn > plan.turn_limit:
                raise ValueError('结算回合超限')
            if plan.video.get('result_tasks', True):
                require('三星条件', f'在{plan.turn_limit}回合内完成', (684, 433, 816, 461),
                        anchor=.5, enhance='contrast')
        return
    if event == 'enemy':
        actor = view.read((223 if turn == 1 else 166, 539, 309, 566))
        if actor not in {plan.names[k] for k in enemies}:
            raise ValueError(f'敌方行动者未核实：{actor or "未知"}')
        return
    name = plan.names[step['actor']]
    end = 302 + view.inset
    caption('当前行动者', name, (end - 17 * len(name) - 9, 539, end + 7, 566),
            (end - 17 * len(name) - 4, 540, end + 4, 564))
    if event == 'burn':
        require('烧魂开关', 'Cancel', (450, 535, 610, 590), (448, 540, 578, 589), anchor=.5)
    if event == 'cast':
        left = 55 + view.inset
        caption('施放者', name, (left, 104, left + 111, 124), (left + 4, 103, left + 19 + 14 * len(name), 123))
        width = 14 * len(step['caption'])
        caption('技能标题', step['caption'], (left - 1, 123, left + 10 + width, 145),
                (left + 5, 121, left + 15 + width, 144))


def review(plan, images, *, sheet=None, ocr_only=False):
    rows, issues = [], []
    print(f'[{plan.event_id}] {plan.title}：{plan.source}')
    print(plan.video['notes'])
    for (at, event, turn, key), image in zip(markers(plan), images, strict=True):
        view = _View(image)
        if sheet:
            rows.append(view.strip(at, event, turn))
        try:
            annotation = {} if ocr_only else plan.video.get('annotations', {}).get(at, {})
            if annotation:
                # PyAV may pad each row. Only visible RGB pixels belong to the annotation.
                if hashlib.sha256(np.ascontiguousarray(image)).hexdigest()[:32] != annotation['rgb_sha256_128']:
                    raise ValueError('与已标注的原片帧不符，不能套用标注')
                print(f'{at}ms 逐帧标注：' + '，'.join(k for k in annotation if k != 'rgb_sha256_128'))
            _check(view, plan, event, turn, key, annotation)
        except ValueError as exc:
            issues.append(f'{at}ms {event}：{exc}')
            if not sheet:
                raise ValueError(issues[-1]) from exc
        if event == 'cast':
            print(f'{at}ms T{turn} 候选 {plan.steps[key]["caption"]}：{plan.describe(key)}')
        elif event == 'enemy':
            print(f'{at}ms T{turn} 敌方行动，不计作我方手数')
    if sheet:
        with Path(sheet).open('xb') as out:
            out.write(cv2.imencode('.png', cv2.cvtColor(np.vstack(rows), cv2.COLOR_RGB2BGR))[1])
    if issues:
        raise ValueError('以下时标需对照原片人工确认：\n' + '\n'.join(issues))
    result = '无回合任务' if plan.turn_limit is None else f'满足 {plan.turn_limit} 回合条件'
    print(f'T{plan.video["result_turn"]} 录像胜利，{result}；不推断新获星数、命中或扣魂')
    return len(plan.order)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('tier', choices=list(map(str, TIERS)))
    parser.add_argument('chapter', type=int, choices=(1, 2, 3))
    parser.add_argument('video', help='原分段或完整录像路径')
    parser.add_argument('--sheet', type=Path, help='另存核对图 PNG，包含 OCR 未通过的行，不覆盖已有文件')
    parser.add_argument('--ocr-only', action='store_true', help='不用原片逐帧标注，只核对 OCR 可读性')
    args = parser.parse_args()
    cv2.setNumThreads(1)
    try:
        tier = int(args.tier) if args.tier.isdigit() else args.tier
        candidates = [plan for plan in plans(args.chapter, tier=tier) if plan.video]
        if len(candidates) != 1:
            raise ValueError('请使用三级第1章已审核的实录回放')
        plan, = candidates
        times = [point[0] for point in markers(plan)]
        review(plan, sample_video(args.video, times, plan.video['size']), sheet=args.sheet, ocr_only=args.ocr_only)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()

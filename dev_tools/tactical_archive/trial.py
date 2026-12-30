"""Prepare the fixed trial chapters without ever adding from 我的英雄."""

import cv2

from tasks.tactical_archive import vision
from tasks.tactical_archive.assets import assets_tactical_archive_party as party

from .labels import label, read_label
from .party import _party, members, open_slots
from .stages import is_preview

# Front, lower, upper, rear. Only slots not locked by this chapter are editable.
_SLOTS = {1: (0, 1), 2: (3,), 3: ()}
_POINTS = {0: (478, 334), 1: (374, 396), 3: (258, 346)}
# The support carousel is sorted by power. Use it to navigate, never as a
# substitute for checking the enlarged name before pressing the plus.
_POWER = {'罪戾的安洁莉卡': 118032, '黎明序曲鲁特比': 135255,
          '亚澜': 115310, '黑暗的科尔布思': 132567,
          '迪埃妮': 124316, '修尼尔': 119434, '庆典艾妲': 126904}

_FACES = {
    '罪戾的安洁莉卡': party.TRIAL_ANGELICA, '黎明序曲鲁特比': party.TRIAL_LUDWIG,
    '亚澜': party.TRIAL_ARAN, '黑暗的科尔布思': party.TRIAL_CORVUS,
    '迪埃妮': party.TRIAL_DIENE, '修尼尔': party.TRIAL_SCHNIEL,
    '庆典艾妲': party.TRIAL_EDA,
}


def _face(image, slot):
    x = 142 + slot * 86
    return image[628:674, x - 3:x + 51]


def _portrait(image, slot, name):
    return vision._match(_face(image, slot), vision._button(_FACES[name]).image)[0] > .9


def _same_team(image, verified):
    return (members(image) == 4 and len(verified) == 4
            and all(vision._match(_face(image, i), face)[0] > .94 for i, face in enumerate(verified)))


def _support(image):
    return (image[655, 824].min() > 210
            and vision._score(image, party.ARCHIVE_PARTY_TITLE) > .92
            and vision._score(image, party.ARCHIVE_ADD_HERO) > .9
            and label(image, (850, 646, 940, 679), '支援英雄')
            and label(image, (59, 12, 177, 57), '战术档案'))


def _deployed(image, slot):
    # Owned copies show a level instead. The badge follows the hero's height.
    x, y = _POINTS[slot]
    region = image[y - 182:y - 76, x - 45:x + 45]
    # The translucent rim changes with the idle animation behind it.
    glyph = vision._button(party.TRIAL_SP).image[2:-2, 3:-3]
    return (vision._match(region, glyph)[0] > .85
            or vision._match(region, party.TRIAL_SP.data_buttons['cn'].image)[0] > .82)


def _selectable(image, slot):
    x, y = _POINTS[slot]
    for u, v in open_slots(image):
        if abs(x - u) < 25 and abs(y - v) < 25:
            return True
    # An occupied slot shows two yellow arrows on a blue circle, not a plus.
    area = image[y - 27:y + 27, x - 27:x + 27]
    yellow = cv2.inRange(area, (205, 150, 0), (255, 255, 105))
    blue = cv2.inRange(area, (0, 15, 75), (85, 110, 220))
    return (cv2.countNonZero(blue) > 650 and cv2.countNonZero(yellow[:24]) > 150
            and cv2.countNonZero(yellow[30:]) > 150)


def _power(image):
    text = read_label(image, (985, 285, 1052, 314))
    return int(text) if text.isdecimal() and len(text) in (5, 6) else None


def _focused(image, name):
    if _power(image) != _POWER[name]:
        return False
    if name == '庆典艾妲':
        return vision._score(image, party.TRIAL_EDA_NAME) > .93
    return label(image, (1030, 248, 1037 + 20 * len(name), 277), name)


def _focus(device, name):
    target = _POWER[name]
    previous = None
    seen = set()
    while True:
        image = device.wait(lambda a, old=previous: _support(a) and _power(a) not in (None, old),
                            f'支援英雄列表未移动或未读到战斗力：{name}')
        power = _power(image)
        if power == target:
            return
        if power in seen:
            raise ValueError(f'支援英雄列表未找到「{name}」')
        seen.add(power)
        # The topmost partially clipped row does not react to taps. Back up
        # one row at a time after passing the target, also near the list end.
        if power < target:
            y = 202
        else:
            y = 343
            for row in range(6, 1, -1):
                center = 262 + 60 * row
                # Orange power digits prove this is a populated row.
                digits = image[center + 12:center + 41, 1025:1140]
                if cv2.countNonZero(cv2.inRange(digits, (205, 90, 0), (255, 195, 85))) > 60:
                    y = center
                    break
        if device.tap('archive_focus', (1130, y)) is not True:
            raise RuntimeError('未确认支援英雄选择')
        previous = power


def _place(device, slot, name):
    _focus(device, name)

    def selected(image):
        return _support(image) and _focused(image, name)

    device.click(lambda a: selected(a) and not _selectable(a, slot), 'archive_add', (958, 282))
    device.click(lambda a: selected(a) and _selectable(a, slot), 'archive_slot', _POINTS[slot])
    device.wait(lambda a: _support(a) and not _selectable(a, slot) and _deployed(a, slot),
                f'未确认「{name}」支援标记')


def prepare_trial(device, plan, verified=()):
    """Start only the matching trial preview after confirming the optional slots."""
    if plan.tier not in _SLOTS:
        raise ValueError('特殊、禁忌档案请自行编队并指定策略')
    supports = {slot: plan.names[plan.lineup['allies'][slot]] for slot in _SLOTS[plan.tier]}
    if any(name not in _POWER or name not in _FACES for name in supports.values()):
        raise ValueError(f'{plan.title}：未核实的支援英雄')

    def preview(image):
        return is_preview(image, plan) and members(image) is not None

    def ready(image):
        return (preview(image) and members(image) == 4
                and all(_portrait(image, i, name) for i, name in supports.items()))

    image = device.wait(preview, plan.title + ' 对阵与队伍', timeout=45)
    # Preview levels cannot distinguish owned heroes from trial copies. Reuse
    # the four portraits only within this chapter's verified retry loop.
    if verified and _same_team(image, verified):
        device.click(lambda a: is_preview(a, plan) and _same_team(a, verified), 'archive_enter', (640, 655))
        return verified
    if supports:
        before = device.click(lambda a: preview(a) and vision._score(a, party.ARCHIVE_TEAM) > .9,
                              'archive_party', (74, 656))
        image = device.wait(lambda a: _party(a) or _support(a), '档案队')
        if not _support(image):
            device.click(lambda a: _party(a) and label(a, (850, 646, 940, 679), '支援英雄'),
                         'archive_support', (895, 658))
        for slot, name in supports.items():
            image = device.wait(_support, '支援英雄')
            if (members(before) == 4 and _portrait(before, slot, name)
                    and _deployed(image, slot)):
                continue
            _place(device, slot, name)
        device.click(lambda a: _support(a) and all(_deployed(a, i) and not _selectable(a, i)
                                                  for i in supports), 'archive_back', (38, 35))
        device.wait(ready, '未确认支援英雄站位')
    image = device.click(ready, 'archive_enter', (640, 655))
    return tuple(_face(image, i)[3:-3, 3:-3].copy() for i in range(4)) if supports else ()

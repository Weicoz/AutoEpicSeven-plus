"""Only fill vacant archive slots, using explicitly named visible heroes. Never replace."""

from tasks.tactical_archive import vision
from tasks.tactical_archive.assets import assets_tactical_archive_party as party

from .labels import label
from .stages import is_preview


def members(image):
    """The preview packs portraits to the left. Distinguish an empty tail from a gap."""
    strip = vision._button(party.ARCHIVE_STARS).image
    count = 0
    for index in range(4):
        x = 137 + index * 86
        score, _ = vision._match(image[670:692, x - 3:x + 64], strip)
        if score > .62:
            if count != index:
                return None
            count += 1
        elif score > .4:
            return None
    return count or None


def vacant_prompt(image):
    return (label(image, (543, 173, 735, 222), '未配置英雄')
            and label(image, (543, 294, 738, 320), '英雄栏位尚有空缺。')
            and label(image, (538, 319, 744, 348), '是否仍要开始战斗？')
            and label(image, (392, 514, 454, 549), '取消'))


def _party(image):
    return (vision._score(image, party.ARCHIVE_PARTY_TITLE) > .92
            and (vision._score(image, party.ARCHIVE_OWN_TAB) > .92
                 or (image[655, 650].min() > 210 and label(image, (633, 637, 781, 688), '我的英雄')))
            and label(image, (59, 12, 177, 57), '战术档案'))


def open_slots(image):
    # A purple plus is the game's positive indication that this is an empty
    # slot. Do not infer vacancies from the absence of a character or a lock.
    template = vision._button(party.ARCHIVE_OPEN_SLOT).image
    points = []
    # Rear, lower, upper, front. Search each lane independently; the formation
    # is not a rectangular grid and shifts with perspective.
    for left, top, right, bottom in ((180, 265, 327, 416), (293, 342, 449, 480),
                                     (280, 165, 438, 338), (395, 251, 554, 412)):
        score, (dx, dy) = vision._match(image[top:bottom, left:right], template)
        if score > .9:
            points.append((left + dx + template.shape[1] // 2, top + dy + template.shape[0] // 2))
    return points


def prepare(device, plan):
    def ready(image):
        return is_preview(image, plan) and members(image) == 4

    # Crossing chapters can keep the previous battlefield dimmed until loading ends.
    image = device.wait(lambda a: is_preview(a, plan) and members(a) is not None,
                        plan.title + ' 对阵与队伍', timeout=45)
    missing = 4 - members(image)
    if missing:
        raise ValueError(f'{plan.title} 缺少 {missing} 位英雄，请先自行编队')
    device.click(ready, 'archive_enter', (640, 655))

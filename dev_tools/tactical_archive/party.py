"""Only fill vacant archive slots, using explicitly named visible heroes. Never replace."""

from tasks.tactical_archive import vision
from tasks.tactical_archive.assets import assets_tactical_archive_party as party

from .labels import label, read_label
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
            and vision._score(image, party.ARCHIVE_OWN_TAB) > .92
            and label(image, (59, 12, 177, 57), '战术档案'))


def _selected(image, name):
    if vision._score(image, party.ARCHIVE_ADD_HERO) <= .9:
        return False
    text = read_label(image, (1027, 248, 1185, 277)).strip()
    if text == name:
        return True
    # Portrait highlights can read as trailing punctuation. Never crop a
    # longer name to an accepted prefix: require both reads to agree.
    right = 1034 + 20 * len(name)
    return (right < 1185 and text == name + '、'
            and label(image, (1027, 248, right, 277), name))


def _candidate(image, name):
    # Only the enlarged row can add a hero. The other rows merely focus it.
    if not _party(image) or vision._score(image, party.ARCHIVE_ADD_HERO) < .9:
        return None
    if _selected(image, name):
        return (958, 282)
    for i in range(-4, 8):
        if i == 0:
            continue
        y = 262 + 60 * i
        if y < 144 or y > 689:
            continue
        # The carousel bends left near the focused row. Exclude the adjacent
        # portrait here; the enlarged name is checked again before adding.
        left = (1051, 1076, 1098)[min(abs(i), 3) - 1]
        if read_label(image, (left, y - 14, left + 138, y + 15)).strip() == name:
            return 1141, y
    return None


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


def _add(device, name, remaining):
    point = None

    def candidate(image):
        nonlocal point
        point = _candidate(image, name)
        return point is not None

    device.wait(candidate, f'我的英雄未看到「{name}」，请先手动编队')
    if point != (958, 282) and device.tap('archive_focus', point) is not True:
        raise RuntimeError('未确认英雄选择')
    device.click(lambda a: _party(a) and _selected(a, name) and not open_slots(a), 'archive_add', (958, 282))

    def ready(image):
        nonlocal point
        if not _party(image) or not _selected(image, name):
            return False
        points = open_slots(image)
        if len(points) != remaining:
            return False
        point = points[0]
        return True

    device.wait(ready, '未确认可编入的空位')
    if device.tap('archive_slot', point) is not True:
        raise RuntimeError('未确认空位选择')
    device.wait(lambda a: _party(a) and not open_slots(a), '编入后未返回档案队')


def prepare(device, plan, heroes):
    def ready(image):
        return is_preview(image, plan) and members(image) == 4

    # Crossing chapters can keep the previous battlefield dimmed until loading ends.
    image = device.wait(lambda a: is_preview(a, plan) and members(a) is not None,
                        plan.title + ' 对阵与队伍', timeout=45)
    missing = 4 - members(image)
    if missing:
        if len(heroes) < missing:
            raise ValueError(f'{plan.title} 缺少 {missing} 位英雄，请先编队或指定 --fill')
        device.click(lambda a: is_preview(a, plan) and members(a) == 4 - missing
                     and vision._score(a, party.ARCHIVE_TEAM) > .9, 'archive_party', (74, 656))
        for i, name in enumerate(heroes[:missing]):
            _add(device, name, missing - i)
        device.click(lambda a: _party(a) and not open_slots(a), 'archive_back', (38, 35))
        # Portraits update before the returning page accepts input. Verify the
        # completed team here and require a new frame for the actual click.
        device.wait(ready, '返回后未确认四人编队')
    device.click(ready, 'archive_enter', (640, 655))

"""Read the Chinese archive list and fixed trial matchup from one 1280×720 RGB frame."""

import cv2

from .labels import label


def _bright(image, rect, text):
    x, y, right, bottom = rect
    white = cv2.inRange(image[y:bottom, x:right], (225, 225, 225), (255, 255, 255))
    return cv2.countNonZero(white) >= 200 and label(image, rect, text)


def _archive(image):
    return image.shape == (720, 1280, 3) and _bright(image, (59, 12, 177, 57), '战术档案')


def chapter_list(image):
    return _archive(image) and _bright(image, (1035, 78, 1171, 112), '记录保管所')


def _row_centers(image):
    # Enabled rows have a gray right chevron. Its center is 12 px below
    # the text baseline's center, independently of scroll and chapter order.
    arrows = cv2.inRange(image[140:, 1233:1255], (90, 90, 90), (255, 255, 255))
    for x, y, w, h, area in cv2.connectedComponentsWithStats(arrows)[2][1:]:
        if not (11 <= w <= 14 and 19 <= h <= 22 and 90 <= area <= 140):
            continue
        arrow = arrows[y:y + h, x:x + w]
        mid = h // 2
        if (arrow[2, 2] and arrow[-3, 2] and arrow[mid, -3]
                and not (arrow[2, -3] or arrow[-3, -3] or arrow[mid, 2])):
            yield 140 + int(y + mid) - 12


def find_row(image, plan):
    """Return the unique enabled title center; never extrapolate offscreen rows."""
    if not chapter_list(image):
        return None
    found = None
    for y in _row_centers(image):
        if y - 16 < 140 or y + 17 > 720:
            continue
        # Ordinary titles are white, special/forbidden titles bright red.
        # Locked rows also have red text, but never an enabled chevron.
        rect = (1006, y - 16, 1138, y + 17)
        if plan.turn_limit is None:
            row = image[y - 16:y + 17, 1006:1138]
            red = cv2.inRange(row, (225, 0, 0), (255, 130, 130))
            matched = cv2.countNonZero(red) >= 200 and label(image, rect, plan.title)
        else:
            matched = _bright(image, rect, plan.title)
        if matched:
            if found is not None:
                return None
            found = (1072, y)
    return found


def is_preview(image, plan):
    """Check the displayed opponent and objective, not unobserved lineup slots."""
    if not (_archive(image) and _bright(image, (525, 85, 756, 126), plan.title)
            and _bright(image, (588, 634, 692, 673), '阅览记录')):
        return False
    # Names are right-aligned. Leave a margin but reject a cropped suffix
    # of a longer hero name, even if that suffix alone would match exactly.
    name = plan.names[plan.lineup['enemies'][0]]
    left = 1246 - 22 * len(name)
    prefix = image[118:138, left - 14:left]
    if cv2.countNonZero(cv2.inRange(prefix, (225, 225, 225), (255, 255, 255))) >= 20:
        return False
    if not (_bright(image, (left, 112, 1256, 146), name)
            or _bright(image, (left - 18, 118, 1255, 170), name)):
        return False
    if plan.turn_limit is None:
        return label(image, (53, 538, 198, 571), '该关卡无任务。', '该关卡无任务')
    return label(image, (60, 572, 212, 603), f'在{plan.turn_limit}回合内完成')

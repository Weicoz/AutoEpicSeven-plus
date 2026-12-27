"""从战斗赛季页进入战术档案；未解锁时只关闭提示。"""

import cv2

from tasks.tactical_archive.assets import assets_tactical_archive_entry as entry

from .labels import label
from .stages import chapter_list

# 国际服简中按实帧核对战斗菜单和选中页签；锁定的卡片标题本身会变灰。
_BATTLE = (59, 12, 129, 57)
_SEASON = (284, 105, 332, 134)
_CARD = (387, 187, 476, 217)
_TITLE = (580, 200, 704, 235)
_REQUIREMENT = (414, 347, 866, 374)
_CLOSE = (602, 469, 680, 491)


def _visible(image, *assets):
    return all(asset.data_buttons['cn'].match_template_color(
        image, similarity=.93, threshold=14) for asset in assets)


def season(image):
    return _visible(image, entry.ARCHIVE_SEASON_TAB) and (
        _visible(image, entry.ARCHIVE_CARD) or oversea_season(image))


def locked(image):
    return _visible(image, entry.ARCHIVE_LOCK_TITLE, entry.ARCHIVE_REQUIREMENT, entry.ARCHIVE_LOCK_CLOSE)


def _pixels(image, rect, low, high=(255, 255, 255)):
    x, y, right, bottom = rect
    return cv2.countNonZero(cv2.inRange(image[y:bottom, x:right], low, high))


def oversea_season(image):
    return (_pixels(image, _SEASON, (45, 110, 170), (160, 220, 255)) >= 200
            and _pixels(image, _SEASON, (220,) * 3) >= 120
            and _pixels(image, _BATTLE, (220,) * 3) >= 200
            and _pixels(image, _CARD, (160,) * 3) >= 200
            and label(image, _BATTLE, '战斗')
            and label(image, _SEASON, '赛季')
            and label(image, _CARD, '战术档案'))


def oversea_locked(image):
    return (_pixels(image, _TITLE, (220,) * 3) >= 1000
            and _pixels(image, _REQUIREMENT, (150,) * 3) >= 1200
            and _pixels(image, _CLOSE, (150,) * 3) >= 100
            and label(image, _TITLE, '战术档案')
            and label(image, _REQUIREMENT, '完成[第6时代Episode第4章]"最后的决战"即可入场。')
            and label(image, _CLOSE, '点击关闭'))


def _tap(device, kind, rect):
    left, top, right, bottom = rect
    if device.tap(kind, ((left + right) // 2, (top + bottom) // 2)) is not True:
        raise RuntimeError(f'{kind} 输入结果不明，停止')


def _wait_page(device, name, **checks):
    # 只使用 wait 接受的那一帧的判定，输入前不重复 OCR。
    page = None

    def matches(image):
        nonlocal page
        page = next((key for key, check in checks.items() if check(image)), None)
        return page is not None

    device.wait(matches, name)
    return page


def open_archive(device, *, preview=None):
    if device.family == 'CN':
        is_season, is_locked = season, locked
    elif device.family == 'OVERSEA':
        is_season, is_locked = oversea_season, oversea_locked
    else:
        raise PermissionError('未知区服，停止战术档案入口操作')

    checks = {'locked': is_locked, 'chapter_list': chapter_list, 'season': is_season}
    if preview is not None and (device.family == 'OVERSEA' or device.cn_trial):
        checks['preview'] = preview
    page = _wait_page(device, '战斗赛季页、战术档案锁定提示、章节列表或指定对阵页', **checks)
    if page == 'season':
        card = entry.ARCHIVE_CARD.data_buttons['cn'].button if device.family == 'CN' else _CARD
        _tap(device, 'archive_card', card)
        page = _wait_page(device, '战术档案锁定提示或章节列表',
                          locked=is_locked, chapter_list=chapter_list)
    if page == 'locked':
        print('战术档案未解锁：须完成第6时代 Episode 第4章「最后的决战」')
        close = entry.ARCHIVE_LOCK_CLOSE.data_buttons['cn'].button if device.family == 'CN' else _CLOSE
        _tap(device, 'archive_lock_close', close)
        device.wait(is_season, '关闭提示后返回赛季页')
    return page

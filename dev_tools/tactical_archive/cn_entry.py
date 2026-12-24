"""国服：从战斗的赛季页核对战术档案资格，不点章节、奖励或主线。"""

import argparse
from pathlib import Path

import cv2

from module.config import server
from tasks.tactical_archive.assets import assets_tactical_archive_entry as entry
from tasks.tactical_archive.engine import EVENT_ID

from .play import Device, _require_current, chapter_list


def _visible(image, *assets):
    return all(asset.data_buttons['cn'].match_template_color(
        image, similarity=.93, threshold=14) for asset in assets)


def season(image):
    return _visible(image, entry.ARCHIVE_SEASON_TAB, entry.ARCHIVE_CARD)


def locked(image):
    return _visible(image, entry.ARCHIVE_LOCK_TITLE, entry.ARCHIVE_REQUIREMENT, entry.ARCHIVE_LOCK_CLOSE)


def _tap(device, kind, asset):
    left, top, right, bottom = asset.data_buttons['cn'].button
    if device.tap(kind, ((left + right) // 2, (top + bottom) // 2)) is not True:
        raise RuntimeError(f'{kind} 输入结果不明，停止')


def probe(device):
    image = device.wait(lambda im: locked(im) or season(im), '国服战斗赛季页或战术档案锁定提示')
    if not locked(image):
        _tap(device, 'archive_card', entry.ARCHIVE_CARD)
        image = device.wait(lambda im: locked(im) or chapter_list(im), '国服战术档案资格提示或章节列表')
    if locked(image):
        print('国服战术档案未解锁：须完成第6时代 Episode 第4章「最后的决战」')
        _tap(device, 'archive_lock_close', entry.ARCHIVE_LOCK_CLOSE)
        device.wait(season, '关闭提示后返回赛季页')
        return 'locked'
    return 'chapter_list'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serial', required=True)
    parser.add_argument('--lock-cli', required=True, type=Path)
    args = parser.parse_args()
    _require_current('CN')
    server.set_lang('cn')
    cv2.setNumThreads(1)
    result = probe(Device(args.serial, args.lock_cli, server_name='CN-Official'))
    print(f'[{EVENT_ID}] 国服入口核对：{result}')
    return 0 if result == 'chapter_list' else 2


if __name__ == '__main__':
    raise SystemExit(main())

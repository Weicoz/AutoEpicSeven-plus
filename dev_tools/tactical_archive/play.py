"""Play the international Chinese archive from the tier 3 chapter 1 matchup page."""

import argparse
import os
import runpy
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import cv2
from adbutils import AdbClient, AdbDevice

from module.config import server
from module.game_info.catalog import aware_time, load_info
from tasks.dungeon.assets.assets_dungeon_episode_battle import (
    EPISODE_BATTLE_CONTROLS_CHECK,
)
from tasks.tactical_archive import vision
from tasks.tactical_archive.assets import assets_tactical_archive_vision as hud
from tasks.tactical_archive.engine import EVENT_ID

from .capture import raw_screenshot
from .chapter_one import ChapterOne, rotations
from .labels import label, read_label


def late_turn(image):
    if vision._score(image, hud.TURN_LABEL) >= .72:
        text = read_label(image, (1191, 74, 1226, 102))
        if len(text) == 2 and text.isascii() and text.isdigit() and not text.startswith('0'):
            return int(text)
    return None


def preview(image):
    return vision.verify_lineup(image) and label(image, (588, 634, 692, 673), '阅览记录', '阅读记录')


def result_menu(image):
    return (vision._score(image, hud.ARCHIVE_RETURN) > .8
            and label(image, (139, 645, 188, 673), '返回')
            and label(image, (1105, 645, 1195, 672), '重新进行'))


def _require_current(family='OVERSEA'):
    # An open calendar window does not qualify another season's assets.
    # Recheck at input time: a run or a retry can straddle the cutoff.
    period = load_info().current('seasonal_battle_content', family, aware_time())
    if period is None or period.event_id != EVENT_ID:
        actual = period.event_id if period else '未开放或未登记'
        raise PermissionError(f'战术档案期次不符：作业 {EVENT_ID}，{family} {actual}，停止输入')


class Device:
    """Use only an already connected foreground game under the caller's lease."""

    def __init__(self, serial, lock_cli, *, server_name='OVERSEA-Play'):
        self.package = server.VALID_SERVER[server_name]
        self.family = server.server_family(server_name)
        self.serial = serial
        self.adb = AdbDevice(AdbClient(host='127.0.0.1', port=5037), serial=serial)
        self.lock_status = runpy.run_path(str(lock_cli))['execute']
        self.agent = os.environ['ORCA_DEVICE_LOCK_AGENT_ID']
        self.pids = None
        self.check()

    def shell(self, command):
        with self.adb.open_transport(timeout=3) as channel:
            channel.send_command('exec:' + command)
            channel.check_okay()
            return channel.read_until_close()

    def check(self):
        now = time.monotonic()
        rc, data = self.lock_status(argparse.Namespace(cmd='status', device=self.serial))
        state, = data['devices']
        if (rc or state['status'] != 'busy' or state['device'] != self.serial
                or state['lock']['agent'] != self.agent or state['remaining_sec'] < 30):
            raise PermissionError('No active device lease')
        self.expiry = now + 3
        foreground = self.shell(f'pidof {self.package}; dumpsys window | grep mCurrentFocus')
        processes, _, window = foreground.partition('\n')
        pids = frozenset(processes.split())
        if (not pids or not all(pid.isdigit() for pid in pids) or self.pids not in (None, pids)
                or f'{self.package}/{server.DICT_PACKAGE_TO_ACTIVITY[self.package]}' not in window):
            raise PermissionError('Game changed or lost focus')
        self.pids = pids

    def screen(self):
        # A lost screenshot is replaceable. An input with a lost reply is not.
        for n in range(3):
            if n or time.monotonic() >= self.expiry:
                self.check()
            self.source = time.monotonic()
            try:
                return raw_screenshot(self.serial, authorized=lambda s: s == self.serial
                                      and time.monotonic() < self.expiry + 1.5)
            except TimeoutError:
                if n == 2:
                    raise

    def tap(self, kind, point):
        self.check()
        _require_current(self.family)
        if self.family == 'CN' and kind not in ('archive_card', 'archive_lock_close'):
            raise PermissionError('国服仅开放战术档案入口核对，未授权战斗控件')
        if time.monotonic() - self.source > 1.5:
            raise TimeoutError('Stale control')
        print(kind, point, flush=True)
        x, y = point
        return self.shell(f'input tap {x} {y} && echo sent').strip() == 'sent'

    def wait(self, matches, name):
        end = time.monotonic() + 15
        while time.monotonic() < end:
            image = self.screen()
            if matches(image) and time.monotonic() - self.source < 1:
                return image
        raise TimeoutError(name)

    def click(self, matches, name, point):
        image = self.wait(matches, name)
        if not self.tap(name, point):
            raise RuntimeError('Unconfirmed input: ' + name)
        return image


def manual(image):
    obs = vision.observe(image, profile=vision.DEFAULT_PROFILE, t_ms=0)
    e = obs['evidence']
    # A cooldown overlay can obscure a skill. Only permit opening the pause
    # menu here; never treat the remaining icon as an actionable skill bar.
    cooldown = (obs['phase'] == 'transition' and obs['turn'] is not None
                and e.get('bar_rejected') == 'icons' and e['icons'][0] > .85
                and e['actor_score'] > .8 and min(e['leads']) > .8
                and vision._score(image, hud.MANUAL_TOGGLE) > .85)
    return ((cooldown or (obs['phase'] == 'manual' and vision.matches_full_bar(obs)))
            and vision._score(image, EPISODE_BATTLE_CONTROLS_CHECK) > .90)


def abandon(device):
    device.click(manual, 'pause', (1241, 33))
    device.click(lambda im: label(im, (610, 173, 670, 205), '暂停')
                 and label(im, (591, 256, 690, 292), '退出战斗', '放弃战斗', '结束战斗', '离开战斗'),
                 'leave', (640, 274))
    device.click(lambda im: label(im, (565, 306, 719, 339), '是否放弃战斗？', '是否放弃战斗?')
                 and label(im, (509, 446, 557, 473), '取消') and label(im, (724, 446, 772, 473), '结束'),
                 'abandon', (748, 460))


def chapter_list(image):
    return (label(image, (59, 12, 177, 57), '战术档案')
            and label(image, (1006, 149, 1138, 182), '三级档案第1章'))


_REASONS = {
    'off_axis_opening': '首回合与所选作业不符', 'actor_or_form': '行动者或形态不符',
    'turn_limit': '超过三星回合上限', 'defeat': '战败结算', 'extra_turn': '作业已结束，仍须行动',
    'insufficient_mana': '变身资源不足', 'skill_unavailable': '所需技能不可用',
    'unconfirmed_action': '上一手未确认已换回合', 'unconfirmed_effect': '技能效果未确认',
    'wrong_selection': '选中技能与请求不符', 'dispatch_failed': '输入结果不明',
    'guard_denied': '当前画面未通过输入校验', 'timeout': '识别或施放超时',
}


def fight(device, jobs):
    _require_current()
    matchup = device.wait(lambda im: preview(im) or chapter_list(im), 'archive')
    if not preview(matchup):
        if not device.tap('chapter', (1072, 165)):
            raise RuntimeError('Unconfirmed chapter selection')
        matchup = device.wait(preview, 'chapter-one preview')
    battle = ChapterOne(matchup, jobs, device.tap, read_turn=late_turn)
    if not device.tap('enter', (640, 655)):
        raise RuntimeError('Unconfirmed entry')
    start = progress = time.monotonic()
    last = message = None
    while time.monotonic() - start < 180:
        image = device.screen()
        now = time.monotonic()
        obs = battle.feed(image, int((now - start) * 1000))
        run = battle.engine
        if run:
            state = (run.completed, run.state, len(run.actions), battle.last_turn)
            if state != last:
                last, progress = state, now
            if (state, battle.waiting) != message:
                message = (state, battle.waiting)
                actor = run.plan.names.get(obs['actor'], '未辨明')
                print(f"{run.plan.name} T{obs['turn']} {actor} 已确认{len(run.confirmations)}手 "
                      f"{run.explanation}；{battle.waiting}", flush=True)
        if battle.outcome:
            if battle.outcome == 'victory':
                return battle
            reason = _REASONS.get(battle.reason, battle.reason)
            if battle.outcome != 'retry':
                raise RuntimeError(f'停止，不重试：{reason}')
            actor = jobs[0][0].names.get(obs['actor'], '未辨明')
            print(f"T{obs['turn']} {actor}：{reason}", flush=True)
            if battle.reason != 'defeat':
                abandon(device)
            return battle
        if (run and obs['phase'] != 'manual' and not obs['evidence'].get('victory_pending')
                and result_menu(image)):
            battle.outcome, battle.reason = 'retry', 'defeat'
            return battle
        if now - progress > (12 if run and run.state in ('selected', 'burn') else 35):
            raise TimeoutError('画面或输入结果未确认，不重开：' + battle.waiting)
    raise TimeoutError('战斗超时，不重开')


def play(device, attempts, selected=None):
    if not 1 <= attempts <= 10:
        raise ValueError('尝试上限应为 1 至 10 局')
    jobs = rotations(selected)
    stats = defaultdict(Counter)
    for n in range(1, attempts + 1):
        print(f'[{EVENT_ID}] 尝试 {n}/{attempts}', flush=True)
        start = time.monotonic()
        battle = fight(device, jobs)
        name = battle.engine.plan.name if battle.engine else '未匹配先手'
        total = stats[name]
        total['尝试'] += 1
        total['耗时秒'] += round(time.monotonic() - start, 2)
        if battle.outcome == 'victory':
            total['胜利'] += 1
            total[{True: '本局三星', False: '本局超限', None: '本局星级未知'}[battle.three_stars]] += 1
            break
        reason = _REASONS.get(battle.reason, battle.reason)
        total[reason] += 1
        if n < attempts:
            print(f'重开：{reason}', flush=True)
            device.click(result_menu, 'return', (164, 659))
        else:
            print(f'尝试次数已耗尽：{reason}', flush=True)
    for name, total in stats.items():
        print(f'[{EVENT_ID}] {name}', '，'.join(f'{k}={v:g}' for k, v in total.items()), flush=True)
    return battle.outcome == 'victory'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serial', required=True)
    parser.add_argument('--lock-cli', required=True, type=Path)
    parser.add_argument('--attempts', type=int, default=5, choices=range(1, 11))
    parser.add_argument('--plan', choices=('round1', 'round2'), help='固定作业；默认按先手选择')
    args = parser.parse_args()
    server.lang = 'global_cn'
    cv2.setNumThreads(1)
    _require_current()
    device = Device(args.serial, args.lock_cli)
    return 0 if play(device, args.attempts, args.plan) else 1


if __name__ == '__main__':
    sys.exit(main())

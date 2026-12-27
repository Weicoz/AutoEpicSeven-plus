"""战术档案：双服简中试用作业，国际服另支持个人策略和游戏内自动战斗。"""

import argparse
import os
import runpy
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import cv2
from adbutils import AdbClient, AdbDevice
from adbutils.errors import AdbTimeout

from module.config import server
from module.game_info.catalog import aware_time, load_info
from tasks.dungeon.assets.assets_dungeon_episode_battle import (
    EPISODE_BATTLE_CONTROLS_CHECK,
)
from tasks.tactical_archive import vision
from tasks.tactical_archive.assets import assets_tactical_archive_vision as hud
from tasks.tactical_archive.engine import EVENT_ID

from .archive_entry import open_archive
from .auto_battle import _opponent, auto_state, run_battle, settlement
from .capture import raw_screenshot
from .chapter_one import ChapterOne, rotations
from .labels import label, read_label
from .party import prepare
from .plan import TIERS, OffAxis, plans
from .rotation import execute
from .stages import chapter_list, find_row, is_preview
from .strategy import resolve_strategy
from .trial import prepare_trial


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
            and label(image, (1091, 638, 1210, 679), '重新进行'))


def _require_current(family='OVERSEA'):
    # An open calendar window does not qualify another season's assets.
    # Recheck at input time: a run or a retry can straddle the cutoff.
    period = load_info().current('seasonal_battle_content', family, aware_time())
    if period is None or period.event_id != EVENT_ID:
        actual = period.event_id if period else '未开放或未登记'
        raise PermissionError(f'战术档案期次不符：作业 {EVENT_ID}，{family} {actual}，停止输入')


class Device:
    """Use only an already connected foreground game under the caller's lease."""

    def __init__(self, serial, lock_cli, *, server_name='OVERSEA-Play', cn_trial=False):
        self.cn_trial = cn_trial
        self.package = server.VALID_SERVER[server_name]
        self.family = server.server_family(server_name)
        _require_current(self.family)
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
        foreground = self.shell(f'pidof {self.package}; dumpsys window | grep mCurrentFocus')
        processes, _, window = foreground.partition('\n')
        pids = frozenset(processes.split())
        if (not pids or not all(pid.isdigit() for pid in pids) or self.pids not in (None, pids)
                or f'{self.package}/{server.DICT_PACKAGE_TO_ACTIVITY[self.package]}' not in window):
            raise PermissionError('Game changed or lost focus')
        self.pids = pids
        self.expiry = now + 3

    def screen(self):
        # A lost screenshot is replaceable. An input with a lost reply is not.
        for n in range(3):
            try:
                if n or time.monotonic() >= self.expiry:
                    self.check()
                self.source = time.monotonic()
                return raw_screenshot(self.serial, authorized=lambda s: s == self.serial
                                      and time.monotonic() < self.expiry + 1.5)
            except (TimeoutError, AdbTimeout):
                if n == 2:
                    raise

    def page_chapters(self, earlier):
        self.check()
        _require_current(self.family)
        if (self.family != 'OVERSEA' and not self.cn_trial) or time.monotonic() - self.source > 1.5:
            raise PermissionError('不允许在当前页面滚动章节')
        start, end = (206, 659) if earlier else (659, 206)
        if self.shell(f'input swipe 1124 {start} 1124 {end} 320 && echo sent').strip() != 'sent':
            raise RuntimeError('未确认章节列表滚动')

    def tap(self, kind, point):
        self.check()
        _require_current(self.family)
        if self.family == 'CN' and not self.cn_trial and kind not in ('archive_card', 'archive_lock_close'):
            raise PermissionError('国服仅开放战术档案入口核对，未授权战斗控件')
        if time.monotonic() - self.source > 1.5:
            raise TimeoutError('Stale control')
        print(kind, point, flush=True)
        x, y = point
        return self.shell(f'input tap {x} {y} && echo sent').strip() == 'sent'

    def wait(self, matches, name, *, timeout=15):
        end = time.monotonic() + timeout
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


def abandon(device, check=manual):
    device.click(check, 'pause', (1241, 33))
    device.click(lambda im: label(im, (610, 173, 670, 205), '暂停')
                 and label(im, (591, 256, 690, 292), '退出战斗', '放弃战斗', '结束战斗', '离开战斗'),
                 'leave', (640, 274))
    device.click(lambda im: label(im, (565, 306, 719, 339), '是否放弃战斗？', '是否放弃战斗?')
                 and label(im, (509, 446, 557, 473), '取消') and label(im, (724, 446, 772, 473), '结束'),
                 'abandon', (748, 460))


_REASONS = {
    'off_axis_opening': '首回合与所选作业不符', 'actor_or_form': '行动者或形态不符',
    'turn_limit': '超过三星回合上限', 'defeat': '战败结算', 'extra_turn': '作业已结束，仍须行动',
    'insufficient_mana': '变身资源不足', 'skill_unavailable': '所需技能不可用',
    'unconfirmed_action': '上一手未确认已换回合', 'unconfirmed_effect': '技能效果未确认',
    'wrong_selection': '选中技能与请求不符', 'dispatch_failed': '输入结果不明',
    'guard_denied': '当前画面未通过输入校验', 'timeout': '识别或施放超时',
}


def fight(device, jobs):
    _require_current(device.family)
    matchup = device.wait(lambda im: preview(im) or chapter_list(im), 'archive')
    if not preview(matchup):
        select_chapter(device, plans(1)[0])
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


def select_chapter(device, plan):
    point = None

    def located(image):
        nonlocal point
        point = find_row(image, plan)
        return point is not None

    image = device.wait(chapter_list, '章节列表')
    if not located(image):
        # One page in either direction covers the fifteen chapter list.
        device.page_chapters(plan.tier in (3, 2) or (plan.tier == 1 and plan.chapter < 3))

    def stable(image):
        previous = point
        return located(image) and point == previous

    device.wait(stable, f'未找到可进入的「{plan.title}」；请核对解锁状态')
    if device.tap('chapter', point) is not True:
        raise RuntimeError('章节选择回执不明，停止')


STAGES = {f'{tier}-{chapter}': (tier, chapter) for tier in TIERS for chapter in (1, 2, 3)}


def stage_jobs(first, last=None, strategy=None):
    indexes = list(STAGES)
    start, stop = indexes.index(first), indexes.index(last or first)
    if stop < start:
        raise ValueError('结束章不能早于起始章')
    if strategy and (start != stop or isinstance(STAGES[first][0], int)):
        raise ValueError('--strategy 只适用于单个特殊或禁忌章节')
    return [resolve_strategy(plans(chapter, tier=tier)[0], strategy)
            for tier, chapter in list(STAGES.values())[start:stop + 1]]


def play_auto(device, first, last=None):
    if device.family != 'OVERSEA':
        raise PermissionError('自动战斗仅支持国际服简中')
    return _native(device, stage_jobs(first, last))


def _native(device, jobs):
    page = open_archive(device, preview=lambda im: is_preview(im, jobs[0]))
    if page == 'locked':
        return 2
    if page == 'chapter_list':
        select_chapter(device, jobs[0])
    for n, job in enumerate(jobs):
        prepare(device, job)
        result = run_battle(device, job)
        if not result.victory:
            return 1
        if n + 1 < len(jobs):
            if not result.next_stage:
                raise RuntimeError('本章已胜利，但没有确认下一场战斗按钮')
            device.click(lambda im, p=job: (current := settlement(im, p)) is not None and current.next_stage,
                         'archive_next', (1144, 657))
    return 0


def guided(device, job, attempts):
    if device.family != 'OVERSEA' and not (device.family == 'CN' and device.cn_trial and job.turn_limit):
        raise PermissionError('国服须显式指定试用作业')
    first = job.tier == 3 and job.chapter == 1
    page = open_archive(device, preview=preview if first else lambda im: is_preview(im, job))
    if page == 'locked':
        return 2
    if first and device.family == 'OVERSEA':
        return 0 if play(device, attempts) else 1
    verified = ()
    for attempt in range(1, attempts + 1):
        print(f'{job.title}：尝试 {attempt}/{attempts}', flush=True)
        if page == 'chapter_list':
            select_chapter(device, job)
        if first:
            device.click(preview, 'enter', (640, 655))
        elif job.turn_limit:
            verified = prepare_trial(device, job, verified)
        else:
            prepare(device, job)
        try:
            result = execute(device, job)
        except OffAxis as exc:
            print(f'偏轴：{exc}', flush=True)
            abandon(device, lambda a: auto_state(a) is False and _opponent(a, job))
            device.wait(result_menu, '放弃战斗结算')
        else:
            print(f'{job.title}：{result}', flush=True)
            if result.victory and result.three_stars is not False:
                return 0 if not job.turn_limit or result.three_stars else 1
        if attempt < attempts:
            device.click(lambda a: result_menu(a) or settlement(a, job) is not None,
                         'return', (164, 659))
            image = device.wait(lambda a: chapter_list(a) or (preview(a) if first else is_preview(a, job)),
                                '重开前确认章节', timeout=45)
            page = 'chapter_list' if chapter_list(image) else 'preview'
    return 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serial', required=True)
    parser.add_argument('--lock-cli', required=True, type=Path)
    parser.add_argument('--attempts', type=int, choices=range(1, 11))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--plan', choices=('round1', 'round2'), help='固定三级第1章作业；默认按先手选择')
    mode.add_argument('--auto', choices=STAGES, help='游戏内自动战斗的起始章，例如 3-2')
    mode.add_argument('--guide', choices=STAGES, help='执行单章作业，普通关使用试用阵容')
    parser.add_argument('--strategy', type=Path, help='特殊或禁忌章节的个人策略 YAML')
    mode.add_argument('--cn-entry', action='store_true', help='只核对国服官服入口和未解锁提示')
    mode.add_argument('--cn-guide', choices=[key for key, (tier, _) in STAGES.items() if isinstance(tier, int)],
                      help='国服官服普通章试用作业，例如 3-1')
    parser.add_argument('--through', choices=STAGES, help='连战至指定章节（含），默认只打起始章')
    args = parser.parse_args()
    if args.through and not args.auto:
        parser.error('--through 只适用于 --auto')
    if args.strategy and not args.guide:
        parser.error('--strategy 须与 --guide 一起使用')
    if args.attempts and (args.cn_entry or args.auto):
        parser.error('--attempts 只适用于作业执行')
    try:
        if args.auto or args.guide or args.cn_guide:
            jobs = stage_jobs(args.auto or args.guide or args.cn_guide, args.through, args.strategy)
    except ValueError as exc:
        parser.error(str(exc))
    cn = args.cn_entry or args.cn_guide
    server.set_lang('cn' if cn else 'global_cn')
    cv2.setNumThreads(1)
    device = Device(args.serial, args.lock_cli, server_name='CN-Official' if cn else 'OVERSEA-Play',
                    cn_trial=bool(args.cn_guide))
    if args.cn_entry:
        return 2 if open_archive(device) == 'locked' else 0
    if args.auto:
        return _native(device, jobs)
    if args.guide or args.cn_guide:
        return guided(device, jobs[0], args.attempts or (5 if jobs[0].turn_limit else 1))
    if open_archive(device, preview=preview) == 'locked':
        return 2
    return 0 if play(device, args.attempts or 5, args.plan) else 1


if __name__ == '__main__':
    sys.exit(main())

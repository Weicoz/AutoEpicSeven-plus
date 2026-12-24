"""Play the international Chinese archive from the tier 3 chapter 1 matchup page."""

import argparse
import os
import runpy
import sys
import time
from functools import cache
from pathlib import Path

import cv2
import onnxruntime as ort
from adbutils import AdbClient, AdbDevice
from pponnxcr.rec import TextRecognizer
from pponnxcr.rec.rec_decoder import CTCLabelDecode
from pponnxcr.utility import get_character_dict, get_model_data

from module.config import server
from tasks.dungeon.assets.assets_dungeon_episode_battle import (
    EPISODE_BATTLE_CONTROLS_CHECK,
)
from tasks.tactical_archive import vision
from tasks.tactical_archive.assets import assets_tactical_archive_vision as hud

from .capture import raw_screenshot
from .chapter_one import ChapterOne, rotations


class _LabelReader(TextRecognizer):
    # The default ONNX worker pool competes with the emulator's ADB transport.
    def __init__(self):
        options = ort.SessionOptions()
        options.intra_op_num_threads = options.inter_op_num_threads = 1
        self.predictor = ort.InferenceSession(get_model_data('zhs', 'rec'), options,
                                             providers=['CPUExecutionProvider'])
        self.input_tensor = self.predictor.get_inputs()[0]
        self.output_tensors = None
        self.rec_image_shape = [3, 48, 320]
        self.rec_batch_num = 1
        self.postprocess_op = CTCLabelDecode(character_dict=get_character_dict('zhs'))


@cache
def _recognizer():
    return _LabelReader()


def label(image, rect, *expected):
    x, y, right, bottom = rect
    results, _ = _recognizer()([cv2.cvtColor(image[y:bottom, x:right], cv2.COLOR_RGB2BGR)])
    text, score = results[0]
    return score >= .8 and text.replace(' ', '') in expected


def late_turn(image):
    if vision._score(image, hud.TURN_LABEL) >= .78 and label(image, (1191, 74, 1226, 102), '10'):
        return 10
    return None


def preview(image):
    return vision.verify_lineup(image) and label(image, (588, 634, 692, 673), '阅览记录', '阅读记录')


def result_menu(image):
    return (vision._score(image, hud.ARCHIVE_RETURN) > .8
            and label(image, (139, 645, 188, 673), '返回')
            and label(image, (1105, 645, 1195, 672), '重新进行'))


class Device:
    """Use only an already connected foreground game under the caller's lease."""

    def __init__(self, serial, lock_cli):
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
        foreground = self.shell('pidof com.stove.epic7.google; dumpsys window | grep mCurrentFocus')
        processes, _, window = foreground.partition('\n')
        pids = frozenset(processes.split())
        if (not pids or not all(pid.isdigit() for pid in pids) or self.pids not in (None, pids)
                or 'com.stove.epic7.google/kr.supercreative.epic7.AppActivity' not in window):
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


def fight(device, jobs):
    matchup = device.wait(lambda im: preview(im) or chapter_list(im), 'archive')
    if not preview(matchup):
        if not device.tap('chapter', (1072, 165)):
            raise RuntimeError('Unconfirmed chapter selection')
        matchup = device.wait(preview, 'chapter-one preview')
    battle = ChapterOne(matchup, jobs, device.tap, read_turn=late_turn)
    if not device.tap('enter', (640, 655)):
        raise RuntimeError('Unconfirmed entry')
    start = progress = time.monotonic()
    last = None
    while time.monotonic() - start < 180:
        image = device.screen()
        now = time.monotonic()
        obs = battle.feed(image, int((now - start) * 1000))
        run = battle.engine
        if run:
            state = (run.completed, run.state, len(run.actions))
            if state != last:
                last, progress = state, now
                print('turn', obs['turn'], obs['actor'], 'confirmed', len(run.confirmations), run.state, flush=True)
        if battle.outcome:
            print(battle.outcome, battle.reason, 'turn', obs['turn'], 'elapsed', round(now - start, 2), flush=True)
            if battle.outcome == 'victory':
                return True
            if battle.outcome != 'retry':
                raise RuntimeError(battle.reason)
            abandon(device)
            return False
        if run and obs['phase'] != 'manual' and result_menu(image):
            print('defeat', flush=True)
            return False
        if now - progress > (12 if run and run.state in ('selected', 'burn') else 35):
            if manual(image):
                print('retry: stalled at', battle.waiting, 'turn', obs['turn'], obs['actor'],
                      'targets', list(obs['targets']), 'souls', obs['resource'].get('souls'),
                      'burn', obs.get('soulburn_available'), 'face', obs['evidence'].get('charlotte_score'),
                      flush=True)
                abandon(device)
                return False
            raise TimeoutError('No confirmed control: ' + battle.waiting)
    raise TimeoutError('Battle deadline')


def play(device, attempts):
    jobs = rotations()
    for n in range(attempts):
        print('attempt', n + 1, '/', attempts, flush=True)
        if fight(device, jobs):
            return True
        if n + 1 < attempts:
            device.click(result_menu, 'return', (164, 659))
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serial', required=True)
    parser.add_argument('--lock-cli', required=True, type=Path)
    parser.add_argument('--attempts', type=int, default=5, choices=range(1, 11))
    args = parser.parse_args()
    server.lang = 'global_cn'
    cv2.setNumThreads(1)
    device = Device(args.serial, args.lock_cli)
    return 0 if play(device, args.attempts) else 1


if __name__ == '__main__':
    sys.exit(main())

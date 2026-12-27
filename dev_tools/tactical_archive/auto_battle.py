"""International archive: use the game's auto AI, never infer skill taps from a guide."""

import time
from dataclasses import dataclass

from tasks.base.assets.assets_base_popup import (
    NETWORK_ERROR_ABNORMAL,
    NETWORK_ERROR_DISCONNECT,
)
from tasks.dungeon.assets.assets_dungeon_action import AUTO_COMBAT_ENEMY_SELECT
from tasks.dungeon.assets.assets_dungeon_episode_battle import (
    EPISODE_BATTLE_CONTROLS_CHECK,
)
from tasks.dungeon.assets.assets_dungeon_state import (
    AUTO_COMBAT_SKILL_CLOSED,
    AUTO_COMBAT_SKILL_OPENED,
)
from tasks.tactical_archive import vision
from tasks.tactical_archive.assets import assets_tactical_archive_vision as hud

from .labels import label, read_label
from .party import vacant_prompt


@dataclass(frozen=True)
class Result:
    victory: bool
    turn: int | None
    three_stars: bool | None
    next_stage: bool


def _opponent(image, plan):
    if plan.tier == 3 and plan.chapter == 1:
        return min(vision._score(image, lead) for lead in (hud.LEAD_PSYCHE, hud.LEAD_CHARLOTTE)) > .78
    name = plan.names[plan.lineup['enemies'][0]]
    return (label(image, (690, 4, 870, 38), name)
            or label(image, (688, 5, 700 + len(name) * 19, 35), name)
            or label(image, (682, 4, 710 + len(name) * 19, 32), name))


def _turn(image):
    if vision._score(image, hud.TURN_LABEL) < .72:
        return None
    text = read_label(image, (1191, 74, 1226, 102))
    if text.isascii() and text.isdigit() and not text.startswith('0') and len(text) <= 2:
        return int(text)
    digit, score, _ = vision._digit(image[76:100, 1199:1219], vision._TURNS)
    return digit if score >= .9 else None


def settlement(image, plan):
    if vision._score(image, hud.ARCHIVE_RETURN) < .82 or not label(image, (139, 645, 188, 673), '返回'):
        return None
    if not _opponent(image, plan):
        return None
    advance = label(image, (1091, 638, 1210, 679), '下一场战斗')
    # The final archive has only Return, even on defeat. Require the
    # no-objective line as well as the result banner for that layout.
    if (not advance and not label(image, (1091, 638, 1210, 679), '重新进行')
            and (plan.turn_limit is not None
                 or not label(image, (566, 488, 713, 525), '该关卡无任务。', '该关卡无任务'))):
        return None
    victory = vision._score(image, hud.ARCHIVE_VICTORY) >= .82
    if not victory and not label(image, (457, 196, 828, 291), 'DEFEAT'):
        return None
    turn = _turn(image)
    stars = None
    # The objective was checked before entry. Sparkles obscure the result
    # text and old checkmarks persist even on a slower replay.
    if victory and plan.turn_limit and turn is not None:
        stars = turn <= plan.turn_limit
    return Result(victory, turn, stars, victory and advance)


def auto_state(image):
    """Only positive HUD evidence. The spinning auto icon sometimes looks stationary."""
    if (vision._score(image, hud.VERSUS) < .78 or vision._score(image, hud.TURN_LABEL) < .78
            or vision._score(image, EPISODE_BATTLE_CONTROLS_CHECK) < .86):
        return None
    target = vision._score(image, AUTO_COMBAT_ENEMY_SELECT, 12)
    # An ally can already be dead when the first manual turn arrives.
    # The rightmost portrait therefore isn't always a usable indicator.
    skill = 0
    for marker in (AUTO_COMBAT_SKILL_OPENED, AUTO_COMBAT_SKILL_CLOSED):
        button = vision._button(marker)
        x, y, u, v = button.area
        for shift in (0, 78, 156, 234):
            region = image[y - 6:v + 6, x - shift - 6:u - shift + 6]
            skill = max(skill, vision._match(region, button.image)[0])
            if target > .87 and skill > .86:
                return True
    # Taunt can leave just one badge. Its height follows the hero; unlike
    # the manual plan we need no slot/target identity to enable the game AI.
    if (max(target, skill) < .7 and vision._score(image, hud.MANUAL_TOGGLE) > .94
            and any(vision._match(image[125:542, 687:1201], vision._button(t).image)[0] > .9
                    for t in vision._BADGES)):
        return False
    return None


def _network_overlay(image):
    # Dimmed result controls can still correlate. Check the overlay first,
    # without reusing offsets from another task or clicking a login dialog.
    for asset in (NETWORK_ERROR_DISCONNECT, NETWORK_ERROR_ABNORMAL):
        for button in asset.data_buttons['global_cn']:
            x, y, u, v = button.search
            if vision._match(image[y:v, x:u], button.image)[0] > .9:
                if asset is NETWORK_ERROR_DISCONNECT:
                    raise ConnectionError('服务器连接中断，停止战术档案，不重新登录')
                return True
    return False


def _retry_visible(image):
    return (label(image, (504, 305, 779, 341), '网络连接异常，请重新连接。')
            and label(image, (588, 426, 696, 464), '点击重试'))


def run_battle(device, plan, *, timeout=360):
    """Called just after confirmed entry. Never toggle a second time, even on a slow response."""
    start = time.monotonic()
    requested = None
    finishing = None
    network_since = None
    retried = False
    running = False
    while time.monotonic() - start < timeout:
        image = device.screen()
        if _network_overlay(image):
            if network_since is None:
                network_since = time.monotonic()
            if not retried and time.monotonic() - network_since >= 3 and _retry_visible(image):
                if device.tap('archive_network_retry', (640, 450)) is not True:
                    raise RuntimeError('网络重试回执不明，不重复点击')
                retried = True
            if time.monotonic() - network_since > 15:
                raise ConnectionError('网络提示持续未解除，停止操作')
            continue
        network_since = None
        result = settlement(image, plan)
        if result is not None:
            # The return button can become readable before the final counter.
            # Once settlement starts, never treat the old battlefield as live.
            if finishing is None:
                finishing = time.monotonic()
            if result.turn is None and time.monotonic() - finishing < 3:
                continue
            outcome = '胜利' if result.victory else '战败'
            if result.victory and plan.turn_limit:
                outcome += {True: '，本局三星', False: '，超过三星上限', None: '，本局星级未知'}[result.three_stars]
            turn = result.turn or '未知'
            print(f'{plan.title}：{outcome}，回合={turn}，耗时 {time.monotonic() - start:.1f}s',
                  flush=True)
            return result
        if running or finishing is not None:
            continue
        if requested is None and vacant_prompt(image):
            if device.tap('archive_cancel_vacancy', (423, 531)) is not True:
                raise RuntimeError('取消空队提示回执不明')
            raise RuntimeError('英雄栏位尚有空缺，已取消，未更改今日弹窗偏好')
        state = auto_state(image)
        if state is True and _opponent(image, plan):
            print(f'{plan.title}：已确认游戏自动战斗', flush=True)
            running = True
        elif requested is not None:
            if time.monotonic() - requested > 30:
                raise TimeoutError('未确认自动战斗已开启，不重复切换')
        elif state is False and _opponent(image, plan):
            if device.tap('archive_auto', (1127, 33)) is not True:
                raise RuntimeError('自动战斗开关回执不明，停止')
            requested = time.monotonic()
        elif time.monotonic() - start > 100:
            raise TimeoutError('未识别本章对手和战斗控件，不点击')
    raise TimeoutError('本章未确认结算，停止输入')

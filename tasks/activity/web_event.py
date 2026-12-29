"""Fail-closed generic Web Event (通用网页活动) free energy claimer.

Strictly zero-spend and fail-closed:
- Pure boundary layer for sidebar tab classification and content-ROI claim button filtering.
- Hard coordinate ROI: only clicks claim buttons inside the right-hand WebView content area.
- Allowlist claim verbs only, explicitly rejecting claimed/in-progress states and any
  same-row or self spend/external-link blacklist keywords.
- Never calls ``handle_popup_confirm()``, ``ui_goto()``, or ``ui_additional()``.
- Cancels any ``POPUP_CANCEL`` / unexpected ``POPUP_CONFIRM`` / spend popup via cancel only,
  raising ``RequestHumanTakeover`` if undismissable.
- Checks ``device.app_current()`` after every click; external app escape triggers bounded
  BACK recovery + immediate abort (or ``RequestHumanTakeover`` if recovery fails).
- Daily idempotent completion marker keyed by server family & server reset time; never
  written on crash, external escape, timeout, load failure, or spend-popup block.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from module.base.button import Button, ButtonWrapper, ClickButton
from module.base.timer import Timer
from module.config import server
from module.config.utils import get_server_last_update, server_time_offset
from module.exception import RequestHumanTakeover
from module.logger import logger
from module.ocr.language import resolve_ocr_lang
from module.ocr.ocr import Ocr, OcrWhiteLetterOnComplexBackground
from tasks.activity.assets.assets_activity_common import COMMON_ACTIVITY_LIST
from tasks.base.assets.assets_base_page import BACK, MAIN_GOTO_COMMON_ACTIVITY
from tasks.base.assets.assets_base_popup import (
    POPUP_CANCEL,
    POPUP_CONFIRM,
    TOUCH_TO_CLOSE,
)
from tasks.base.page import page_common_activity
from tasks.base.ui import UI

MAX_TABS_PER_RUN = 3
MAX_CLICKS_PER_RUN = 8
MAX_REWARD_ACK_CLICKS_PER_RUN = MAX_CLICKS_PER_RUN
MAX_SCROLLS_PER_TAB = 2
MAX_SIDEBAR_HEADER_SCROLL_UP = 2
MAX_SIDEBAR_HEADER_SCROLL_DOWN = 1
TAB_TIMEOUT_SECONDS = 30.0
WEBVIEW_LOAD_TIMEOUT_SECONDS = 15.0

DEFAULT_CONTENT_ROI: tuple[int, int, int, int] = (275, 68, 1260, 705)
SIDEBAR_X_MAX = 265
SIDEBAR_Y_MIN = 66
SAME_ROW_DY_LIMIT = 48
VERTICAL_CARD_DY_MAX = 150
TALL_CARD_DY_MAX = 220
VERTICAL_CARD_DX_MAX = 180
CONTENT_CONTEXT_X_MARGIN = 20

POPUP_TEXT_AREA: tuple[int, int, int, int] = (260, 100, 1020, 620)
BACK_FALLBACK_BUTTON = ClickButton((23, 19, 66, 54), name="WebEventBackFallback")

WEB_EVENT_CHECKED_PATH_PREFIX = (
    "SpecialActivity.ActivityRuntime.CheckedEvents.web_event_energy.LastChecked"
)
GAME_PACKAGE_PREFIXES = ("com.stove.epic7", "com.smilegate.epic7")

_PUNCT_RE = re.compile(r"[\s!！?？.。:：;；,，·•\-—_()（）\[\]【】<>《》'\"“”‘’]+")

SPECIAL_EVENT_GROUP_HEADERS = frozenset({
    "特别活动",
    "特別活動",
    "specialevent",
    "specialevents",
})

MANAGED_ACTIVITY_KEYWORDS = (
    "应援任务",
    "應援任務",
    "supportreward",
    "完成记录",
    "完成記錄",
    "completionrecord",
    "史诗之路",
    "史詩之路",
    "epicpath",
    "王宫女仆的日常",
    "王宮女僕的日常",
    "王宫女仆",
    "王宮女僕",
    "royalmaid",
    "共度温暖冬日",
    "共度溫暖冬日",
    "与倪尔一起温暖过冬",
    "與倪爾一起溫暖過冬",
    "warmwinter",
    "倪尔的礼物兑换所",
    "倪爾的禮物兌換所",
    "礼物兑换所",
    "禮物兌換所",
    "铁匠阿蒂娜养成记",
    "鐵匠阿蒂娜養成記",
    "铁匠阿蒂娜",
    "鐵匠阿蒂娜",
    "artena",
    "事件手册",
    "事件手冊",
    "阿莲西雅",
    "阿蓮西雅",
    "alenciahandbook",
    "史诗通行券",
    "史詩通行券",
    "epicpass",
    "胡奇商店",
    "胡奇",
    "huche",
    "助继承者重启冒险",
    "助繼承者重啟冒險",
)

SIDEBAR_HEADER_EXACT = frozenset({
    "活动",
    "活動",
    "event",
    "events",
    "常驻活动",
    "常駐活動",
    "特别活动",
    "特別活動",
    "specialevent",
    "specialevents",
})

SIDEBAR_BLACKLIST_RE = re.compile(
    r"公告|维护|維護|更新|商店|商城|网页商店|網頁商店|礼包|禮包|充值|儲值|"
    r"问卷|問卷|隐私|隱私|条款|條款|stove|社区|社區|客服|兑换所|兌換所|"
    r"卡池|召唤|召喚|概率|機率|"
    r"notice|maintenance|update|shop|store|webshop|pack|top-?up|survey|"
    r"privacy|terms|community|exchange|summon|gacha|rate",
    re.IGNORECASE,
)

SIDEBAR_NOISE_PREFIX_RE = re.compile(r"^(?:剩余|剩餘|remaining|\d+天|\d+小时|\d+小時)", re.IGNORECASE)

CLAIM_VERB_ALLOWLIST = frozenset({
    "领取",
    "領取",
    "获取",
    "獲取",
    "全部领取",
    "全部領取",
    "接收",
    "领取奖励",
    "領取獎勵",
    "领取行动力",
    "領取行動力",
    "领取体力",
    "領取體力",
    "签到",
    "簽到",
    "claim",
    "claimall",
    "receive",
    "get",
})

CLAIM_REJECT_STATE_KEYWORDS = (
    "已领取",
    "已領取",
    "已完成",
    "已获得",
    "已獲得",
    "已签到",
    "已簽到",
    "进行中",
    "進行中",
    "未达成",
    "未達成",
    "claimed",
    "completed",
    "received",
    "inprogress",
    "notcompleted",
)

SAFE_ENERGY_TASK_EXEMPT_RE = re.compile(
    r"[（(]?\s*(?:商店消费除外|商店消費除外|excluding\s+shop\s+purchases?)\s*[）)]?"
    r"|(?:消耗|花费|花費)\s*(?:折合)?\s*\d*\s*点?\s*的?\s*"
    r"(?:行动力|行動力|体力|體力|能量|光谱核心|光譜核心)"
    r"(?:\s*[/／、,，]\s*(?:行动力|行動力|体力|體力|能量|光谱核心|光譜核心))*"
    r"|(?:spend|consume|use)\s+\d*\s*(?:energy|stamina)",
    re.IGNORECASE,
)

FORBIDDEN_CLAIM_BLACKLIST_RE = re.compile(
    r"购买|購買|充值|儲值|礼包|禮包|商店|商城|天空石|钻石|鑽石|付费|付費|氪金|"
    r"月卡|通行证|通行證|升级|升級|解锁|解鎖|消耗|花费|花費|消费|消費|生命之叶|生命之葉|"
    r"叶子|葉子|魔罗戈拉|魔羅戈拉|召唤|召喚|前往|外部|浏览器|瀏覽器|stove|"
    r"兑换所|兌換所|兑换|兌換|支付|付款|特惠|超值|折扣|首充|¥|￥|\$|\d+\s*元|"
    r"金币|金幣|书签|書籤|神秘|"
    r"公告|问卷|問卷|隐私|隱私|条款|條款|注销|註銷|退出登录|退出登錄|登录|登錄|"
    r"绑定|綁定|分享|下载|下載|更新|http|www\.|"
    r"discord|youtube|twitter|facebook|instagram|line\.me|page\.onstove|"
    r"buy|purchase|shop|store|skystone|pay|top-?up|external|browser|survey|"
    r"privacy|terms|delete\s*account|logout|go\s*to|"
    r"exchange|redeem|rmb|usd|gold|bookmark|mystic|diamond|pack|bundle|"
    r"leif|molagora|cost|spend",
    re.IGNORECASE,
)

SAFE_REWARD_POPUP_HINTS = (
    "已发放至邮箱",
    "已发送至邮箱",
    "已發放至郵箱",
    "已發送至郵箱",
    "已发放至信箱",
    "已发送至信箱",
    "已發放至信箱",
    "已發送至信箱",
    "领取成功",
    "領取成功",
    "senttoyourmailbox",
    "senttomailbox",
    "deliveredtomailbox",
    "rewardclaimed",
    "rewardreceived",
)

POPUP_CANCEL_BUTTON_LABELS = frozenset({
    "取消",
    "关闭",
    "關閉",
    "返回",
    "cancel",
    "close",
    "back",
    "no",
})

POPUP_NEGATIVE_BUTTON_LABELS = POPUP_CANCEL_BUTTON_LABELS | frozenset({
    "否",
})

POPUP_SAFE_ACK_LABELS = frozenset({
    "确认",
    "确定",
    "確認",
    "確定",
    "ok",
    "confirm",
})

FORBIDDEN_POPUP_ACTION_EXACT = frozenset({
    "确认",
    "确定",
    "確認",
    "確定",
    "ok",
    "confirm",
    "yes",
    "是",
    "继续",
    "繼續",
    "continue",
    "proceed",
    "同意",
    "agree",
    "购买",
    "購買",
    "buy",
    "purchase",
    "支付",
    "付款",
    "pay",
    "充值",
    "儲值",
    "前往",
    "goto",
    "解锁",
    "解鎖",
    "unlock",
    "兑换",
    "兌換",
    "exchange",
    "redeem",
    "打开",
    "打開",
    "open",
})

FORBIDDEN_POPUP_ACTION_RE = re.compile(
    r"^(?:确认|确定|確認|確定|立即|马上|馬上|前往|点击|點擊)?"
    r"(?:前往|跳转|跳轉|打开|打開|继续|繼續|确认|确定|確認|確定)$"
    r"|^(?:确认|确定|確認|確定|立即|马上|馬上|前往|点击|點擊)?"
    r"(?:购买|購買|支付|付款|充值|儲值|解锁|解鎖|兑换|兌換)(?:$|[\s¥￥$\d\w\u4e00-\u9fff]{1,12}$)"
    r"|^前往(?:商店|商城|充值|购买|購買|支付|外部|浏览器|瀏覽器|网页|網頁|兑换|兌換|页面|頁面)"
    r"|^(?:confirm|go\s*to|proceed|continue|open)"
    r"(?:\s*(?:now|purchase|payment|order|link|shop|store))?$"
    r"|^(?:buy|purchase|pay|top-?up|unlock|redeem|exchange)"
    r"(?:\s+[\S ]{1,20}|\s*[¥￥$]\d+(?:\.\d+)?)?$",
    re.IGNORECASE,
)

STRONG_WEBVIEW_MODAL_CONFIRM_RE = re.compile(
    r"是否.*(?:消耗|购买|購買|支付|付款|充值|儲值|解锁|解鎖|兑换|兌換|前往|跳转|跳轉|离开|離開|升级|升級|注销|註銷)"
    r"|确定要|確定要|确认要|確認要|确认购买|確認購買|确认支付|確認支付"
    r"|将消耗|將消耗|立即支付|跳转至外部|跳轉至外部|即将离开|即將離開|离开游戏|離開遊戲"
    r"|are\s+you\s+sure|confirm\s+purchase|confirm\s+payment|proceed\s+to|leave\s+the\s+game|open\s+external",
    re.IGNORECASE,
)

TALL_CARD_SPEND_RE = re.compile(
    r"¥|￥|\$|\d+\s*元|天空石|钻石|鑽石|礼包|禮包|充值|儲值|特惠|首充|支付|付费|付費"
    r"|skystone|diamond|pack|bundle|top-?up|pay",
    re.IGNORECASE,
)

_OCR_AREA_BUTTONS: dict[tuple[tuple[int, int, int, int], str], ButtonWrapper] = {}


def _get_ocr_area_button(area: tuple[int, int, int, int], name: str) -> ButtonWrapper:
    key = (area, name)
    wrapper = _OCR_AREA_BUTTONS.get(key)
    if wrapper is None:
        btn = Button(file="", area=area, search=area, color=(0, 0, 0), button=area)
        wrapper = ButtonWrapper(name=name, share=btn)
        _OCR_AREA_BUTTONS[key] = wrapper
    return wrapper


@dataclass(frozen=True)
class WebEventTab:
    """Candidate web-event tab detected in the left activity sidebar."""

    text: str
    normalized_text: str
    box: tuple[int, int, int, int]

    @property
    def cx(self) -> float:
        return (self.box[0] + self.box[2]) / 2.0

    @property
    def cy(self) -> float:
        return (self.box[1] + self.box[3]) / 2.0


@dataclass(frozen=True)
class WebEventClaimButton:
    """Verified safe free-claim button inside the WebView content ROI."""

    text: str
    normalized_text: str
    box: tuple[int, int, int, int]

    @property
    def cx(self) -> float:
        return (self.box[0] + self.box[2]) / 2.0

    @property
    def cy(self) -> float:
        return (self.box[1] + self.box[3]) / 2.0


def normalize_web_event_text(text: str | None) -> str:
    """Strip whitespace/punctuation and lowercase text for deterministic matching."""
    return _PUNCT_RE.sub("", str(text or "")).lower()


def contains_forbidden_web_event_text(
    text: str | None,
    *,
    allow_energy_task_exemption: bool = True,
) -> bool:
    """Return True if raw or normalized text hits any spend/external blacklist keyword."""
    raw = str(text or "")
    if not raw.strip():
        return False
    cleaned = SAFE_ENERGY_TASK_EXEMPT_RE.sub(" ", raw) if allow_energy_task_exemption else raw
    if not cleaned.strip():
        return False
    if FORBIDDEN_CLAIM_BLACKLIST_RE.search(cleaned):
        return True
    normalized = normalize_web_event_text(cleaned)
    return bool(normalized and FORBIDDEN_CLAIM_BLACKLIST_RE.search(normalized))


def _extract_ocr_item(item: Any) -> tuple[str, tuple[int, int, int, int]] | None:
    """Normalize OCR item shapes (BoxedResult, dict, or (text, box) tuple)."""
    if item is None:
        return None
    if isinstance(item, dict):
        text = item.get("ocr_text")
        if text is None:
            text = item.get("text", "")
        box = item.get("box")
        if box is None:
            box = item.get("bbox")
        if box is None:
            box = item.get("area")
    elif isinstance(item, (tuple, list)) and len(item) == 2:
        text, box = item
    else:
        text = getattr(item, "ocr_text", None)
        if text is None:
            text = getattr(item, "text", "")
        box = getattr(item, "box", None)
        if box is None:
            box = getattr(item, "area", None)
    text_str = str(text or "").strip()
    if not text_str or box is None or len(box) != 4:
        return None
    try:
        x1, y1, x2, y2 = (int(box[0]), int(box[1]), int(box[2]), int(box[3]))
    except (TypeError, ValueError):
        return None
    if x2 <= x1 or y2 <= y1:
        return None
    return text_str, (x1, y1, x2, y2)


def _is_managed_activity_tab(normalized_text: str) -> bool:
    if not normalized_text or normalized_text in SIDEBAR_HEADER_EXACT:
        return True
    return any(keyword in normalized_text for keyword in MANAGED_ACTIVITY_KEYWORDS)


def has_special_event_sidebar_header(rows: Sequence[Any]) -> bool:
    """Return True when the left sidebar contains a ``特别活动`` / ``Special Event`` header."""
    for row in rows:
        parsed = _extract_ocr_item(row)
        if parsed is None:
            continue
        text, box = parsed
        cx = (box[0] + box[2]) / 2.0
        cy = (box[1] + box[3]) / 2.0
        if cx > SIDEBAR_X_MAX or cy < SIDEBAR_Y_MIN:
            continue
        if normalize_web_event_text(text) in SPECIAL_EVENT_GROUP_HEADERS:
            return True
    return False


def classify_web_event_sidebar_tabs(
    rows: Sequence[Any],
    *,
    max_tabs: int = MAX_TABS_PER_RUN,
) -> list[WebEventTab]:
    """Select safe candidate web-event tabs from left-sidebar OCR rows.

    - Fail-closed: requires a visible ``特别活动`` / ``特別活動`` / ``Special Event``
      section header and only considers entries strictly below it. When the header
      is absent, returns an empty list rather than falling back to permanent/side
      story banners above it.
    - Excludes fixed activities handled by dedicated workers and all blacklisted
      tabs (notices, shops, top-ups, surveys, STOVE, exchanges, gacha, etc.).
    - Caps results at ``max_tabs`` (default ``MAX_TABS_PER_RUN = 3``).
    """
    if max_tabs <= 0:
        return []

    sidebar_items: list[tuple[str, str, tuple[int, int, int, int]]] = []
    for row in rows:
        parsed = _extract_ocr_item(row)
        if parsed is None:
            continue
        text, box = parsed
        cx = (box[0] + box[2]) / 2.0
        cy = (box[1] + box[3]) / 2.0
        if cx > SIDEBAR_X_MAX or cy < SIDEBAR_Y_MIN:
            continue
        normalized = normalize_web_event_text(text)
        if not normalized:
            continue
        sidebar_items.append((text, normalized, box))

    sidebar_items.sort(key=lambda item: (item[2][1], item[2][0]))

    header_y: int | None = None
    for _, normalized, box in sidebar_items:
        if normalized in SPECIAL_EVENT_GROUP_HEADERS:
            header_y = box[1]
            break

    if header_y is None:
        return []

    candidates_source = [item for item in sidebar_items if item[2][1] > header_y]

    tabs: list[WebEventTab] = []
    seen_labels: set[str] = set()
    for text, normalized, box in candidates_source:
        if normalized in seen_labels:
            continue
        if len(normalized) < 2 or normalized.isdigit():
            continue
        if SIDEBAR_NOISE_PREFIX_RE.search(normalized):
            continue
        if _is_managed_activity_tab(normalized):
            continue
        if SIDEBAR_BLACKLIST_RE.search(text) or SIDEBAR_BLACKLIST_RE.search(normalized):
            continue
        seen_labels.add(normalized)
        tabs.append(WebEventTab(text=text, normalized_text=normalized, box=box))
        if len(tabs) >= max_tabs:
            break
    return tabs


def find_safe_web_event_claim_buttons(
    ocr_results: Sequence[Any],
    content_roi: tuple[int, int, int, int] = DEFAULT_CONTENT_ROI,
) -> list[WebEventClaimButton]:
    """Return safe, allowlisted claim buttons inside ``content_roi``.

    Enforces:
    1. Button center strictly inside ``content_roi``.
    2. Explicit rejection of already-claimed / in-progress states.
    3. Exact normalized match against ``CLAIM_VERB_ALLOWLIST``.
    4. Zero blacklist hits on button text itself, on any WebView context OCR
       within ``|dy| <= 48px`` (same row), or within a vertical card neighborhood
       directly above the button (``0 < btn_cy - other_cy <= 150px`` with
       horizontal overlap or ``|dx| <= 180px``).
    """
    rx1, ry1, rx2, ry2 = content_roi
    parsed_items: list[tuple[str, str, tuple[int, int, int, int], float, float]] = []
    for item in ocr_results:
        parsed = _extract_ocr_item(item)
        if parsed is None:
            continue
        text, box = parsed
        normalized = normalize_web_event_text(text)
        if not normalized:
            continue
        cx = (box[0] + box[2]) / 2.0
        cy = (box[1] + box[3]) / 2.0
        parsed_items.append((text, normalized, box, cx, cy))

    context_x_min = rx1 - CONTENT_CONTEXT_X_MARGIN
    safe_buttons: list[WebEventClaimButton] = []
    for text, normalized, box, cx, cy in parsed_items:
        if not (rx1 <= cx <= rx2 and ry1 <= cy <= ry2):
            continue
        if any(state in normalized for state in CLAIM_REJECT_STATE_KEYWORDS):
            continue
        if normalized not in CLAIM_VERB_ALLOWLIST:
            continue
        if contains_forbidden_web_event_text(text, allow_energy_task_exemption=False):
            continue

        bx1, _, bx2, _ = box
        context_blocked = False
        for other_text, other_norm, other_box, other_cx, other_cy in parsed_items:
            if other_cx < context_x_min:
                continue
            same_row = abs(other_cy - cy) <= SAME_ROW_DY_LIMIT
            ox1, _, ox2, _ = other_box
            horizontal_overlap = ox1 <= bx2 and ox2 >= bx1
            above_card = (
                SAME_ROW_DY_LIMIT < (cy - other_cy) <= VERTICAL_CARD_DY_MAX
                and (horizontal_overlap or abs(other_cx - cx) <= VERTICAL_CARD_DX_MAX)
                and other_norm not in ("前往", "goto")
            )
            if (same_row or above_card) and contains_forbidden_web_event_text(
                other_text, allow_energy_task_exemption=True
            ):
                context_blocked = True
                break
            tall_card_above = (
                0 < (cy - other_cy) <= TALL_CARD_DY_MAX and horizontal_overlap
            )
            if tall_card_above and TALL_CARD_SPEND_RE.search(other_text):
                context_blocked = True
                break
        if context_blocked:
            continue

        safe_buttons.append(
            WebEventClaimButton(text=text, normalized_text=normalized, box=box)
        )

    safe_buttons.sort(key=lambda btn: (btn.cy, btn.cx))
    return safe_buttons


def _checked_storage_path(config) -> str:
    family = server.server_family(getattr(config, "Emulator_PackageName", ""))
    return f"{WEB_EVENT_CHECKED_PATH_PREFIX}.{family}"


def _parse_iso_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return None
    return None


def _resolve_server_update_str(config) -> str:
    cross_get = getattr(config, "cross_get", None)
    if callable(cross_get):
        val = cross_get("LimitedActivity.Scheduler.ServerUpdate", default=None)
        if val:
            return str(val)
    val = getattr(config, "LimitedActivity_Scheduler_ServerUpdate", None)
    if val:
        return str(val)
    val = getattr(config, "Scheduler_ServerUpdate", None)
    if val:
        return str(val)
    return "02:00"


def _last_reset_time(config, *, now: datetime | None = None) -> datetime:
    update_str = _resolve_server_update_str(config)
    local_now = now if now is not None else datetime.now()
    diff = server_time_offset()

    # Use the exact same server_time_offset() and exact-boundary semantics as
    # module.config.utils.get_server_last_update() for both live and test calls.
    candidates: list[datetime] = []
    for part in str(update_str).replace(" ", "").split(","):
        if ":" not in part:
            continue
        try:
            hour_str, minute_str = part.split(":", 1)
            hour, minute = int(hour_str), int(minute_str)
        except ValueError:
            continue
        future = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0) + diff
        seconds = (future - local_now).total_seconds() % 86400 - 86400
        candidates.append(local_now + timedelta(seconds=seconds))
    if not candidates:
        reset = get_server_last_update(update_str)
        if reset.tzinfo is None and local_now.tzinfo is not None:
            return reset.replace(tzinfo=local_now.tzinfo)
        return reset
    return max(candidates)


def is_web_event_checked_today(config, *, now: datetime | None = None) -> bool:
    """Return True if generic web-event energy was already checked in this server day."""
    last_checked = _parse_iso_datetime(
        config.cross_get(_checked_storage_path(config), default=None)
    )
    if last_checked is None:
        return False
    reset = _last_reset_time(config, now=now)
    if last_checked.tzinfo is None and reset.tzinfo is not None:
        last_checked = last_checked.replace(tzinfo=reset.tzinfo)
    elif last_checked.tzinfo is not None and reset.tzinfo is None:
        reset = reset.replace(tzinfo=last_checked.tzinfo)
    return last_checked >= reset


def mark_web_event_checked_today(config, *, now: datetime | None = None) -> None:
    """Persist today's verified completion timestamp for this server family."""
    stamp = (now or datetime.now()).replace(microsecond=0).isoformat()
    config.cross_set(_checked_storage_path(config), stamp)
    logger.info(f"WebEventEnergy: marked checked for today at {stamp}")


class WebEventEnergy(UI):
    """Fail-closed state machine for generic Web Event free energy claiming."""

    MAX_TABS_PER_RUN = MAX_TABS_PER_RUN
    MAX_CLICKS_PER_RUN = MAX_CLICKS_PER_RUN
    MAX_REWARD_ACK_CLICKS_PER_RUN = MAX_REWARD_ACK_CLICKS_PER_RUN
    MAX_SCROLLS_PER_TAB = MAX_SCROLLS_PER_TAB
    MAX_SIDEBAR_HEADER_SCROLL_UP = MAX_SIDEBAR_HEADER_SCROLL_UP
    MAX_SIDEBAR_HEADER_SCROLL_DOWN = MAX_SIDEBAR_HEADER_SCROLL_DOWN
    TAB_TIMEOUT_SECONDS = TAB_TIMEOUT_SECONDS
    WEBVIEW_LOAD_TIMEOUT_SECONDS = WEBVIEW_LOAD_TIMEOUT_SECONDS
    CONTENT_ROI = DEFAULT_CONTENT_ROI

    ENTER_ACTIVITY_TIMEOUT_SECONDS = 15.0
    ENTER_ACTIVITY_RETRY_INTERVAL_SECONDS = 2.0
    MAX_ENTER_ACTIVITY_CLICKS = 3
    POPUP_CANCEL_MAX_CLICKS = 3
    EXTERNAL_BACK_MAX_ATTEMPTS = 2
    RETURN_TO_LOBBY_TIMEOUT_SECONDS = 15.0
    RETURN_TO_LOBBY_BACK_INTERVAL_SECONDS = 1.5
    MAX_RETURN_TO_LOBBY_STEPS = 8
    MAX_RETURN_TO_LOBBY_POLLS = 60

    def __init__(self, config, device=None, task="LimitedActivity"):
        super().__init__(config, device=device, task=task)
        self._reward_ack_clicks_used = 0
        self._may_have_left_lobby = False

    def _ocr_lang(self) -> str:
        lang = resolve_ocr_lang(self.config)
        return lang or "cn"

    def _sleep_if_supported(self, seconds: float) -> None:
        if seconds <= 0:
            return
        sleep_fn = getattr(self.device, "sleep", None)
        if callable(sleep_fn):
            sleep_fn(seconds)

    def _appear_button(self, button) -> bool:
        if self.device.image is None:
            return False
        if hasattr(button, "match_template_color"):
            return bool(button.match_template_color(self.device.image))
        return bool(self.appear(button))

    def _ocr_sidebar_rows(self) -> list[Any]:
        ocr = Ocr(COMMON_ACTIVITY_LIST, lang=self._ocr_lang(), name="WebEventSidebar")
        return list(ocr.detect_and_ocr(self.device.image))

    def _ocr_area_items(
        self, area: tuple[int, int, int, int], name: str
    ) -> list[tuple[str, tuple[int, int, int, int]]]:
        ocr = OcrWhiteLetterOnComplexBackground(
            _get_ocr_area_button(area, name), lang=self._ocr_lang()
        )
        raw_results = ocr.detect_and_ocr(self.device.image)
        items: list[tuple[str, tuple[int, int, int, int]]] = []
        for row in raw_results:
            parsed = _extract_ocr_item(row)
            if parsed is not None:
                items.append(parsed)
        return items

    def _expected_game_package(self) -> str:
        pkg = getattr(self.device, "package", None) or getattr(
            self.config, "Emulator_PackageName", ""
        )
        return str(pkg or "").strip()

    def _is_game_package(self, package_name: str | None) -> bool:
        current = str(package_name or "").strip().lower()
        if not current:
            return False
        expected = self._expected_game_package().lower()
        if expected:
            return current == expected
        return any(current.startswith(prefix) for prefix in GAME_PACKAGE_PREFIXES)

    def _send_system_back(self) -> None:
        adb_shell = getattr(self.device, "adb_shell", None)
        if callable(adb_shell):
            adb_shell(["input", "keyevent", "4"])
            return
        self.device.click(BACK)

    def _safe_app_current(self, app_current_fn) -> tuple[str | None, Exception | None]:
        try:
            return app_current_fn(), None
        except Exception as exc:  # noqa: BLE001 - fail-closed on any foreground probe error
            return None, exc

    def _check_foreground_package(self) -> bool:
        """Verify foreground app is still the game; attempt bounded BACK recovery on escape.

        Returns:
            True if still inside the game package.
            False if external escape or foreground query error occurred and bounded BACK
            brought the game back (caller must immediately abort without writing today's
            completion record).

        Raises:
            RequestHumanTakeover: if ``app_current`` is unavailable or bounded BACK
            cannot restore and verify the game package.
        """
        app_current_fn = getattr(self.device, "app_current", None)
        if not callable(app_current_fn):
            message = (
                "WebEventEnergy: device.app_current() is unavailable; refusing to proceed fail-open."
            )
            logger.critical(message)
            raise RequestHumanTakeover(message)

        current, err = self._safe_app_current(app_current_fn)
        if err is None and self._is_game_package(current):
            return True

        reason_detail = f"error={err!r}" if err is not None else f"current={current!r}"
        logger.warning(
            f"WebEventEnergy: foreground package check failed ({reason_detail}, "
            f"expected={self._expected_game_package()!r}); sending bounded BACK"
        )
        last_detail = reason_detail
        for attempt in range(self.EXTERNAL_BACK_MAX_ATTEMPTS):
            self._send_system_back()
            self._sleep_if_supported(0.5)
            recovered, rec_err = self._safe_app_current(app_current_fn)
            if rec_err is None and self._is_game_package(recovered):
                logger.warning(
                    f"WebEventEnergy: returned to game ({recovered!r}) after "
                    f"{attempt + 1} BACK press(es); aborting run without completion receipt"
                )
                return False
            last_detail = f"error={rec_err!r}" if rec_err is not None else f"current={recovered!r}"

        message = (
            f"WebEventEnergy: foreground package ({last_detail}) could not be verified as game "
            f"after {self.EXTERNAL_BACK_MAX_ATTEMPTS} BACK presses; human takeover required."
        )
        logger.critical(message)
        raise RequestHumanTakeover(message)

    def _find_ocr_button_by_labels(
        self,
        items: Sequence[tuple[str, tuple[int, int, int, int]]],
        labels: frozenset[str],
    ) -> tuple[str, tuple[int, int, int, int]] | None:
        for text, box in items:
            if normalize_web_event_text(text) in labels:
                return text, box
        return None

    def _has_forbidden_popup_action_button(
        self, items: Sequence[tuple[str, tuple[int, int, int, int]]]
    ) -> bool:
        for text, _ in items:
            raw = str(text or "").strip()
            norm = normalize_web_event_text(raw)
            if not norm or len(norm) > 20:
                continue
            if norm in FORBIDDEN_POPUP_ACTION_EXACT:
                return True
            if FORBIDDEN_POPUP_ACTION_RE.search(raw) or FORBIDDEN_POPUP_ACTION_RE.search(norm):
                return True
        return False

    def _is_webview_blocking_modal(
        self, items: Sequence[tuple[str, tuple[int, int, int, int]]]
    ) -> bool:
        """Distinguish a real WebView spend/external modal dialog from normal page body text.

        Rule A (strong modal confirm wording):
            Unconditionally blocks when POPUP_TEXT_AREA contains explicit confirmation
            phrases (e.g. ``是否...消耗/购买/支付/跳转``), regardless of button wording
            or vertical distance.
        Rule B (paired dual-button modal structure):
            Requires both a cancel/close button AND a confirm/spend/external action button,
            plus a non-exempt spend/external keyword (preserving real E7 stamina-task
            exemption so normal body text like ``消耗200点行动力（商店消费除外）`` or
            a standalone ``前往`` / ``兑换`` button never false-positives).
        """
        if not items:
            return False
        joined_raw = " ".join(text for text, _ in items)
        if STRONG_WEBVIEW_MODAL_CONFIRM_RE.search(joined_raw):
            return True
        has_cancel_btn = (
            self._find_ocr_button_by_labels(items, POPUP_CANCEL_BUTTON_LABELS)
            is not None
        )
        has_action_btn = self._has_forbidden_popup_action_button(items)
        return (
            has_cancel_btn
            and has_action_btn
            and contains_forbidden_web_event_text(
                joined_raw, allow_energy_task_exemption=True
            )
        )

    def _is_blocking_popup_still_visible(
        self,
        items: Sequence[tuple[str, tuple[int, int, int, int]]],
        *,
        reason: str,
    ) -> bool:
        has_native_popup = self._appear_button(POPUP_CANCEL) or self._appear_button(
            POPUP_CONFIRM
        )
        if has_native_popup:
            return True
        if reason == "webview_spend_popup":
            return self._is_webview_blocking_modal(items)
        return any(
            contains_forbidden_web_event_text(text, allow_energy_task_exemption=False)
            for text, _ in items
        )

    def _is_safe_reward_only_popup(
        self, items: Sequence[tuple[str, tuple[int, int, int, int]]]
    ) -> bool:
        """Return True only when popup text is a completed mailbox-reward notice with zero risks."""
        if not items:
            return False
        if self._appear_button(POPUP_CANCEL):
            return False
        if self._find_ocr_button_by_labels(items, POPUP_NEGATIVE_BUTTON_LABELS) is not None:
            return False
        joined_raw = " ".join(text for text, _ in items)
        if contains_forbidden_web_event_text(joined_raw, allow_energy_task_exemption=False):
            return False
        joined_norm = normalize_web_event_text(joined_raw)
        return any(hint in joined_norm for hint in SAFE_REWARD_POPUP_HINTS)

    def _dismiss_forbidden_popup_or_raise(
        self,
        *,
        reason: str,
        initial_items: Sequence[tuple[str, tuple[int, int, int, int]]] | None = None,
    ) -> None:
        """Dismiss a spend/external/POPUP_CONFIRM popup via cancel only, or raise RequestHumanTakeover."""
        logger.warning(
            f"WebEventEnergy: blocking popup ({reason}); cancelling fail-closed "
            "without ever clicking POPUP_CONFIRM"
        )
        items = list(initial_items) if initial_items is not None else []
        for attempt in range(self.POPUP_CANCEL_MAX_CLICKS):
            if not self._check_foreground_package():
                # Returned from external app via BACK; re-verify popup state instead of clicking stale coords.
                self.device.screenshot()
                items = self._ocr_area_items(POPUP_TEXT_AREA, "WebEventPopupVerify")
                if not self._is_blocking_popup_still_visible(items, reason=reason):
                    return
                logger.warning(
                    f"WebEventEnergy: blocking popup ({reason}) still visible after external BACK recovery "
                    f"(attempt {attempt + 1}/{self.POPUP_CANCEL_MAX_CLICKS})"
                )
                continue

            if self._appear_button(POPUP_CANCEL):
                self.device.click(POPUP_CANCEL)
            else:
                if not items:
                    items = self._ocr_area_items(POPUP_TEXT_AREA, "WebEventPopupCancel")
                cancel_target = self._find_ocr_button_by_labels(
                    items, POPUP_CANCEL_BUTTON_LABELS
                )
                if cancel_target is None:
                    message = (
                        f"WebEventEnergy: blocking popup ({reason}) has no safe cancel button; "
                        "refusing to click POPUP_CONFIRM."
                    )
                    logger.critical(message)
                    raise RequestHumanTakeover(message)
                self.device.click(
                    ClickButton(cancel_target[1], name="WebEventPopupCancelOcr")
                )

            self._sleep_if_supported(0.3)
            # Even when an external escape was recovered by BACK (returns False),
            # never skip re-screenshotting and verifying that the popup vanished.
            self._check_foreground_package()
            self.device.screenshot()
            items = self._ocr_area_items(POPUP_TEXT_AREA, "WebEventPopupVerify")
            if not self._is_blocking_popup_still_visible(items, reason=reason):
                return
            logger.warning(
                f"WebEventEnergy: blocking popup ({reason}) still visible after cancel "
                f"attempt {attempt + 1}/{self.POPUP_CANCEL_MAX_CLICKS}"
            )

        message = (
            f"WebEventEnergy: blocking popup ({reason}) remained visible after "
            f"{self.POPUP_CANCEL_MAX_CLICKS} cancel attempts; human takeover required."
        )
        logger.critical(message)
        raise RequestHumanTakeover(message)

    def _guard_popups(
        self,
        *,
        check_webview_popup: bool = False,
        expect_reward_ack: bool = False,
    ) -> str:
        """Inspect and handle active popups fail-closed.

        Returns:
            ``'none'``: no popup present.
            ``'reward_closed'``: safe mailbox reward overlay closed; caller may continue.
            ``'blocked'``: spend/external/unexpected popup cancelled; caller must abort.
        """
        if self.device.image is None:
            self.device.screenshot()

        if self._appear_button(POPUP_CANCEL):
            self._dismiss_forbidden_popup_or_raise(reason="popup_cancel_visible")
            return "blocked"

        if self._appear_button(POPUP_CONFIRM):
            items = self._ocr_area_items(POPUP_TEXT_AREA, "WebEventPopupConfirmCheck")
            if self._is_safe_reward_only_popup(items):
                if not self._check_foreground_package():
                    return "blocked"
                logger.info("WebEventEnergy: closing verified mailbox reward single-button notice")
                self.device.click(POPUP_CONFIRM)
                self._sleep_if_supported(0.3)
                if not self._check_foreground_package():
                    return "blocked"
                self.device.screenshot()
                return "reward_closed"
            self._dismiss_forbidden_popup_or_raise(
                reason="unexpected_popup_confirm", initial_items=items
            )
            return "blocked"

        if self._appear_button(TOUCH_TO_CLOSE):
            items = self._ocr_area_items(POPUP_TEXT_AREA, "WebEventTouchCloseCheck")
            joined_raw = " ".join(text for text, _ in items)
            if contains_forbidden_web_event_text(joined_raw, allow_energy_task_exemption=False):
                self._dismiss_forbidden_popup_or_raise(
                    reason="spend_text_on_touch_close", initial_items=items
                )
                return "blocked"
            if not self._check_foreground_package():
                return "blocked"
            self.device.click(TOUCH_TO_CLOSE)
            self._sleep_if_supported(0.3)
            if not self._check_foreground_package():
                return "blocked"
            self.device.screenshot()
            return "reward_closed"

        if check_webview_popup:
            items = self._ocr_area_items(POPUP_TEXT_AREA, "WebEventWebViewPopupCheck")
            if (
                expect_reward_ack
                and self._reward_ack_clicks_used < self.MAX_REWARD_ACK_CLICKS_PER_RUN
                and self._is_safe_reward_only_popup(items)
            ):
                ack_target = self._find_ocr_button_by_labels(items, POPUP_SAFE_ACK_LABELS)
                if ack_target is not None:
                    if not self._check_foreground_package():
                        return "blocked"
                    logger.info(
                        f"WebEventEnergy: closing WebView reward notice via {ack_target[0]!r}"
                    )
                    self.device.click(
                        ClickButton(ack_target[1], name="WebEventRewardAck")
                    )
                    self._reward_ack_clicks_used += 1
                    self._sleep_if_supported(0.3)
                    if not self._check_foreground_package():
                        return "blocked"
                    self.device.screenshot()
                    return "reward_closed"
            if self._is_webview_blocking_modal(items):
                self._dismiss_forbidden_popup_or_raise(
                    reason="webview_spend_popup", initial_items=items
                )
                return "blocked"

        return "none"

    def _enter_common_activity_page(self) -> bool:
        """Safely enter ``page_common_activity`` without calling ``ui_goto()`` or ``handle_popup_confirm()``."""
        if self.device.image is None:
            self.device.screenshot()
        if not self._check_foreground_package():
            return False
        if self._guard_popups() == "blocked":
            return False
        if self.ui_page_appear(page_common_activity):
            return True

        if not self.is_in_main(interval=0) and not self._return_to_lobby():
            return False

        timeout = Timer(self.ENTER_ACTIVITY_TIMEOUT_SECONDS, count=0).start()
        retry = Timer(self.ENTER_ACTIVITY_RETRY_INTERVAL_SECONDS, count=0).clear()
        clicks = 0
        while not timeout.reached():
            if not self._check_foreground_package():
                return False
            popup_state = self._guard_popups()
            if popup_state == "blocked":
                return False
            if self.ui_page_appear(page_common_activity):
                return True
            if (
                clicks < self.MAX_ENTER_ACTIVITY_CLICKS
                and retry.reached()
                and self._appear_button(MAIN_GOTO_COMMON_ACTIVITY)
            ):
                if not self._check_foreground_package():
                    return False
                self._may_have_left_lobby = True
                self.device.click(MAIN_GOTO_COMMON_ACTIVITY)
                clicks += 1
                retry.reset()
                if not self._check_foreground_package():
                    return False
            self.device.screenshot()
        logger.warning("WebEventEnergy: timed out entering common activity page")
        return False

    def _return_to_lobby(self) -> bool:
        """Bounded fail-closed BACK loop to ``page_main``. Never calls ``handle_popup_confirm()``."""
        timeout = Timer(self.RETURN_TO_LOBBY_TIMEOUT_SECONDS, count=0).start()
        back_throttle = Timer(self.RETURN_TO_LOBBY_BACK_INTERVAL_SECONDS, count=0).clear()
        back_clicks = 0
        for _ in range(self.MAX_RETURN_TO_LOBBY_POLLS):
            if self.device.image is None:
                self.device.screenshot()
            if not self._check_foreground_package():
                return False
            popup_state = self._guard_popups()
            if popup_state == "blocked":
                return False
            if popup_state == "reward_closed":
                continue
            if self.is_in_main(interval=0):
                return True
            if timeout.reached() or back_clicks >= self.MAX_RETURN_TO_LOBBY_STEPS:
                break
            if back_throttle.reached():
                if not self._check_foreground_package():
                    return False
                if self._appear_button(BACK):
                    self.device.click(BACK)
                else:
                    self.device.click(BACK_FALLBACK_BUTTON)
                back_clicks += 1
                back_throttle.reset()
                if not self._check_foreground_package():
                    return False
            self.device.screenshot()

        if self.device.image is not None and self.is_in_main(interval=0):
            return True
        logger.warning("WebEventEnergy: timed out returning to lobby safely")
        return False

    def _wait_webview_loaded(self) -> list[tuple[str, tuple[int, int, int, int]]] | None:
        """Poll WebView content ROI until non-empty OCR arrives or load timeout expires."""
        timeout = Timer(self.WEBVIEW_LOAD_TIMEOUT_SECONDS, count=0).start()
        while True:
            if not self._check_foreground_package():
                return None
            popup_state = self._guard_popups(check_webview_popup=True, expect_reward_ack=False)
            if popup_state == "blocked":
                return None
            items = self._ocr_area_items(self.CONTENT_ROI, "WebEventContentLoad")
            if items:
                return items
            if timeout.reached():
                logger.warning("WebEventEnergy: WebView content load timed out")
                return None
            self._sleep_if_supported(0.5)
            self.device.screenshot()

    def _scroll_webview_down(self) -> bool:
        if not self._check_foreground_package():
            return False
        rx1, ry1, rx2, ry2 = self.CONTENT_ROI
        mid_x = (rx1 + rx2) // 2
        start_y = ry2 - 120
        end_y = ry1 + 140
        self.device.swipe((mid_x, start_y), (mid_x, end_y), duration=(0.3, 0.4))
        self._sleep_if_supported(0.4)
        return self._check_foreground_package()

    def _scroll_sidebar(self, *, toward_top: bool) -> bool:
        if not self._check_foreground_package():
            return False
        left, top, right, bottom = COMMON_ACTIVITY_LIST.area
        x = (left + right) // 2
        upper = (x, top + 100)
        lower = (x, bottom - 100)
        start, end = (upper, lower) if toward_top else (lower, upper)
        self.device.swipe(start, end, duration=(0.3, 0.4))
        self._sleep_if_supported(0.4)
        return self._check_foreground_package()

    def _find_sidebar_rows_with_special_header(self) -> list[Any] | None:
        """Read sidebar OCR and, if needed, perform bounded scrolls to locate ``特别活动``."""
        sidebar_rows = self._ocr_sidebar_rows()
        if not sidebar_rows:
            logger.warning("WebEventEnergy: sidebar OCR empty, abort without receipt")
            return None
        if has_special_event_sidebar_header(sidebar_rows):
            return sidebar_rows

        logger.info(
            "WebEventEnergy: '特别活动' header not visible in sidebar; "
            "performing bounded sidebar reset scroll"
        )
        directions = (
            [True] * self.MAX_SIDEBAR_HEADER_SCROLL_UP
            + [False] * self.MAX_SIDEBAR_HEADER_SCROLL_DOWN
        )
        for toward_top in directions:
            if not self._scroll_sidebar(toward_top=toward_top):
                return None
            self.device.screenshot()
            if self._guard_popups() == "blocked":
                return None
            sidebar_rows = self._ocr_sidebar_rows()
            if has_special_event_sidebar_header(sidebar_rows):
                return sidebar_rows

        logger.warning(
            "WebEventEnergy: '特别活动' header still not visible after bounded sidebar scrolls; "
            "aborting fail-closed without touching permanent/side-story tabs"
        )
        return None

    def _process_tab(
        self,
        tab: WebEventTab,
        *,
        clicks_used: int,
    ) -> tuple[str, int]:
        """Select and claim safe free buttons on a single web-event tab.

        Returns:
            ``(status, clicks_used)`` where ``status`` is one of:
            - ``'done'``: tab scanned cleanly (all safe buttons claimed or none available).
            - ``'click_limit'``: stopped because global ``MAX_CLICKS_PER_RUN`` was reached.
            - ``'aborted'``: failed due to load timeout, tab timeout, popup block, or escape.
        """
        if not self._check_foreground_package():
            return "aborted", clicks_used
        logger.info(f"WebEventEnergy: opening candidate tab {tab.text!r} at {tab.box}")
        self.device.click(ClickButton(tab.box, name="WebEventTab"))
        if not self._check_foreground_package():
            return "aborted", clicks_used
        self._sleep_if_supported(0.5)
        self.device.screenshot()

        items = self._wait_webview_loaded()
        if items is None:
            return "aborted", clicks_used

        tab_timer = Timer(self.TAB_TIMEOUT_SECONDS, count=0).start()
        scrolls_done = 0
        previous_signature: tuple[tuple[str, tuple[int, int, int, int]], ...] | None = None
        stuck_pos: tuple[float, float, str] | None = None
        stuck_hits = 0

        while True:
            if tab_timer.reached():
                logger.warning(f"WebEventEnergy: tab {tab.text!r} timed out")
                return "aborted", clicks_used
            if not self._check_foreground_package():
                return "aborted", clicks_used
            popup_state = self._guard_popups(check_webview_popup=True, expect_reward_ack=False)
            if popup_state == "blocked":
                return "aborted", clicks_used
            if popup_state == "reward_closed":
                items = self._ocr_area_items(self.CONTENT_ROI, "WebEventContent")
                continue

            buttons = find_safe_web_event_claim_buttons(items, content_roi=self.CONTENT_ROI)
            target = None
            for btn in buttons:
                if (
                    stuck_pos is not None
                    and btn.normalized_text == stuck_pos[2]
                    and abs(btn.cx - stuck_pos[0]) <= 12
                    and abs(btn.cy - stuck_pos[1]) <= 12
                    and stuck_hits >= 2
                ):
                    continue
                target = btn
                break

            if target is not None:
                if clicks_used >= self.MAX_CLICKS_PER_RUN:
                    logger.info(
                        f"WebEventEnergy: reached MAX_CLICKS_PER_RUN={self.MAX_CLICKS_PER_RUN}"
                    )
                    return "click_limit", clicks_used

                if not self._check_foreground_package():
                    return "aborted", clicks_used
                logger.info(
                    f"WebEventEnergy: clicking safe claim button {target.text!r} at {target.box}"
                )
                self.device.click(ClickButton(target.box, name="WebEventClaimButton"))
                clicks_used += 1
                if (
                    stuck_pos is not None
                    and target.normalized_text == stuck_pos[2]
                    and abs(target.cx - stuck_pos[0]) <= 12
                    and abs(target.cy - stuck_pos[1]) <= 12
                ):
                    stuck_hits += 1
                else:
                    stuck_pos = (target.cx, target.cy, target.normalized_text)
                    stuck_hits = 1

                if not self._check_foreground_package():
                    return "aborted", clicks_used
                self._sleep_if_supported(0.4)
                self.device.screenshot()
                # Allow at most one bounded WebView reward acknowledgement right after a claim click.
                popup_state = self._guard_popups(check_webview_popup=True, expect_reward_ack=True)
                if popup_state == "blocked":
                    return "aborted", clicks_used
                items = self._ocr_area_items(self.CONTENT_ROI, "WebEventContent")
                continue

            # No remaining claim buttons on this viewport.
            current_signature = tuple(
                (normalize_web_event_text(text), box) for text, box in items
            )
            if scrolls_done >= self.MAX_SCROLLS_PER_TAB:
                return "done", clicks_used
            if previous_signature is not None and current_signature == previous_signature:
                return "done", clicks_used

            previous_signature = current_signature
            if not self._scroll_webview_down():
                return "aborted", clicks_used
            scrolls_done += 1
            stuck_pos = None
            stuck_hits = 0
            self.device.screenshot()
            items = self._ocr_area_items(self.CONTENT_ROI, "WebEventContent")

    def run_claim(
        self,
        *,
        already_on_activity_page: bool = False,
        now: datetime | None = None,
    ) -> bool:
        """Execute daily idempotent generic Web Event energy claim flow.

        Args:
            already_on_activity_page: Reuse current ``page_common_activity`` when True.
            now: Optional deterministic timestamp for server-reset idempotency checks.

        Returns:
            True if completed cleanly (and verified back at ``page_main``) or skipped due
            to same-day completion.
            False on load/timeout/popup/external-escape abort after verified lobby return
            (never writes receipt).

        Raises:
            RequestHumanTakeover: if an undismissable popup, unrecoverable external escape,
            or failure to return to ``page_main`` occurs.
        """
        if is_web_event_checked_today(self.config, now=now):
            logger.info("WebEventEnergy: already checked today, skip")
            return True

        self._reward_ack_clicks_used = 0
        self._may_have_left_lobby = False
        # Mark before first-frame checks whenever reusing an activity page so any
        # early abort still returns safely to page_main (or raises RequestHumanTakeover).
        entered_or_reused = bool(already_on_activity_page)
        returned_to_lobby = False
        raised_exc = False
        try:
            if already_on_activity_page:
                if self.device.image is None:
                    self.device.screenshot()
                if not self._check_foreground_package():
                    return False
                if self._guard_popups() == "blocked":
                    return False
                if (
                    not self.ui_page_appear(page_common_activity)
                    and not self._enter_common_activity_page()
                ):
                    return False
            else:
                app_is_running_fn = getattr(self.device, "app_is_running", None)
                if callable(app_is_running_fn) and not app_is_running_fn():
                    from tasks.login.login import Login

                    logger.info(
                        "WebEventEnergy: game not running, launching via Login.app_start()"
                    )
                    login = Login(self.config, device=self.device)
                    login.app_start()
                if not self._enter_common_activity_page():
                    if self._may_have_left_lobby:
                        entered_or_reused = True
                    return False
                entered_or_reused = True

            sidebar_rows = self._find_sidebar_rows_with_special_header()
            if sidebar_rows is None:
                return False

            candidate_tabs = classify_web_event_sidebar_tabs(
                sidebar_rows, max_tabs=self.MAX_TABS_PER_RUN
            )
            should_mark_checked = False
            clicks_used = 0
            hit_click_limit = False
            if not candidate_tabs:
                logger.info("WebEventEnergy: no candidate web-event tabs found")
                should_mark_checked = True
            else:
                for tab in candidate_tabs:
                    status, clicks_used = self._process_tab(tab, clicks_used=clicks_used)
                    if status == "aborted":
                        return False
                    if status == "click_limit":
                        hit_click_limit = True
                        break
                should_mark_checked = not hit_click_limit

            # Strict ordering invariant: verify safe return to page_main BEFORE writing
            # today's completion marker; failure to return to lobby is fail-closed takeover.
            if entered_or_reused and not returned_to_lobby:
                if not self._return_to_lobby():
                    message = (
                        "WebEventEnergy: failed to return to lobby (page_main) after run; "
                        "refusing to write completion receipt or hand over unknown page."
                    )
                    logger.critical(message)
                    raise RequestHumanTakeover(message)
                returned_to_lobby = True

            if should_mark_checked:
                mark_web_event_checked_today(self.config, now=now)
            logger.info(
                f"WebEventEnergy: finished (tabs={len(candidate_tabs)}, "
                f"clicks_used={clicks_used}, hit_click_limit={hit_click_limit})"
            )
            return True
        except BaseException:
            raised_exc = True
            raise
        finally:
            if (
                (entered_or_reused or self._may_have_left_lobby)
                and not returned_to_lobby
                and not raised_exc
                and not self._return_to_lobby()
            ):
                message = (
                    "WebEventEnergy: failed to return to lobby (page_main) after abort; "
                    "human takeover required to prevent popup/page escape."
                )
                logger.critical(message)
                raise RequestHumanTakeover(message)

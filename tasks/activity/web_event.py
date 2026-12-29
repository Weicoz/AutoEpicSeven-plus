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

from module.base.button import ClickButton
from module.base.timer import Timer
from module.config import server
from module.config.utils import get_server_last_update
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
MAX_SCROLLS_PER_TAB = 2
TAB_TIMEOUT_SECONDS = 30.0
WEBVIEW_LOAD_TIMEOUT_SECONDS = 15.0

DEFAULT_CONTENT_ROI: tuple[int, int, int, int] = (275, 68, 1260, 705)
SIDEBAR_X_MAX = 265
SIDEBAR_Y_MIN = 66
SAME_ROW_DY_LIMIT = 48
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
    "warmwinter",
    "倪尔的礼物兑换所",
    "倪爾的禮物兌換所",
    "礼物兑换所",
    "禮物兌換所",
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

FORBIDDEN_CLAIM_BLACKLIST_RE = re.compile(
    r"购买|購買|充值|儲值|礼包|禮包|商店|商城|天空石|钻石|鑽石|付费|付費|氪金|"
    r"月卡|通行证|通行證|升级|升級|解锁|解鎖|消耗|花费|花費|生命之叶|生命之葉|"
    r"叶子|葉子|魔罗戈拉|魔羅戈拉|召唤|召喚|前往|外部|浏览器|瀏覽器|stove|"
    r"公告|问卷|問卷|隐私|隱私|条款|條款|注销|註銷|退出登录|退出登錄|登录|登錄|"
    r"绑定|綁定|分享|下载|下載|更新|http|www\.|"
    r"buy|purchase|shop|store|skystone|pay|top-?up|external|browser|survey|"
    r"privacy|terms|delete\s*account|logout|go\s*to",
    re.IGNORECASE,
)

SAFE_REWARD_POPUP_HINTS = (
    "已发放至邮箱",
    "已发送至邮箱",
    "已發放至郵箱",
    "已發送至郵箱",
    "发放至邮箱",
    "发送至邮箱",
    "获得奖励",
    "獲得獎勵",
    "领取成功",
    "領取成功",
    "senttoyourmailbox",
    "deliveredtomailbox",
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

POPUP_SAFE_ACK_LABELS = frozenset({
    "确认",
    "确定",
    "確認",
    "確定",
    "关闭",
    "關閉",
    "ok",
    "confirm",
    "close",
})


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


def contains_forbidden_web_event_text(text: str | None) -> bool:
    """Return True if raw or normalized text hits any spend/external blacklist keyword."""
    raw = str(text or "")
    if not raw.strip():
        return False
    if FORBIDDEN_CLAIM_BLACKLIST_RE.search(raw):
        return True
    normalized = normalize_web_event_text(raw)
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


def classify_web_event_sidebar_tabs(
    rows: Sequence[Any],
    *,
    max_tabs: int = MAX_TABS_PER_RUN,
) -> list[WebEventTab]:
    """Select safe candidate web-event tabs from left-sidebar OCR rows.

    - Prefers entries strictly below a ``特别活动`` / ``特別活動`` / ``Special Event``
      section header when present; falls back to strict filtering across the
      sidebar when no section header is visible.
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

    candidates_source = (
        [item for item in sidebar_items if item[2][1] > header_y]
        if header_y is not None
        else sidebar_items
    )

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
    4. Zero blacklist hits on button text itself and on any WebView context OCR
       within ``|dy| <= 48px`` (excluding the independent left sidebar).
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
        if contains_forbidden_web_event_text(text):
            continue

        same_row_blocked = False
        for other_text, _, _, other_cx, other_cy in parsed_items:
            if other_cx < context_x_min:
                continue
            if abs(other_cy - cy) <= SAME_ROW_DY_LIMIT and contains_forbidden_web_event_text(other_text):
                same_row_blocked = True
                break
        if same_row_blocked:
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
    if now is None:
        return get_server_last_update(update_str)

    # Pure calculation aligned with get_server_last_update() so tests can verify
    # arbitrary reset boundaries (e.g. Global 18:00 CST) deterministically.
    candidates: list[datetime] = []
    for part in str(update_str).split(","):
        part = part.strip()
        if ":" not in part:
            continue
        try:
            hour_str, minute_str = part.split(":", 1)
            hour, minute = int(hour_str), int(minute_str)
        except ValueError:
            continue
        candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if candidate > now:
            candidate -= timedelta(days=1)
        candidates.append(candidate)
    if not candidates:
        reset = get_server_last_update(update_str)
        if reset.tzinfo is None and now.tzinfo is not None:
            return reset.replace(tzinfo=now.tzinfo)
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
    MAX_SCROLLS_PER_TAB = MAX_SCROLLS_PER_TAB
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
            ClickButton(area, name=name), lang=self._ocr_lang()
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

    def _check_foreground_package(self) -> bool:
        """Verify foreground app is still the game; attempt bounded BACK recovery on escape.

        Returns:
            True if still inside the game package.
            False if external escape occurred and bounded BACK brought the game back
            (caller must immediately abort without writing today's completion record).

        Raises:
            RequestHumanTakeover: if bounded BACK cannot restore the game package.
        """
        app_current_fn = getattr(self.device, "app_current", None)
        if not callable(app_current_fn):
            return True
        current = app_current_fn()
        if self._is_game_package(current):
            return True

        logger.warning(
            f"WebEventEnergy: external app escape detected (current={current!r}, "
            f"expected={self._expected_game_package()!r}); sending bounded BACK"
        )
        for attempt in range(self.EXTERNAL_BACK_MAX_ATTEMPTS):
            self._send_system_back()
            self._sleep_if_supported(0.5)
            recovered = app_current_fn()
            if self._is_game_package(recovered):
                logger.warning(
                    f"WebEventEnergy: returned to game ({recovered!r}) after "
                    f"{attempt + 1} BACK press(es); aborting run without completion receipt"
                )
                return False

        message = (
            f"WebEventEnergy: external app escape ({current!r}) could not be recovered "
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

    def _is_safe_reward_only_popup(
        self, items: Sequence[tuple[str, tuple[int, int, int, int]]]
    ) -> bool:
        """Return True only when popup text is a pure mailbox-reward notice with zero risks."""
        if not items:
            return False
        if self._appear_button(POPUP_CANCEL):
            return False
        if self._find_ocr_button_by_labels(items, frozenset({"取消", "cancel"})) is not None:
            return False
        joined_raw = " ".join(text for text, _ in items)
        if contains_forbidden_web_event_text(joined_raw):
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
            if not self._check_foreground_package():
                return
            self.device.screenshot()
            items = self._ocr_area_items(POPUP_TEXT_AREA, "WebEventPopupVerify")
            has_native_popup = self._appear_button(POPUP_CANCEL) or self._appear_button(
                POPUP_CONFIRM
            )
            has_blacklist = any(
                contains_forbidden_web_event_text(text) for text, _ in items
            )
            if not has_native_popup and not has_blacklist:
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

    def _guard_popups(self, *, check_webview_popup: bool = False) -> str:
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
            if contains_forbidden_web_event_text(joined_raw):
                self._dismiss_forbidden_popup_or_raise(
                    reason="spend_text_on_touch_close", initial_items=items
                )
                return "blocked"
            self.device.click(TOUCH_TO_CLOSE)
            self._sleep_if_supported(0.3)
            if not self._check_foreground_package():
                return "blocked"
            self.device.screenshot()
            return "reward_closed"

        if check_webview_popup:
            items = self._ocr_area_items(POPUP_TEXT_AREA, "WebEventWebViewPopupCheck")
            if self._is_safe_reward_only_popup(items):
                ack_target = self._find_ocr_button_by_labels(items, POPUP_SAFE_ACK_LABELS)
                if ack_target is not None:
                    logger.info(
                        f"WebEventEnergy: closing WebView reward notice via {ack_target[0]!r}"
                    )
                    self.device.click(
                        ClickButton(ack_target[1], name="WebEventRewardAck")
                    )
                    self._sleep_if_supported(0.3)
                    if not self._check_foreground_package():
                        return "blocked"
                    self.device.screenshot()
                    return "reward_closed"
            elif items:
                joined_raw = " ".join(text for text, _ in items)
                has_cancel_btn = (
                    self._find_ocr_button_by_labels(items, POPUP_CANCEL_BUTTON_LABELS)
                    is not None
                )
                if has_cancel_btn and contains_forbidden_web_event_text(joined_raw):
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
            popup_state = self._guard_popups(check_webview_popup=True)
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

    def _scroll_webview_down(self) -> None:
        rx1, ry1, rx2, ry2 = self.CONTENT_ROI
        mid_x = (rx1 + rx2) // 2
        start_y = ry2 - 120
        end_y = ry1 + 140
        self.device.swipe((mid_x, start_y), (mid_x, end_y), duration=(0.3, 0.4))
        self._sleep_if_supported(0.4)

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
            popup_state = self._guard_popups(check_webview_popup=True)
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
                popup_state = self._guard_popups(check_webview_popup=True)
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
            self._scroll_webview_down()
            scrolls_done += 1
            stuck_pos = None
            stuck_hits = 0
            if not self._check_foreground_package():
                return "aborted", clicks_used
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
            True if completed cleanly or skipped due to same-day completion.
            False on load/timeout/popup/external-escape abort (never writes receipt).
        """
        if is_web_event_checked_today(self.config, now=now):
            logger.info("WebEventEnergy: already checked today, skip")
            return True

        entered_or_reused = False
        human_takeover = False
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
                entered_or_reused = True
            else:
                if not self._enter_common_activity_page():
                    return False
                entered_or_reused = True

            sidebar_rows = self._ocr_sidebar_rows()
            if not sidebar_rows:
                logger.warning("WebEventEnergy: sidebar OCR empty, abort without receipt")
                return False

            candidate_tabs = classify_web_event_sidebar_tabs(
                sidebar_rows, max_tabs=self.MAX_TABS_PER_RUN
            )
            if not candidate_tabs:
                logger.info("WebEventEnergy: no candidate web-event tabs found")
                mark_web_event_checked_today(self.config, now=now)
                return True

            clicks_used = 0
            hit_click_limit = False
            for tab in candidate_tabs:
                status, clicks_used = self._process_tab(tab, clicks_used=clicks_used)
                if status == "aborted":
                    return False
                if status == "click_limit":
                    hit_click_limit = True
                    break

            if not hit_click_limit:
                mark_web_event_checked_today(self.config, now=now)
            logger.info(
                f"WebEventEnergy: finished (tabs={len(candidate_tabs)}, "
                f"clicks_used={clicks_used}, hit_click_limit={hit_click_limit})"
            )
            return True
        except RequestHumanTakeover:
            human_takeover = True
            raise
        finally:
            if entered_or_reused and not human_takeover:
                self._return_to_lobby()

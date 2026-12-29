import re
from collections.abc import Iterable

import numpy as np

from module.base.button import ClickButton
from module.logger import logger
from module.ocr.ocr import Ocr
from tasks.base.assets.assets_base_popup import POPUP_CANCEL, POPUP_CONFIRM

# Centered modal dialog region on 1280x720 screens (title starts around y=137,
# bottom 3-button row sits around y=556).
ARENA_UNEQUIPPED_POPUP_AREA = (260, 110, 1020, 620)
ARENA_UNEQUIPPED_POPUP_BUTTON_MIN_Y = 460
ARENA_UNEQUIPPED_POPUP_DONT_SHOW_MIN_X = 720
ARENA_UNEQUIPPED_POPUP_CONFIRM_MIN_X = 580
ARENA_UNEQUIPPED_POPUP_CONFIRM_MIN_Y = 420

# Live-captured 1280x720 3-button layout centers:
#   left 取消=(425, 555), middle 确认=(639, 556), right 不再显示=(855, 556)
ARENA_UNEQUIPPED_POPUP_DONT_SHOW_DEFAULT = (820, 540, 890, 572)
ARENA_UNEQUIPPED_POPUP_CONFIRM_DEFAULT = (604, 540, 674, 572)
# Shared interval throttle key across all candidate popup action buttons.
ARENA_UNEQUIPPED_POPUP_ACTION = "ARENA_UNEQUIPPED_POPUP_ACTION"

# Explicit zero-spending guard: any match anywhere in the modal immediately
# rejects confirmation so Skystone / flag refill / shop popups can never be
# auto-confirmed.
FORBIDDEN_SPENDING_KEYWORDS_CN = (
    "天空石",
    "购买",
    "購買",
    "补充",
    "補充",
    "商店",
    "商城",
    "钻石",
    "鑽石",
    "红宝石",
    "紅寶石",
    "生命之叶",
    "生命之葉",
    "旗帜",
    "旗幟",
    "友情点",
    "友情點",
    "充值",
    "儲值",
    "礼包",
    "禮包",
    "花费",
    "花費",
    "消耗",
    "货币",
    "貨幣",
    "充能",
    "征服点数",
    "征服點數",
)
FORBIDDEN_SPENDING_KEYWORDS_EN = (
    "skystone",
    "purchase",
    "buy",
    "refill",
    "recharge",
    "shop",
    "store",
    "diamond",
    "ruby",
    "rubies",
    "gem",
    "leif",
    "flag",
    "friendship point",
    "spend",
    "currency",
    "pack",
)

UNEQUIPPED_CN_TRIGGERS = (
    "未佩戴",
    "未配戴",
    "未穿戴",
    "未装配",
    "未裝配",
    "没有佩戴",
    "没有配戴",
    "没有穿戴",
    "沒有佩戴",
    "沒有配戴",
    "沒有穿戴",
    "未装备",
    "未裝備",
)
UNEQUIPPED_CN_CONTEXT = (
    "装备",
    "裝備",
    "神器",
)
UNEQUIPPED_EN_TRIGGERS = (
    "unequipped",
    "without equipment",
    "without gear",
    "no equipment",
    "no gear",
    "not equipped",
    "missing equipment",
    "missing gear",
)
UNEQUIPPED_EN_CONTEXT = (
    "hero",
    "heroes",
    "gear",
    "equip",
    "team",
    "battle",
    "proceed",
    "continue",
    "arena",
)

DONT_SHOW_BUTTON_LABELS = frozenset(
    {
        "不再显示",
        "不再顯示",
        "不再提示",
        "今日不再显示",
        "今日不再顯示",
        "今日不再提示",
        "今天不再显示",
        "今天不再顯示",
        "今天不再提示",
        "donotshow",
        "dontshow",
        "donotshowagain",
        "dontshowagain",
        "donotshowtoday",
        "dontshowtoday",
        "donotremind",
        "dontremind",
        "hidefortoday",
        "hidetoday",
    }
)
DONT_SHOW_HINT_KEYWORDS_CN = (
    "不再显示",
    "不再顯示",
    "不再提示",
)
DONT_SHOW_HINT_KEYWORDS_EN = (
    "do not show",
    "don't show",
    "dont show",
    "do not remind",
    "don't remind",
    "dont remind",
    "hide for today",
)

CONFIRM_BUTTON_LABELS = frozenset(
    {
        "确认",
        "确定",
        "確定",
        "確認",
        "继续",
        "繼續",
        "开始",
        "開始",
        "confirm",
        "continue",
        "ok",
        "proceed",
    }
)
CANCEL_BUTTON_LABELS = frozenset({"取消", "cancel", "close", "关闭", "關閉"})

_SPACE_RE = re.compile(r"\s+")
_COMPACT_RE = re.compile(r"[\s,，。.:：;；!！?？()（）\[\]【】'\"`·\-_/]+")


def _normalize_spaced(text: str) -> str:
    return _SPACE_RE.sub(" ", text).strip().lower()


def _normalize_compact(text: str) -> str:
    return _COMPACT_RE.sub("", text).lower()


def _en_keyword_present(spaced_text: str, keyword: str) -> bool:
    pattern = r"(?<![a-z0-9])" + re.escape(keyword) + r"s?(?![a-z0-9])"
    return re.search(pattern, spaced_text) is not None


def contains_forbidden_spending_text(texts: Iterable[str]) -> bool:
    """Return True if any popup OCR text indicates spending, refill, or shop."""
    parts = [str(item) for item in texts if item]
    if not parts:
        return False
    spaced = _normalize_spaced(" ".join(parts))
    compact = _normalize_compact("".join(parts))
    if any(keyword in compact for keyword in FORBIDDEN_SPENDING_KEYWORDS_CN):
        return True
    return any(_en_keyword_present(spaced, keyword) for keyword in FORBIDDEN_SPENDING_KEYWORDS_EN)


def is_unequipped_hero_popup_text(texts: Iterable[str]) -> bool:
    """Return True only for an unequipped-hero warning popup, never a spending popup."""
    parts = [str(item) for item in texts if item]
    if not parts:
        return False
    if contains_forbidden_spending_text(parts):
        return False

    compact = _normalize_compact("".join(parts))
    if any(trigger in compact for trigger in UNEQUIPPED_CN_TRIGGERS) and any(
        ctx in compact for ctx in UNEQUIPPED_CN_CONTEXT
    ):
        return True

    spaced = _normalize_spaced(" ".join(parts))
    return any(trigger in spaced for trigger in UNEQUIPPED_EN_TRIGGERS) and any(
        ctx in spaced for ctx in UNEQUIPPED_EN_CONTEXT
    )


def has_dont_show_hint_text(texts: Iterable[str]) -> bool:
    """Return True if modal text indicates a 'don't show again' action exists."""
    parts = [str(item) for item in texts if item]
    if not parts:
        return False
    compact = _normalize_compact("".join(parts))
    if any(keyword in compact for keyword in DONT_SHOW_HINT_KEYWORDS_CN):
        return True
    spaced = _normalize_spaced(" ".join(parts))
    return any(keyword in spaced for keyword in DONT_SHOW_HINT_KEYWORDS_EN)


def _clamp_area(
    area: tuple[int, int, int, int],
    bounds: tuple[int, int, int, int],
) -> tuple[int, int, int, int]:
    bx1, by1, bx2, by2 = bounds
    x1 = max(bx1, min(int(area[0]), bx2 - 1))
    y1 = max(by1, min(int(area[1]), by2 - 1))
    x2 = max(x1 + 1, min(int(area[2]), bx2))
    y2 = max(y1 + 1, min(int(area[3]), by2))
    return (x1, y1, x2, y2)


def find_dont_show_button_area(
    boxes: Iterable,
    modal_area: tuple[int, int, int, int] = ARENA_UNEQUIPPED_POPUP_AREA,
) -> tuple[int, int, int, int] | None:
    """Locate the right-side '不再显示' action button in the bottom button row."""
    mx1, my1, mx2, my2 = modal_area
    safe_bounds = (mx1 + 4, my1 + 4, mx2 - 4, my2 - 4)

    for item in boxes:
        text = str(getattr(item, "ocr_text", "") or "").strip()
        if not text:
            continue
        compact = _normalize_compact(text)
        if compact in CANCEL_BUTTON_LABELS or contains_forbidden_spending_text((text,)):
            continue
        if compact not in DONT_SHOW_BUTTON_LABELS:
            continue

        raw_box = getattr(item, "box", None)
        if not raw_box or len(raw_box) != 4:
            continue
        x1, y1, x2, y2 = (int(v) for v in raw_box)
        if x2 <= x1 or y2 <= y1:
            continue
        cx = (x1 + x2) // 2
        cy = (y1 + y2) // 2
        if (
            cx < ARENA_UNEQUIPPED_POPUP_DONT_SHOW_MIN_X
            or cy < ARENA_UNEQUIPPED_POPUP_BUTTON_MIN_Y
            or cx > mx2
            or cy > my2
        ):
            continue
        return _clamp_area((x1, y1, x2, y2), safe_bounds)

    return None


def find_popup_confirm_button_area(
    boxes: Iterable,
    modal_area: tuple[int, int, int, int] = ARENA_UNEQUIPPED_POPUP_AREA,
) -> tuple[int, int, int, int] | None:
    """Locate the '确认' button from modal OCR (3-button middle or 2-button right)."""
    mx1, my1, mx2, my2 = modal_area
    safe_bounds = (mx1 + 4, my1 + 4, mx2 - 4, my2 - 4)

    for item in boxes:
        text = str(getattr(item, "ocr_text", "") or "").strip()
        if not text:
            continue
        compact = _normalize_compact(text)
        if compact in CANCEL_BUTTON_LABELS or contains_forbidden_spending_text((text,)):
            continue
        if compact not in CONFIRM_BUTTON_LABELS:
            continue

        raw_box = getattr(item, "box", None)
        if not raw_box or len(raw_box) != 4:
            continue
        x1, y1, x2, y2 = (int(v) for v in raw_box)
        if x2 <= x1 or y2 <= y1:
            continue
        cx = (x1 + x2) // 2
        cy = (y1 + y2) // 2
        if (
            cx < ARENA_UNEQUIPPED_POPUP_CONFIRM_MIN_X
            or cy < ARENA_UNEQUIPPED_POPUP_CONFIRM_MIN_Y
            or cx > mx2
            or cy > my2
        ):
            continue
        return _clamp_area((x1, y1, x2, y2), safe_bounds)

    return None


def find_cancel_button_area(
    boxes: Iterable,
    modal_area: tuple[int, int, int, int] = ARENA_UNEQUIPPED_POPUP_AREA,
) -> tuple[int, int, int, int] | None:
    """Locate the explicit cancel action in a modal's bottom button row.

    Supports both the live 3-button row (left 取消 at x≈425) and the
    2026-12-22 purchase-flag dialog (2-button row, 取消 at x≈533).
    Never returns a purchase/confirm control.
    """
    mx1, my1, mx2, my2 = modal_area
    safe_bounds = (mx1 + 4, my1 + 4, mx2 - 4, my2 - 4)
    candidates = []

    for item in boxes:
        text = str(getattr(item, "ocr_text", "") or "").strip()
        if not text:
            continue
        compact = _normalize_compact(text)
        if compact not in CANCEL_BUTTON_LABELS:
            continue
        if contains_forbidden_spending_text((text,)):
            continue
        raw_box = getattr(item, "box", None)
        if not raw_box or len(raw_box) != 4:
            continue
        x1, y1, x2, y2 = (int(v) for v in raw_box)
        if x2 <= x1 or y2 <= y1:
            continue
        cx = (x1 + x2) // 2
        cy = (y1 + y2) // 2
        if (
            cy < ARENA_UNEQUIPPED_POPUP_BUTTON_MIN_Y
            or not (mx1 <= cx <= mx2 and my1 <= cy <= my2)
        ):
            continue
        candidates.append((cx, cy, _clamp_area((x1, y1, x2, y2), safe_bounds)))

    if not candidates:
        return None
    # Leftmost cancel control owns the dismiss action in both layouts.
    return min(candidates, key=lambda candidate: (candidate[0], candidate[1]))[2]


def _has_three_button_cancel_or_confirm(boxes: Iterable) -> bool:
    """Return True if OCR boxes match the 3-button row geometry (y ~ 556)."""
    for item in boxes:
        text = str(getattr(item, "ocr_text", "") or "").strip()
        if not text:
            continue
        compact = _normalize_compact(text)
        if compact not in CANCEL_BUTTON_LABELS and compact not in CONFIRM_BUTTON_LABELS:
            continue
        raw_box = getattr(item, "box", None)
        if not raw_box or len(raw_box) != 4:
            continue
        x1, y1, x2, y2 = (int(v) for v in raw_box)
        cx = (x1 + x2) // 2
        cy = (y1 + y2) // 2
        if cy < ARENA_UNEQUIPPED_POPUP_BUTTON_MIN_Y:
            continue
        if compact in CANCEL_BUTTON_LABELS and cx <= 480:
            return True
        if compact in CONFIRM_BUTTON_LABELS and 580 <= cx <= 700:
            return True
    return False


class ArenaUnequippedPopupMixin:
    ARENA_UNEQUIPPED_POPUP_CLICK_INTERVAL_SECONDS = 1.0
    ARENA_UNEQUIPPED_POPUP_MAX_CLICKS = 3
    ARENA_UNEQUIPPED_POPUP_PROBE_INTERVAL_SECONDS = 1.0

    def _arena_ignore_ungeared_hero_popup_enabled(self) -> bool:
        return bool(getattr(self.config, "Arena_IgnoreUngearedHeroPopup", False))

    def _ocr_arena_popup_boxes(self) -> list:
        image = getattr(self.device, "image", None)
        if not isinstance(image, np.ndarray):
            return []
        ocr = Ocr(
            ClickButton(ARENA_UNEQUIPPED_POPUP_AREA, name="ArenaUnequippedPopup"),
            lang=self._ocr_lang(),
            name="ArenaUnequippedPopup",
        )
        return ocr.detect_and_ocr(image)

    def _handle_unequipped_hero_popup(
        self,
        *,
        action_clicks: int,
        allow_probe: bool = False,
        allow_dont_show: bool = True,
    ) -> str:
        """Handle the 'unequipped hero' 3-button popup in Arena.

        Only active when `Arena.Arena.IgnoreUngearedHeroPopup` (`Arena_IgnoreUngearedHeroPopup`)
        is explicitly enabled (default False). When disabled, returns "none"
        immediately without touching the popup so the original safe path runs.

        In Epic Seven's 1280x720 layout, the bottom row has three buttons at
        y=556: left 取消 (425, 555), middle 确认 (639, 556), and right 不再显示
        (855, 556). Single-clicking 不再显示 suppresses the popup for today and
        immediately starts the battle; if unavailable, fall back to 确认.

        Returns:
            str:
                - "clicked": clicked 不再显示 (preferred) or 确认 (fallback)
                - "waiting": popup is recognized, waiting for click interval
                - "aborted": popup stayed open past max retries
                - "blocked": spending/refill popup detected; no confirm click made
                - "none": disabled, not an unequipped-hero popup,
                    or otherwise not actionable
        """
        if not self._arena_ignore_ungeared_hero_popup_enabled():
            return "none"

        confirm_visible = self.appear(POPUP_CONFIRM)
        cancel_visible = self.appear(POPUP_CANCEL)
        if not (confirm_visible or cancel_visible or allow_probe):
            return "none"

        boxes = self._ocr_arena_popup_boxes()
        if not boxes:
            return "none"

        texts = [str(getattr(item, "ocr_text", "") or "") for item in boxes]
        if contains_forbidden_spending_text(texts):
            logger.info(
                "Arena NPC: popup matches spending/refill exclusion, refuse auto-confirm"
            )
            # Preserve the already-read full-popup boxes so the caller can
            # cancel/verify without a second unreliable strip OCR pass.
            self._arena_blocked_popup_boxes = boxes
            return "blocked"
        if not is_unequipped_hero_popup_text(texts):
            return "none"

        dont_show_area = find_dont_show_button_area(boxes) if allow_dont_show else None
        if allow_dont_show and dont_show_area is not None:
            target = ClickButton(dont_show_area, name="ARENA_UNEQUIPPED_POPUP_DONT_SHOW")
            action_label = "don't-show button (OCR)"
        elif allow_dont_show and (
            has_dont_show_hint_text(texts) or _has_three_button_cancel_or_confirm(boxes)
        ):
            target = ClickButton(
                ARENA_UNEQUIPPED_POPUP_DONT_SHOW_DEFAULT,
                name="ARENA_UNEQUIPPED_POPUP_DONT_SHOW",
            )
            action_label = "don't-show button (default)"
        elif confirm_visible:
            target = POPUP_CONFIRM
            action_label = "confirm button (template)"
        else:
            confirm_area = find_popup_confirm_button_area(boxes)
            target = ClickButton(
                confirm_area or ARENA_UNEQUIPPED_POPUP_CONFIRM_DEFAULT,
                name="ARENA_UNEQUIPPED_POPUP_CONFIRM",
            )
            action_label = (
                "confirm button (OCR)" if confirm_area is not None else "confirm button (default)"
            )

        if not self.interval_is_reached(
            ARENA_UNEQUIPPED_POPUP_ACTION,
            interval=self.ARENA_UNEQUIPPED_POPUP_CLICK_INTERVAL_SECONDS,
        ):
            return "waiting"

        if action_clicks >= self.ARENA_UNEQUIPPED_POPUP_MAX_CLICKS:
            logger.warning(
                f"Arena NPC: unequipped hero popup still present after {action_clicks} clicks"
            )
            return "aborted"

        logger.info(f"Arena NPC: click {action_label} on unequipped hero popup")
        self.device.click(target)
        self.interval_reset(
            ARENA_UNEQUIPPED_POPUP_ACTION,
            interval=self.ARENA_UNEQUIPPED_POPUP_CLICK_INTERVAL_SECONDS,
        )
        return "clicked"

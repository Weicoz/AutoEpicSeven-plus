"""Safety guards and pure status classifiers for Hall of Trials.

Enforces hard red lines:
- Zero skystone / shop / paid-ticket spending.
- Never enter Challenge Mode (paid entry).
- Safely intercept unequipped-hero warnings instead of auto-confirming.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from tasks.arena.unequipped_popup import (
    UNEQUIPPED_CN_TRIGGERS,
    UNEQUIPPED_EN_TRIGGERS,
    contains_forbidden_spending_text,
)

# Forbidden bottom-right "挑战模式" button rectangle on 1280x720 main screen.
CHALLENGE_MODE_FORBIDDEN_AREA = (700, 632, 880, 684)

HALL_FORBIDDEN_SPENDING_CN = (
    "挑战模式",
    "挑戰模式",
    "挑战入场",
    "挑戰入場",
    "入场券",
    "入場券",
    "门票",
    "門票",
)
HALL_FORBIDDEN_SPENDING_EN = (
    "challenge mode",
    "entry ticket",
)

UNRANKED_MARKERS = (
    "没有排名",
    "沒有排名",
    "没有分数",
    "沒有分數",
    "暂无分数",
    "暫無分數",
    "无排名",
    "無排名",
    "无分数",
    "無分數",
    "no rank",
    "no score",
    "unranked",
)

_RANKED_SCORE_RE = re.compile(
    r"(?:\d[\d,]{2,}\s*分|\d+(?:\.\d+)?\s*%|\d[\d,]*\s*名|前\s*\d|(?:\b(?:SSS|SS|S|A\+?|B|C|D)\b))"
)

SETTLEMENT_CONFIRM_LABELS = frozenset({"确认", "确定", "確認", "確定", "离开", "離開", "confirm", "leave", "ok"})
SETTLEMENT_FORBIDDEN_LABELS = frozenset({"再次挑战", "再次挑戰", "挑战模式", "挑戰模式", "retry", "challenge"})
SETTLEMENT_HEADER_MARKERS = ("战斗结束", "戰鬥結束", "最终分数", "最終分數", "达成级别", "達成級別", "最高分数", "最高分數", "battle result", "final score")


def _compact(text: str) -> str:
    return re.sub(r"[\s,，。.:：;；!！?？()（）\[\]【】'\"`·\-_/]+", "", text).lower()


def is_in_challenge_mode_zone(area: tuple[int, int, int, int]) -> bool:
    """Return True if ``area`` overlaps the forbidden Challenge Mode button."""
    ax1, ay1, ax2, ay2 = area
    fx1, fy1, fx2, fy2 = CHALLENGE_MODE_FORBIDDEN_AREA
    return not (ax2 <= fx1 or ax1 >= fx2 or ay2 <= fy1 or ay1 >= fy2)


def inspect_hall_modal_safety(texts: Iterable[str]) -> str | None:
    """Return a block reason if modal OCR text indicates spending or ungeared heroes.

    Returns:
        ``"spending"`` for any skystone/shop/purchase/challenge-ticket modal,
        ``"unequipped"`` for any unequipped-hero warning modal,
        ``None`` when no forbidden keywords appear.
    """
    parts = [str(item) for item in texts if item]
    if not parts:
        return None
    if contains_forbidden_spending_text(parts):
        return "spending"
    joined_lower = " ".join(parts).lower()
    compact = _compact(" ".join(parts))
    if any(kw in compact for kw in HALL_FORBIDDEN_SPENDING_CN) or any(
        kw in joined_lower for kw in HALL_FORBIDDEN_SPENDING_EN
    ):
        return "spending"
    if any(kw in compact for kw in UNEQUIPPED_CN_TRIGGERS) or any(
        kw in joined_lower for kw in UNEQUIPPED_EN_TRIGGERS
    ):
        return "unequipped"
    return None


def classify_hall_rank_status(
    rank_text: str | None,
    score_text: str | None = None,
    *,
    no_rank_template: bool = False,
    no_score_template: bool = False,
) -> str:
    """Classify Hall of Trials current-season score state.

    Returns:
        ``"unranked"`` when no score has been recorded this season,
        ``"ranked"`` when positive score/rank evidence is observed,
        ``"unknown"`` when neither can be confirmed safely.
    """
    if no_rank_template or no_score_template:
        return "unranked"

    combined = " ".join(part.strip() for part in (rank_text or "", score_text or "") if part and part.strip())
    if not combined:
        return "unknown"

    compact = _compact(combined)
    lower = combined.lower()
    if any(marker in compact or marker in lower for marker in UNRANKED_MARKERS):
        return "unranked"

    if _RANKED_SCORE_RE.search(combined):
        return "ranked"

    return "unknown"


def is_settlement_screen_text(texts: Iterable[str]) -> bool:
    """Return True when OCR texts indicate a Hall of Trials battle settlement screen."""
    joined = " ".join(str(t) for t in texts if t)
    if not joined:
        return False
    compact = _compact(joined)
    lower = joined.lower()
    return any(marker in compact or marker in lower for marker in SETTLEMENT_HEADER_MARKERS)


def pick_settlement_exit_box(
    boxes: Iterable[tuple[tuple[int, int, int, int], str]],
) -> tuple[int, int, int, int] | None:
    """Choose a safe Confirm/Leave button box from OCR detections on settlement.

    Refuses to select any box if forbidden spending text is present anywhere
    in the detections, and never clicks Retry/Challenge Mode buttons.
    """
    items = list(boxes)
    if inspect_hall_modal_safety(text for _, text in items) is not None:
        return None
    for box, text in items:
        label = _compact(text)
        if not label or label in SETTLEMENT_FORBIDDEN_LABELS:
            continue
        if label in SETTLEMENT_CONFIRM_LABELS and box[1] >= 460 and not is_in_challenge_mode_zone(box):
            return box
    return None

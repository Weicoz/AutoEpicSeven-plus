"""Deterministic Automaton Tower fallen-hero detection and zero-revive swap helpers.

All geometry and modal guards target the 1280x720 global_cn preparation screen:
- Fallen heroes display an orange heart-with-wings icon above their HP bar.
- Opening "管理队伍" slides out the right-hand roster sorted by Combat Power.
- Tapping the blue-yellow "+" button highlights blue-yellow circular swap
  targets centered >=137px below each slot's fallen-hero icon, preventing any
  accidental click on the revive icon.
- Any revive/Stigma/Skystone/shop modal is strictly cancelled and aborted.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from module.base.button import Button, ClickButton
from module.config import server
from tasks.automaton_tower.assets.assets_automaton_tower import (
    AUTOMATON_TOWER_DEAD_HERO_ICON,
    AUTOMATON_TOWER_SWAP_TARGET,
)

Area = tuple[int, int, int, int]


@dataclass(frozen=True)
class TowerTeamSlot:
    index: int
    name: str
    dead_search_area: Area
    swap_search_area: Area
    swap_click_area: Area


# Fixed 4-hero diamond formation on 1280x720 global_cn preparation screen.
# Each swap_click_area sits 137px..191px strictly below its dead_search_area.
TEAM_SLOTS: tuple[TowerTeamSlot, ...] = (
    TowerTeamSlot(
        index=0,
        name="left_back",
        dead_search_area=(240, 165, 360, 230),
        swap_search_area=(255, 310, 355, 410),
        swap_click_area=(281, 345, 321, 385),
    ),
    TowerTeamSlot(
        index=1,
        name="top",
        dead_search_area=(380, 90, 500, 155),
        swap_search_area=(385, 210, 485, 310),
        swap_click_area=(412, 244, 452, 284),
    ),
    TowerTeamSlot(
        index=2,
        name="bottom",
        dead_search_area=(400, 215, 520, 285),
        swap_search_area=(393, 374, 493, 474),
        swap_click_area=(423, 408, 463, 448),
    ),
    TowerTeamSlot(
        index=3,
        name="right_front",
        dead_search_area=(520, 125, 640, 195),
        swap_search_area=(516, 294, 616, 394),
        swap_click_area=(545, 331, 585, 371),
    ),
)

# Modal OCR bounds strictly exclude the y >= 630 persistent bottom control bar.
SWAP_MODAL_OCR_AREA: Area = (260, 110, 1020, 620)
SWAP_MODAL_CANCEL_MAX_CENTER_X = 580

# Zero-spend & zero-revive guard terms (checked case-insensitively).
FORBIDDEN_SWAP_MODAL_KEYWORDS: tuple[str, ...] = (
    "复活",
    "復活",
    "雌蕊",
    "治疗",
    "治療",
    "恢复",
    "恢復",
    "天空石",
    "购买",
    "購買",
    "商店",
    "revive",
    "stigma",
    "heal",
    "skystone",
    "purchase",
    "shop",
)

_CANCEL_LABELS: tuple[str, ...] = ("取消", "cancel", "关闭", "關閉", "返回", "close")
_CONFIRM_LABELS: tuple[str, ...] = ("确认", "確認", "确定", "確定", "不再显示", "不再顯示", "confirm", "ok")

_SLOT_DEAD_BUTTONS: dict[int, Button] = {}
_SLOT_SWAP_BUTTONS: dict[int, Button] = {}


def _normalize(text: str) -> str:
    return "".join(text.strip().lower().split())


def filter_swap_modal_texts(
    boxes: Iterable[tuple[Area, str]],
    modal_area: Area = SWAP_MODAL_OCR_AREA,
) -> list[str]:
    """Keep only OCR texts whose box center falls inside the centered modal region."""
    mx1, my1, mx2, my2 = modal_area
    kept: list[str] = []
    for box, text in boxes:
        if not text:
            continue
        x1, y1, x2, y2 = box
        cx = (x1 + x2) / 2.0
        cy = (y1 + y2) / 2.0
        if mx1 <= cx <= mx2 and my1 <= cy <= my2:
            kept.append(text)
    return kept


def inspect_swap_modal_safety(texts: Iterable[str]) -> str | None:
    """Return the first forbidden revive/spending keyword found, or None."""
    joined = _normalize(" ".join(t for t in texts if t))
    if not joined:
        return None
    for kw in FORBIDDEN_SWAP_MODAL_KEYWORDS:
        if kw in joined:
            return kw
    return None


def pick_swap_modal_cancel_box(
    boxes: Iterable[tuple[Area, str]],
    modal_area: Area = SWAP_MODAL_OCR_AREA,
) -> Area | None:
    """Pick the left-side Cancel box inside the modal region; never Confirm."""
    mx1, my1, mx2, my2 = modal_area
    best: tuple[float, Area] | None = None
    for box, text in boxes:
        norm = _normalize(text)
        if not norm:
            continue
        if any(lbl in norm for lbl in _CONFIRM_LABELS):
            continue
        if not any(lbl in norm for lbl in _CANCEL_LABELS):
            continue
        x1, y1, x2, y2 = box
        cx = (x1 + x2) / 2.0
        cy = (y1 + y2) / 2.0
        if not (mx1 <= cx < min(mx2, SWAP_MODAL_CANCEL_MAX_CENTER_X) and my1 <= cy <= my2):
            continue
        if best is None or cx < best[0]:
            best = (cx, box)
    return best[1] if best is not None else None


def build_slot_dead_button(slot: TowerTeamSlot) -> Button:
    cached = _SLOT_DEAD_BUTTONS.get(slot.index)
    if cached is not None:
        return cached
    base = AUTOMATON_TOWER_DEAD_HERO_ICON.buttons[0]
    btn = Button(
        file=base.file,
        area=base.area,
        search=slot.dead_search_area,
        color=base.color,
        button=slot.dead_search_area,
    )
    _SLOT_DEAD_BUTTONS[slot.index] = btn
    return btn


def build_slot_swap_button(slot: TowerTeamSlot) -> Button:
    cached = _SLOT_SWAP_BUTTONS.get(slot.index)
    if cached is not None:
        return cached
    base = AUTOMATON_TOWER_SWAP_TARGET.buttons[0]
    btn = Button(
        file=base.file,
        area=base.area,
        search=slot.swap_search_area,
        color=base.color,
        button=slot.swap_click_area,
    )
    _SLOT_SWAP_BUTTONS[slot.index] = btn
    return btn


def detect_dead_hero_slots(image, *, similarity: float = 0.82, threshold: int = 30) -> list[int]:
    """Return sorted indices of team slots displaying the orange fallen-hero icon."""
    if server.lang != "global_cn" or image is None:
        return []
    dead: list[int] = []
    for slot in TEAM_SLOTS:
        btn = build_slot_dead_button(slot)
        if btn.match_template_color(image, similarity=similarity, threshold=threshold):
            dead.append(slot.index)
    return dead


def detect_swap_target_slots(image, *, similarity: float = 0.85, threshold: int = 30) -> list[int]:
    """Return sorted indices of team slots displaying the blue-yellow swap circle."""
    if server.lang != "global_cn" or image is None:
        return []
    ready: list[int] = []
    for slot in TEAM_SLOTS:
        btn = build_slot_swap_button(slot)
        if btn.match_template_color(image, similarity=similarity, threshold=threshold):
            ready.append(slot.index)
    return ready


def swap_slot_click_button(slot_index: int) -> ClickButton:
    slot = TEAM_SLOTS[slot_index]
    return ClickButton(slot.swap_click_area, name=f"AUTOMATON_TOWER_SWAP_SLOT_{slot.index}")

"""Fail-closed Alchemist's Steeple (炼金术师之塔) weekly charm & monthly gem crafter.

Strictly zero-extract, zero-skystone, zero-equipment-spend, and fail-closed:
- Pure boundary layer for Tab 1 weekly charm cards, Tab 2 material/quota counters,
  stat row selection (strictly distinguishing flat vs percentage and forbidding Random),
  selected set OCR verification, forbidden extract-zone/keyword guards, and two-frame
  craft confirmation popup verification.
- Never calls ``handle_popup_confirm()``, ``ui_goto()``, or ``ui_additional()``.
- Permanently forbids clicking the ``萃取转换石`` button region or any text mentioning
  extract/decompose/sell/skystone/leif/molagora/powder-of-knowledge/purchase.
- Cancels any forbidden or mismatched confirmation popup via ``POPUP_CANCEL`` only and
  verifies dismissal; raises ``RequestHumanTakeover`` if undismissable or if returning
  to ``page_sanctuary`` fails.
- Weekly (Monday server reset) and monthly (1st-of-month server reset) completion stamps
  are persisted strictly AFTER verified completion AND verified safe return to
  ``page_sanctuary``. Insufficient material skips cleanly without locking out the cycle.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from module.base.button import Button, ButtonWrapper, ClickButton
from module.base.timer import Timer
from module.config.utils import server_time_offset
from module.exception import RequestHumanTakeover
from module.logger import logger
from module.ocr.language import resolve_ocr_lang
from module.ocr.ocr import OcrWhiteLetterOnComplexBackground
from tasks.base.assets.assets_base_page import BACK, SANCTUARY_CHECK
from tasks.base.assets.assets_base_popup import (
    POPUP_CANCEL,
    POPUP_CONFIRM,
    TOUCH_TO_CLOSE,
)
from tasks.base.ui import UI
from tasks.sanctuary.assets.assets_sanctuary import (
    ALCHEMISTS_TOWER,
    ALCHEMISTS_TOWER_CHECK,
)

# Verified Origin 8.8 global_cn 1280x720 coordinates (06b_alchemist / 06c_alchemist_tab2).
TAB_CHARM_BUTTON = ClickButton((18, 86, 86, 138), name="AlchemistTabCharm")
TAB_GEM_BUTTON = ClickButton((18, 162, 86, 214), name="AlchemistTabGem")
BACK_FALLBACK_BUTTON = ClickButton((23, 19, 66, 54), name="AlchemistBackFallback")

# Permanently forbidden zone covering the top-center-right ``萃取转换石`` button
# (live text bbox (704, 105, 793, 120), button frame ~(650, 88, 845, 138), padded
# through y=205 to also cover layout shifts up to (600, 110, 880, 200)).
FORBIDDEN_EXTRACT_ZONE: tuple[int, int, int, int] = (600, 75, 885, 205)

GEM_CRAFT_BUTTON_AREA: tuple[int, int, int, int] = (942, 646, 1222, 694)
POPUP_TEXT_AREA: tuple[int, int, int, int] = (220, 160, 1060, 620)
FULL_SCREEN_OCR_AREA: tuple[int, int, int, int] = (0, 0, 1280, 720)
HEADER_OCR_AREA: tuple[int, int, int, int] = (50, 10, 320, 62)
TAB1_CARDS_AREA: tuple[int, int, int, int] = (140, 220, 880, 560)
TAB2_SET_GRID_AREA: tuple[int, int, int, int] = (895, 175, 1260, 325)
TAB2_CENTER_INFO_AREA: tuple[int, int, int, int] = (160, 145, 860, 560)
TAB2_MATERIAL_AREA: tuple[int, int, int, int] = (220, 440, 720, 560)
TAB2_STAT_LIST_AREA: tuple[int, int, int, int] = (885, 355, 1265, 635)

WEEKLY_CHARM_LAST_DONE_PATH = "SanctuaryDaily.AlchemistTowerRuntime.WeeklyCharmLastDone"
MONTHLY_GEM_LAST_DONE_PATH = "SanctuaryDaily.AlchemistTowerRuntime.MonthlyGemLastDone"

MAX_WEEKLY_CRAFT_STEPS = 12
MAX_MONTHLY_CRAFT_STEPS = 4
POPUP_CANCEL_MAX_CLICKS = 3
ENTER_TOWER_TIMEOUT_SECONDS = 12.0
RETURN_SANCTUARY_TIMEOUT_SECONDS = 15.0
RETURN_SANCTUARY_BACK_INTERVAL_SECONDS = 1.2
MAX_RETURN_SANCTUARY_STEPS = 8
MAX_RETURN_SANCTUARY_POLLS = 60

_PUNCT_RE = re.compile(r"[\s!！?？.。:：;；,，·•\-—_()（）\[\]【】<>《》'\"“”‘’]+")
_COUNTER_RE = re.compile(r"([\d,]+)\s*[/／]\s*([\d,]+)")
_GOLD_COST_RE = re.compile(
    r"(?:(?:金币|金幣|gold)\s*[:：]?\s*([\d,]+)|([\d,]+)\s*(?:金币|金幣|gold))",
    re.IGNORECASE,
)

FORBIDDEN_ALCHEMIST_SPEND_RE = re.compile(
    r"萃取|分解|出售|天空石|钻石|鑽石|生命之叶|生命之葉|魔罗戈拉|魔羅戈拉|"
    r"知识罐|知識罐|购买|購買|充值|儲值|礼包|禮包|确认萃取|確認萃取|"
    r"skystone|leif|molagora|powder\s*of\s*knowledge|extract|sell|buy|purchase|top-?up|pack|bundle",
    re.IGNORECASE,
)

FORBIDDEN_EQUIPMENT_CONSUME_RE = re.compile(
    r"消耗[^，。,.\n]{0,10}(?:装备|裝備)(?!根源|强化石|強化石|转换石|轉換石)"
    r"|(?:装备|裝備)(?!根源|强化石|強化石|转换石|轉換石)[^，。,.\n]{0,6}(?:将被消耗|將被消耗|消耗)"
    r"|consume[^,.\n]{0,15}equipment(?!\s*(?:core|charm|conversion))"
    r"|equipment\s+will\s+be\s+consumed",
    re.IGNORECASE,
)

POPUP_CANCEL_LABELS = frozenset({
    "取消",
    "关闭",
    "關閉",
    "返回",
    "cancel",
    "close",
    "back",
    "no",
})

WEEKLY_CHARM_KINDS: dict[str, tuple[str, ...]] = {
    "equipment_charm": (
        "上级装备强化石",
        "上級裝備強化石",
        "greaterequipmentcharm",
        "equipmentcharm",
    ),
    "accessory_charm": (
        "上级饰品强化石",
        "上級飾品強化石",
        "greateraccessorycharm",
        "accessorycharm",
    ),
}

WEEKLY_CHARM_CONFIRM_KEYWORDS: dict[str, tuple[str, ...]] = {
    "equipment_charm": (
        "上级装备强化石",
        "上級裝備強化石",
        "装备强化石",
        "裝備強化石",
        "equipment charm",
    ),
    "accessory_charm": (
        "上级饰品强化石",
        "上級飾品強化石",
        "饰品强化石",
        "飾品強化石",
        "accessory charm",
    ),
}

CRAFT_BUTTON_LABELS = frozenset({
    "炼制",
    "煉製",
    "craft",
    "combine",
})

MONTHLY_GEM_SET_OPTIONS: tuple[str, ...] = (
    "Speed",
    "Counter",
    "Immunity",
    "Penetration",
    "Torrent",
    "Destruction",
    "Lifesteal",
    "Injury",
    "Protection",
    "Revenge",
    "Health",
    "Defense",
    "Attack",
    "Critical",
    "Hit",
    "Resist",
)

# Verified 6-column x 3-row set grid on 06c_alchemist_tab2.png:
# column centers x = 926, 987, 1048, 1109, 1170, 1231 (dx = 61px)
# visible row centers y = 200, 256 (dy = 56px); row 2 appears after 1 upward scroll.
# Every selection MUST pass post-click OCR verification via verify_selected_gem_set_name().
_SET_COL_X = (926, 987, 1048, 1109, 1170, 1231)
_SET_ROW_Y = (200, 256)

# Maps set_key -> (scroll_steps, visible_row_index, col_index)
MONTHLY_GEM_SET_GRID: dict[str, tuple[int, int, int]] = {
    "Attack": (0, 0, 0),
    "Defense": (0, 0, 1),
    "Health": (0, 0, 2),
    "Immunity": (0, 0, 3),
    "Speed": (0, 0, 4),
    "Critical": (0, 0, 5),
    "Destruction": (0, 1, 0),
    "Hit": (0, 1, 1),
    "Resist": (0, 1, 2),
    "Lifesteal": (0, 1, 3),
    "Counter": (0, 1, 5),
    "Protection": (1, 1, 0),
    "Injury": (1, 1, 1),
    "Penetration": (1, 1, 2),
    "Revenge": (1, 1, 3),
    "Torrent": (1, 1, 5),
}

MONTHLY_GEM_SET_KEYWORDS: dict[str, tuple[str, ...]] = {
    "Speed": ("速度", "speed"),
    "Counter": ("反击", "反擊", "counter"),
    "Immunity": ("免疫", "immunity"),
    "Penetration": ("穿透", "貫穿", "penetration"),
    "Torrent": ("激流", "torrent"),
    "Destruction": ("破灭", "破滅", "destruction"),
    "Lifesteal": ("吸血", "lifesteal"),
    "Injury": ("伤痕", "傷痕", "injury"),
    "Protection": ("守护", "守護", "protection"),
    "Revenge": ("报复", "報復", "复仇", "復仇", "revenge"),
    "Health": ("生命", "health"),
    "Defense": ("防御", "防禦", "defense"),
    "Attack": ("攻击", "攻擊", "attack"),
    "Critical": ("暴击", "暴擊", "critical"),
    "Hit": ("命中", "hit"),
    "Resist": ("抵抗", "resist"),
}

# Intentionally excludes Random to prevent wasting gem extraction powder.
MONTHLY_GEM_STAT_OPTIONS: tuple[str, ...] = (
    "Speed",
    "AttackPercent",
    "HealthPercent",
    "DefensePercent",
    "CritRate",
    "CritDamage",
    "Effectiveness",
    "EffectResistance",
    "AttackFlat",
    "HealthFlat",
    "DefenseFlat",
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


def normalize_alchemist_text(text: str | None) -> str:
    """Strip whitespace and punctuation and lowercase text for deterministic matching."""
    return _PUNCT_RE.sub("", str(text or "")).lower()


def _extract_ocr_item(item: Any) -> tuple[str, tuple[int, int, int, int]] | None:
    """Normalize BoxedResult, dict (e.g. 06b_alchemist.json), or (text, box) tuple."""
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


def is_in_forbidden_extract_zone(area: tuple[int, int, int, int]) -> bool:
    """Return True if ``area`` overlaps the permanently forbidden ``萃取转换石`` zone."""
    if len(area) != 4:
        return True
    ax1, ay1, ax2, ay2 = area
    zx1, zy1, zx2, zy2 = FORBIDDEN_EXTRACT_ZONE
    return ax1 < zx2 and ax2 > zx1 and ay1 < zy2 and ay2 > zy1


def contains_forbidden_alchemist_spend_text(text: str | None) -> bool:
    """Return True if text mentions extraction, decomposition, selling, or premium currency."""
    raw = str(text or "")
    if not raw.strip():
        return False
    if FORBIDDEN_ALCHEMIST_SPEND_RE.search(raw):
        return True
    normalized = normalize_alchemist_text(raw)
    return bool(normalized and FORBIDDEN_ALCHEMIST_SPEND_RE.search(normalized))


def _parse_int_token(token: str) -> int | None:
    cleaned = token.replace(",", "").strip()
    if not cleaned.isdigit():
        return None
    return int(cleaned)


@dataclass(frozen=True)
class WeeklyCharmCard:
    """Parsed state of one Tab 1 weekly charm card."""

    kind: str
    title: str
    remain: int | None
    total: int | None
    craft_button_area: tuple[int, int, int, int] | None
    status: str  # 'craftable' | 'done' | 'unknown'


def parse_weekly_charm_cards(ocr_results: Sequence[Any]) -> dict[str, WeeklyCharmCard]:
    """Parse Tab 1 weekly charm cards (``上级装备强化石`` and ``上级饰品强化石``).

    Fail-closed rules:
    - ``remain == 0`` with valid ``total > 0`` -> ``status='done'``.
    - ``0 < remain <= total`` with safe ``炼制`` button -> ``status='craftable'``.
    - Missing title, unparseable quota, ``remain > total``, or missing safe button
      -> ``status='unknown'`` (never treated as completed).
    """
    parsed_items: list[tuple[str, str, tuple[int, int, int, int], float, float]] = []
    for row in ocr_results:
        item = _extract_ocr_item(row)
        if item is None:
            continue
        text, box = item
        norm = normalize_alchemist_text(text)
        if not norm:
            continue
        cx = (box[0] + box[2]) / 2.0
        cy = (box[1] + box[3]) / 2.0
        parsed_items.append((text, norm, box, cx, cy))

    results: dict[str, WeeklyCharmCard] = {}
    for kind, title_keywords in WEEKLY_CHARM_KINDS.items():
        title_hit = None
        for text, norm, box, cx, cy in parsed_items:
            if cy < 70 or cx >= 880:
                continue
            if any(kw in norm for kw in title_keywords):
                title_hit = (text, box, cx, cy)
                break
        if title_hit is None:
            results[kind] = WeeklyCharmCard(
                kind=kind,
                title="",
                remain=None,
                total=None,
                craft_button_area=None,
                status="unknown",
            )
            continue

        title_text, _, title_cx, title_cy = title_hit
        remain: int | None = None
        total: int | None = None
        craft_area: tuple[int, int, int, int] | None = None

        for text, norm, box, cx, cy in parsed_items:
            dy = cy - title_cy
            if not (20 <= dy <= 130 and abs(cx - title_cx) <= 130):
                continue
            if remain is None:
                m = _COUNTER_RE.search(text)
                if m:
                    r_val = _parse_int_token(m.group(1))
                    t_val = _parse_int_token(m.group(2))
                    if r_val is not None and t_val is not None and t_val > 0 and 0 <= r_val <= t_val:
                        remain, total = r_val, t_val
            if (
                craft_area is None
                and norm in CRAFT_BUTTON_LABELS
                and not is_in_forbidden_extract_zone(box)
                and not contains_forbidden_alchemist_spend_text(text)
            ):
                craft_area = box

        if remain is not None and total is not None:
            if remain == 0:
                status = "done"
            elif craft_area is not None:
                status = "craftable"
            else:
                status = "unknown"
        else:
            status = "unknown"

        results[kind] = WeeklyCharmCard(
            kind=kind,
            title=title_text,
            remain=remain,
            total=total,
            craft_button_area=craft_area,
            status=status,
        )
    return results


def _parse_material_counter_by_labels(
    ocr_results: Sequence[Any],
    *,
    label_keywords: tuple[str, ...],
    fallback_area: tuple[int, int, int, int] | None = None,
    min_required: int = 1,
) -> tuple[int, int] | None:
    parsed_items: list[tuple[str, str, tuple[int, int, int, int], float, float]] = []
    for row in ocr_results:
        item = _extract_ocr_item(row)
        if item is None:
            continue
        text, box = item
        cx = (box[0] + box[2]) / 2.0
        cy = (box[1] + box[3]) / 2.0
        # Always ignore top resource bar (stamina 331/360, gold, skystone).
        if cy < 70:
            continue
        parsed_items.append((text, normalize_alchemist_text(text), box, cx, cy))

    # 1) Direct single-token match like "所需材料 181/84" or "装备根源 320/80".
    for text, norm, _, _, _ in parsed_items:
        if any(kw in norm for kw in label_keywords):
            m = _COUNTER_RE.search(text)
            if m:
                cur = _parse_int_token(m.group(1))
                req = _parse_int_token(m.group(2))
                if cur is not None and req is not None and req >= min_required:
                    return cur, req

    # 2) Label box paired with a nearby counter box on the same row or directly beneath.
    label_boxes = [
        (cx, cy)
        for _, norm, _, cx, cy in parsed_items
        if any(kw in norm for kw in label_keywords)
    ]
    if label_boxes:
        candidates: list[tuple[float, int, int]] = []
        for text, _, _, cx, cy in parsed_items:
            m = _COUNTER_RE.search(text)
            if not m:
                continue
            cur = _parse_int_token(m.group(1))
            req = _parse_int_token(m.group(2))
            if cur is None or req is None or req < min_required:
                continue
            for lcx, lcy in label_boxes:
                same_row = abs(cy - lcy) <= 45 and cx >= lcx - 30
                below_label = 0 < (cy - lcy) <= 110 and abs(cx - lcx) <= 260
                if same_row or below_label:
                    dist = abs(cy - lcy) * 3.0 + abs(cx - lcx)
                    candidates.append((dist, cur, req))
        if candidates:
            candidates.sort(key=lambda entry: entry[0])
            return candidates[0][1], candidates[0][2]

    # 3) Fallback within an explicit material ROI if unambiguous.
    if fallback_area is not None:
        fx1, fy1, fx2, fy2 = fallback_area
        area_hits: list[tuple[int, int]] = []
        for text, _, _, cx, cy in parsed_items:
            if not (fx1 <= cx <= fx2 and fy1 <= cy <= fy2):
                continue
            m = _COUNTER_RE.search(text)
            if not m:
                continue
            cur = _parse_int_token(m.group(1))
            req = _parse_int_token(m.group(2))
            if cur is not None and req is not None and req >= max(min_required, 10):
                area_hits.append((cur, req))
        if len(area_hits) == 1:
            return area_hits[0]

    return None


def parse_monthly_gem_material_counter(
    ocr_results: Sequence[Any],
) -> tuple[int, int] | None:
    """Parse Tab 2 gem powder counter ``current/required`` (e.g. ``181/84``)."""
    return _parse_material_counter_by_labels(
        ocr_results,
        label_keywords=("所需材料", "材料", "萃取粉", "required", "material"),
        fallback_area=TAB2_MATERIAL_AREA,
        min_required=1,
    )


def parse_equipment_core_counter(
    ocr_results: Sequence[Any],
) -> tuple[int, int] | None:
    """Parse Tab 1 equipment core stock/cost ``current/required``."""
    return _parse_material_counter_by_labels(
        ocr_results,
        label_keywords=(
            "装备根源",
            "裝備根源",
            "所需材料",
            "材料",
            "equipmentcore",
            "required",
        ),
        fallback_area=(200, 380, 1060, 620),
        min_required=5,
    )


def has_enough_material(
    current: int | None,
    required: int | None,
    floor: int = 0,
) -> bool:
    """Fail-closed stock check: requires valid positive ``required`` and ``current >= required + floor``."""
    if current is None or required is None:
        return False
    if current < 0 or required <= 0 or floor < 0:
        return False
    return current >= required + floor


def parse_monthly_gem_set_quota(
    ocr_results: Sequence[Any],
) -> tuple[int, int] | None:
    """Parse the selected set's remaining monthly craft quota (e.g. ``2/2``, ``1/2``, ``0/2``).

    Explicitly ignores the static top banner ``各套装每月可炼制2次`` so it never
    mistakes global help text for a live remaining quota.
    """
    parsed_items: list[tuple[str, str, tuple[int, int, int, int], float, float]] = []
    for row in ocr_results:
        item = _extract_ocr_item(row)
        if item is None:
            continue
        text, box = item
        cx = (box[0] + box[2]) / 2.0
        cy = (box[1] + box[3]) / 2.0
        if cy < 70:
            continue
        norm = normalize_alchemist_text(text)
        # Skip static global top-banner description "各套装每月可炼制2次".
        if cy < 155 and ("各套装" in norm or "各套裝" in norm or "eachset" in norm):
            continue
        parsed_items.append((text, norm, box, cx, cy))

    # 1) Explicit exhausted phrasing.
    for text, norm, _, _, _ in parsed_items:
        if (
            "已用完" in norm
            or "次数不足" in norm
            or "次數不足" in norm
            or "已达上限" in norm
            or "已達上限" in norm
            or "可炼制0次" in norm
            or "可煉製0次" in norm
            or "limitreached" in norm
            or "0remaining" in norm
        ):
            return 0, 2

    # 2) Explicit quota context (本月/每月/剩余/可炼制 + N/2).
    quota_keywords = (
        "本月",
        "每月",
        "剩余",
        "剩餘",
        "可炼制",
        "可煉製",
        "monthly",
        "remaining",
    )
    for text, norm, _, _, _ in parsed_items:
        if any(kw in norm for kw in quota_keywords):
            m = _COUNTER_RE.search(text)
            if m:
                rem = _parse_int_token(m.group(1))
                tot = _parse_int_token(m.group(2))
                if rem is not None and tot is not None and 1 <= tot <= 2 and 0 <= rem <= tot:
                    return rem, tot
            m_times = re.search(r"(?:可炼制|可煉製|剩余|剩餘)\s*(\d+)\s*次", text)
            if m_times:
                rem = int(m_times.group(1))
                if 0 <= rem <= 2:
                    return rem, 2

    # 3) Nearby counter paired with a quota label box.
    label_positions = [
        (cx, cy)
        for _, norm, _, cx, cy in parsed_items
        if any(kw in norm for kw in quota_keywords)
    ]
    if label_positions:
        for text, _, _, cx, cy in parsed_items:
            m = _COUNTER_RE.search(text)
            if not m:
                continue
            rem = _parse_int_token(m.group(1))
            tot = _parse_int_token(m.group(2))
            if rem is None or tot is None or not (1 <= tot <= 2 and 0 <= rem <= tot):
                continue
            for lcx, lcy in label_positions:
                if abs(cy - lcy) <= 45 and abs(cx - lcx) <= 280:
                    return rem, tot

    # 4) Standalone N/2 counter inside center info area (excluding material row).
    material_ys = [
        cy for _, norm, _, _, cy in parsed_items if "所需材料" in norm or "required" in norm
    ]
    for text, _, _, cx, cy in parsed_items:
        if not (160 <= cx <= 860 and 145 <= cy <= 560):
            continue
        if any(abs(cy - my) <= 35 for my in material_ys):
            continue
        m = _COUNTER_RE.search(text)
        if m:
            rem = _parse_int_token(m.group(1))
            tot = _parse_int_token(m.group(2))
            if rem is not None and tot == 2 and 0 <= rem <= 2:
                return rem, tot

    return None


def _matches_stat_label(raw_text: str, stat_key: str) -> bool:
    """Strictly match a stat label, distinguishing flat vs percentage and rejecting Random."""
    if stat_key not in MONTHLY_GEM_STAT_OPTIONS:
        return False
    raw = str(raw_text or "").strip()
    norm = normalize_alchemist_text(raw)
    if not norm:
        return False
    if "随机" in norm or "隨機" in norm or "random" in norm:
        return False

    has_percent = ("%" in raw) or ("％" in raw) or ("percent" in norm) or ("百分比" in norm)

    if stat_key == "Speed":
        return norm in ("速度", "speed")
    if stat_key == "AttackFlat":
        return (not has_percent) and norm in ("攻击力", "攻擊力", "攻击", "攻擊", "attack")
    if stat_key == "AttackPercent":
        return has_percent and any(k in norm for k in ("攻击力", "攻擊力", "攻击", "攻擊", "attack"))
    if stat_key == "DefenseFlat":
        return (not has_percent) and norm in ("防御力", "防禦力", "防御", "防禦", "defense")
    if stat_key == "DefensePercent":
        return has_percent and any(k in norm for k in ("防御力", "防禦力", "防御", "防禦", "defense"))
    if stat_key == "HealthFlat":
        return (not has_percent) and norm in ("生命值", "生命", "health")
    if stat_key == "HealthPercent":
        return has_percent and any(k in norm for k in ("生命值", "生命", "health"))
    if stat_key == "CritRate":
        if any(bad in norm for bad in ("伤害", "傷害", "damage")):
            return False
        return any(
            k in norm
            for k in (
                "暴击率",
                "暴擊率",
                "暴击几率",
                "暴擊機率",
                "criticalhitchance",
                "critchance",
                "critrate",
            )
        )
    if stat_key == "CritDamage":
        return any(
            k in norm
            for k in (
                "暴击伤害",
                "暴擊傷害",
                "criticalhitdamage",
                "critdamage",
            )
        )
    if stat_key == "Effectiveness":
        return any(k in norm for k in ("效果命中", "effectiveness"))
    if stat_key == "EffectResistance":
        return any(k in norm for k in ("效果抗性", "effectresistance"))
    return False


def find_monthly_gem_stat_button(
    ocr_results: Sequence[Any],
    stat_key: str,
) -> tuple[str, tuple[int, int, int, int]] | None:
    """Locate the target stat row in Tab 2 ``选择能力值``, strictly rejecting Random & wrong flat/%."""
    if stat_key not in MONTHLY_GEM_STAT_OPTIONS:
        return None
    for row in ocr_results:
        item = _extract_ocr_item(row)
        if item is None:
            continue
        text, box = item
        cx = (box[0] + box[2]) / 2.0
        cy = (box[1] + box[3]) / 2.0
        if cy < 340 or cx < 860:
            continue
        if is_in_forbidden_extract_zone(box) or contains_forbidden_alchemist_spend_text(text):
            continue
        if _matches_stat_label(text, stat_key):
            return text, box
    return None


def verify_selected_gem_set_name(
    ocr_results: Sequence[Any],
    set_key: str,
) -> bool:
    """Verify via center-panel OCR that the currently selected gem matches ``set_key``.

    Reads only the center preview/info panel (``x < 880, y >= 70``) so stat labels
    in the right-hand ``选择能力值`` list (e.g. ``速度``, ``攻击力``) can never
    cause a false positive. Also rejects conflicting other set names.
    """
    target_keywords = MONTHLY_GEM_SET_KEYWORDS.get(set_key)
    if not target_keywords:
        return False

    center_texts: list[str] = []
    for row in ocr_results:
        item = _extract_ocr_item(row)
        if item is None:
            continue
        text, box = item
        cx = (box[0] + box[2]) / 2.0
        cy = (box[1] + box[3]) / 2.0
        if cy < 70 or cx >= 880:
            continue
        norm = normalize_alchemist_text(text)
        # Skip static banner "可萃取转换石炼制新转换石" and generic unselected placeholder.
        if "可萃取" in norm or "各套装" in norm or "各套裝" in norm:
            continue
        center_texts.append(norm)

    if not center_texts:
        return False

    joined = " ".join(center_texts)
    matched_target = any(kw in joined for kw in target_keywords)
    if not matched_target:
        return False

    # Reject if another distinct set name explicitly appears in the center preview.
    for other_set, other_keywords in MONTHLY_GEM_SET_KEYWORDS.items():
        if other_set == set_key:
            continue
        if any(
            (kw + "套装" in joined)
            or (kw + "套裝" in joined)
            or (kw + "转换石" in joined)
            or (kw + "轉換石" in joined)
            or (kw + "set" in joined)
            or (kw + "gem" in joined)
            for kw in other_keywords
        ):
            return False
    return True


def verify_alchemist_craft_confirm_popup(
    ocr_texts: Sequence[Any],
    expected_product_keywords: Sequence[str],
    *,
    max_gold_cost: int | None = None,
) -> tuple[bool, str]:
    """Fail-closed pure validator for the final craft confirmation popup.

    Checks:
    1. Non-empty OCR text.
    2. Zero forbidden spend/extract/currency/equipment-consume keywords.
    3. Optional gold cost ceiling if ``max_gold_cost`` is specified.
    4. Product name in popup matches at least one expected product keyword.
    """
    texts: list[str] = []
    for entry in ocr_texts:
        if isinstance(entry, str):
            s = entry.strip()
            if s:
                texts.append(s)
        else:
            parsed = _extract_ocr_item(entry)
            if parsed is not None:
                texts.append(parsed[0])

    if not texts:
        return False, "empty_popup_ocr"

    joined_raw = " ".join(texts)
    for text in texts:
        if contains_forbidden_alchemist_spend_text(text):
            return False, "forbidden_spend_detected"
        if FORBIDDEN_EQUIPMENT_CONSUME_RE.search(text):
            return False, "equipment_consume_detected"

    if contains_forbidden_alchemist_spend_text(joined_raw):
        return False, "forbidden_spend_detected"
    if FORBIDDEN_EQUIPMENT_CONSUME_RE.search(joined_raw):
        return False, "equipment_consume_detected"

    if max_gold_cost is not None:
        for match in _GOLD_COST_RE.finditer(joined_raw):
            token = match.group(1) or match.group(2)
            gold_val = _parse_int_token(token)
            if gold_val is not None and gold_val > max_gold_cost:
                return False, "gold_cost_exceeded"

    joined_norm = normalize_alchemist_text(joined_raw)
    expected_norms = [normalize_alchemist_text(kw) for kw in expected_product_keywords if kw]
    if not expected_norms or not any(kw in joined_norm for kw in expected_norms):
        return False, "product_mismatch"

    return True, "ok"


def _parse_iso_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return datetime.fromisoformat(value.strip())
        except ValueError:
            return None
    return None


def _resolve_server_update_hm(config) -> tuple[int, int]:
    update_str = None
    cross_get = getattr(config, "cross_get", None)
    if callable(cross_get):
        update_str = cross_get("SanctuaryDaily.Scheduler.ServerUpdate", default=None)
    if not update_str:
        update_str = getattr(config, "Scheduler_ServerUpdate", None)
    if not update_str:
        update_str = "02:00"
    first_part = str(update_str).replace(" ", "").split(",")[0]
    if ":" in first_part:
        try:
            h_str, m_str = first_part.split(":", 1)
            return int(h_str), int(m_str)
        except ValueError:
            pass
    return 2, 0


def _last_monday_reset_time(config, *, now: datetime | None = None) -> datetime:
    """Compute the latest server Monday reset timestamp aligned with ``server_time_offset()``."""
    hour, minute = _resolve_server_update_hm(config)
    local_now = now if now is not None else datetime.now()
    diff = server_time_offset()
    server_now = local_now - diff
    server_day = server_now - timedelta(hours=hour, minutes=minute)
    monday_server = (server_day - timedelta(days=server_day.weekday())).replace(
        hour=hour, minute=minute, second=0, microsecond=0
    )
    return monday_server + diff


def _last_month_reset_time(config, *, now: datetime | None = None) -> datetime:
    """Compute the latest server 1st-of-month reset timestamp aligned with ``server_time_offset()``."""
    hour, minute = _resolve_server_update_hm(config)
    local_now = now if now is not None else datetime.now()
    diff = server_time_offset()
    server_now = local_now - diff
    server_day = server_now - timedelta(hours=hour, minutes=minute)
    month_start_server = server_day.replace(
        day=1, hour=hour, minute=minute, second=0, microsecond=0
    )
    return month_start_server + diff


def _config_bool_strict(config, attr_name: str, cross_path: str) -> bool:
    val = getattr(config, attr_name, None)
    if val is None:
        cross_get = getattr(config, "cross_get", None)
        if callable(cross_get):
            val = cross_get(cross_path, default=False)
    return val is True


def _config_int_nonneg(config, attr_name: str, cross_path: str, default: int = 0) -> int:
    val: Any = getattr(config, attr_name, None)
    if val is None:
        cross_get = getattr(config, "cross_get", None)
        if callable(cross_get):
            val = cross_get(cross_path, default=default)
    if val is None:
        return default
    try:
        parsed = int(val)
    except (TypeError, ValueError):
        return default
    return max(0, parsed)


def _config_str(config, attr_name: str, cross_path: str, default: str) -> str:
    val = getattr(config, attr_name, None)
    if val is None:
        cross_get = getattr(config, "cross_get", None)
        if callable(cross_get):
            val = cross_get(cross_path, default=default)
    return str(val or default).strip()


def is_weekly_charm_enabled(config) -> bool:
    return _config_bool_strict(
        config,
        "AlchemistTower_WeeklyCharmEnable",
        "SanctuaryDaily.AlchemistTower.WeeklyCharmEnable",
    )


def is_monthly_gem_enabled(config) -> bool:
    return _config_bool_strict(
        config,
        "AlchemistTower_MonthlyGemEnable",
        "SanctuaryDaily.AlchemistTower.MonthlyGemEnable",
    )


def is_alchemist_tower_enabled(config) -> bool:
    return is_weekly_charm_enabled(config) or is_monthly_gem_enabled(config)


def _read_runtime_stamp(config, attr_name: str, cross_path: str) -> datetime | None:
    raw = None
    cross_get = getattr(config, "cross_get", None)
    if callable(cross_get):
        raw = cross_get(cross_path, default=None)
    if not raw:
        raw = getattr(config, attr_name, None)
    return _parse_iso_datetime(raw)


def _write_runtime_stamp(config, attr_name: str, cross_path: str, now: datetime | None) -> None:
    stamp = (now or datetime.now()).replace(microsecond=0).isoformat()
    cross_set = getattr(config, "cross_set", None)
    if callable(cross_set):
        cross_set(cross_path, stamp)
    else:
        setattr(config, attr_name, stamp)


def is_weekly_charm_done_this_week(config, *, now: datetime | None = None) -> bool:
    last_done = _read_runtime_stamp(
        config, "AlchemistTowerRuntime_WeeklyCharmLastDone", WEEKLY_CHARM_LAST_DONE_PATH
    )
    if last_done is None:
        return False
    reset = _last_monday_reset_time(config, now=now)
    if last_done.tzinfo is None and reset.tzinfo is not None:
        last_done = last_done.replace(tzinfo=reset.tzinfo)
    elif last_done.tzinfo is not None and reset.tzinfo is None:
        reset = reset.replace(tzinfo=last_done.tzinfo)
    return last_done >= reset


def mark_weekly_charm_done(config, *, now: datetime | None = None) -> None:
    _write_runtime_stamp(
        config, "AlchemistTowerRuntime_WeeklyCharmLastDone", WEEKLY_CHARM_LAST_DONE_PATH, now
    )
    logger.info("AlchemistTower: persisted WeeklyCharmLastDone stamp")


def is_monthly_gem_done_this_month(config, *, now: datetime | None = None) -> bool:
    last_done = _read_runtime_stamp(
        config, "AlchemistTowerRuntime_MonthlyGemLastDone", MONTHLY_GEM_LAST_DONE_PATH
    )
    if last_done is None:
        return False
    reset = _last_month_reset_time(config, now=now)
    if last_done.tzinfo is None and reset.tzinfo is not None:
        last_done = last_done.replace(tzinfo=reset.tzinfo)
    elif last_done.tzinfo is not None and reset.tzinfo is None:
        reset = reset.replace(tzinfo=last_done.tzinfo)
    return last_done >= reset


def mark_monthly_gem_done(config, *, now: datetime | None = None) -> None:
    _write_runtime_stamp(
        config, "AlchemistTowerRuntime_MonthlyGemLastDone", MONTHLY_GEM_LAST_DONE_PATH, now
    )
    logger.info("AlchemistTower: persisted MonthlyGemLastDone stamp")


def should_run_alchemist_tower(config, *, now: datetime | None = None) -> bool:
    """Return True only when at least one Alchemist Tower feature is enabled and due."""
    need_weekly = is_weekly_charm_enabled(config) and not is_weekly_charm_done_this_week(
        config, now=now
    )
    need_monthly = is_monthly_gem_enabled(config) and not is_monthly_gem_done_this_month(
        config, now=now
    )
    return need_weekly or need_monthly


def get_gem_set_click_spec(set_key: str) -> tuple[int, tuple[int, int, int, int]] | None:
    """Return ``(scroll_steps, click_area)`` for ``set_key`` inside Tab 2 set grid."""
    grid_pos = MONTHLY_GEM_SET_GRID.get(set_key)
    if grid_pos is None:
        return None
    scroll_steps, row_idx, col_idx = grid_pos
    cx = _SET_COL_X[col_idx]
    cy = _SET_ROW_Y[row_idx]
    area = (cx - 18, cy - 18, cx + 18, cy + 18)
    if is_in_forbidden_extract_zone(area):
        return None
    return scroll_steps, area


class AlchemistTower(UI):
    """Fail-closed Alchemist's Steeple weekly charm & monthly gem state machine."""

    MAX_WEEKLY_CRAFT_STEPS = MAX_WEEKLY_CRAFT_STEPS
    MAX_MONTHLY_CRAFT_STEPS = MAX_MONTHLY_CRAFT_STEPS
    POPUP_CANCEL_MAX_CLICKS = POPUP_CANCEL_MAX_CLICKS
    ENTER_TOWER_TIMEOUT_SECONDS = ENTER_TOWER_TIMEOUT_SECONDS
    RETURN_SANCTUARY_TIMEOUT_SECONDS = RETURN_SANCTUARY_TIMEOUT_SECONDS
    RETURN_SANCTUARY_BACK_INTERVAL_SECONDS = RETURN_SANCTUARY_BACK_INTERVAL_SECONDS
    MAX_RETURN_SANCTUARY_STEPS = MAX_RETURN_SANCTUARY_STEPS
    MAX_RETURN_SANCTUARY_POLLS = MAX_RETURN_SANCTUARY_POLLS

    def __init__(self, config, device=None, task="SanctuaryDaily"):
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

    def _safe_click(
        self,
        area: tuple[int, int, int, int],
        name: str,
        *,
        label_text: str = "",
    ) -> bool:
        """Click an area only after verifying it is outside the forbidden extract zone & safe."""
        if is_in_forbidden_extract_zone(area):
            logger.critical(
                f"AlchemistTower: REFUSED click on forbidden extract zone {area} ({name})"
            )
            return False
        if label_text and contains_forbidden_alchemist_spend_text(label_text):
            logger.critical(
                f"AlchemistTower: REFUSED click on forbidden spend text {label_text!r} ({name})"
            )
            return False
        self.device.click(ClickButton(area, name=name))
        return True

    def _find_ocr_cancel_button(
        self, items: Sequence[tuple[str, tuple[int, int, int, int]]]
    ) -> tuple[str, tuple[int, int, int, int]] | None:
        for text, box in items:
            if (
                normalize_alchemist_text(text) in POPUP_CANCEL_LABELS
                and not is_in_forbidden_extract_zone(box)
            ):
                return text, box
        return None

    def _cancel_popup_or_raise(self, *, reason: str) -> None:
        """Dismiss any blocking/unexpected popup via POPUP_CANCEL only, or raise RequestHumanTakeover."""
        logger.warning(
            f"AlchemistTower: cancelling popup ({reason}) fail-closed without clicking POPUP_CONFIRM"
        )
        for attempt in range(self.POPUP_CANCEL_MAX_CLICKS):
            if self.device.image is None:
                self.device.screenshot()
            if self._appear_button(POPUP_CANCEL):
                self.device.click(POPUP_CANCEL)
            else:
                items = self._ocr_area_items(POPUP_TEXT_AREA, "AlchemistPopupCancel")
                cancel_btn = self._find_ocr_cancel_button(items)
                if cancel_btn is None:
                    message = (
                        f"AlchemistTower: blocking popup ({reason}) has no safe cancel button; "
                        "refusing to click POPUP_CONFIRM."
                    )
                    logger.critical(message)
                    raise RequestHumanTakeover(message)
                self.device.click(ClickButton(cancel_btn[1], name="AlchemistPopupCancelOcr"))

            self._sleep_if_supported(0.3)
            self.device.screenshot()
            if not self._appear_button(POPUP_CANCEL) and not self._appear_button(POPUP_CONFIRM):
                return
            logger.warning(
                f"AlchemistTower: popup ({reason}) still visible after cancel attempt "
                f"{attempt + 1}/{self.POPUP_CANCEL_MAX_CLICKS}"
            )

        message = (
            f"AlchemistTower: popup ({reason}) remained visible after "
            f"{self.POPUP_CANCEL_MAX_CLICKS} cancel attempts; human takeover required."
        )
        logger.critical(message)
        raise RequestHumanTakeover(message)

    def _dismiss_safe_reward_overlay(self) -> bool:
        """Close post-craft reward overlay via TOUCH_TO_CLOSE only when zero forbidden text appears."""
        timeout = Timer(6.0, count=12).start()
        while not timeout.reached():
            if self.device.image is None:
                self.device.screenshot()
            if self._appear_button(POPUP_CANCEL):
                self._cancel_popup_or_raise(reason="unexpected_popup_after_craft")
                return False
            if self._appear_button(TOUCH_TO_CLOSE):
                items = self._ocr_area_items(POPUP_TEXT_AREA, "AlchemistRewardOverlay")
                filtered = [
                    t
                    for t, box in items
                    if box[1] >= 155
                    and "可萃取" not in normalize_alchemist_text(t)
                    and "各套装" not in normalize_alchemist_text(t)
                    and "各套裝" not in normalize_alchemist_text(t)
                ]
                joined = " ".join(filtered)
                if contains_forbidden_alchemist_spend_text(joined):
                    self._cancel_popup_or_raise(reason="forbidden_text_on_reward_overlay")
                    return False
                self.device.click(TOUCH_TO_CLOSE)
                self._sleep_if_supported(0.3)
                self.device.screenshot()
                if not self._appear_button(TOUCH_TO_CLOSE):
                    return True
                continue
            return True
        return True

    def _confirm_craft_popup_two_frames(
        self,
        expected_product_keywords: Sequence[str],
        *,
        max_gold_cost: int | None = None,
    ) -> bool:
        """Require two consecutive fresh frames of the craft confirmation popup to pass validation.

        If either frame contains forbidden spend/extract text or mismatches the expected
        product name, cancels via ``POPUP_CANCEL`` (or raises ``RequestHumanTakeover``)
        and returns ``False`` without ever clicking ``POPUP_CONFIRM``.
        """
        wait_timer = Timer(5.0, count=10).start()
        while not wait_timer.reached():
            if self.device.image is None:
                self.device.screenshot()
            if self._appear_button(POPUP_CONFIRM) or self._appear_button(POPUP_CANCEL):
                break
            self._sleep_if_supported(0.25)
            self.device.screenshot()
        else:
            logger.warning("AlchemistTower: craft confirmation popup did not appear")
            return False

        for frame_idx in range(2):
            if frame_idx > 0:
                self._sleep_if_supported(0.2)
                self.device.screenshot()
            if not self._appear_button(POPUP_CONFIRM):
                if self._appear_button(POPUP_CANCEL):
                    self._cancel_popup_or_raise(reason="confirm_button_missing")
                return False
            popup_items = self._ocr_area_items(
                POPUP_TEXT_AREA, f"AlchemistConfirmFrame{frame_idx + 1}"
            )
            ok, reason = verify_alchemist_craft_confirm_popup(
                popup_items,
                expected_product_keywords,
                max_gold_cost=max_gold_cost,
            )
            if not ok:
                logger.warning(
                    f"AlchemistTower: confirmation popup rejected on frame {frame_idx + 1} "
                    f"(reason={reason}); cancelling fail-closed"
                )
                self._cancel_popup_or_raise(reason=f"confirm_rejected_{reason}")
                return False

        self.device.click(POPUP_CONFIRM)
        self._sleep_if_supported(0.4)
        self.device.screenshot()
        return self._dismiss_safe_reward_overlay()

    def _is_in_alchemist_tower(self) -> bool:
        if self._appear_button(ALCHEMISTS_TOWER_CHECK):
            return True
        header_items = self._ocr_area_items(HEADER_OCR_AREA, "AlchemistHeaderCheck")
        joined = normalize_alchemist_text(" ".join(t for t, _ in header_items))
        return any(
            kw in joined for kw in ("炼金术师之塔", "煉金術師之塔", "alchemist")
        )

    def _is_in_sanctuary(self) -> bool:
        return self._appear_button(SANCTUARY_CHECK)

    def _enter_alchemist_tower(self) -> bool:
        """Enter Alchemist's Steeple from ``page_sanctuary`` without calling ``ui_goto()``."""
        if self.device.image is None:
            self.device.screenshot()
        if self._appear_button(POPUP_CANCEL) or self._appear_button(POPUP_CONFIRM):
            self._cancel_popup_or_raise(reason="popup_before_enter_tower")
            return False
        if self._is_in_alchemist_tower():
            return True

        timeout = Timer(self.ENTER_TOWER_TIMEOUT_SECONDS, count=20).start()
        retry = Timer(1.5, count=0).clear()
        while not timeout.reached():
            if self._appear_button(POPUP_CANCEL) or self._appear_button(POPUP_CONFIRM):
                self._cancel_popup_or_raise(reason="popup_while_entering_tower")
                return False
            if self._is_in_alchemist_tower():
                return True
            if retry.reached() and self._appear_button(ALCHEMISTS_TOWER):
                self.device.click(ALCHEMISTS_TOWER)
                retry.reset()
            self._sleep_if_supported(0.3)
            self.device.screenshot()

        logger.warning("AlchemistTower: timed out entering Alchemist's Steeple")
        return False

    def _return_to_sanctuary(self) -> bool:
        """Bounded fail-closed BACK loop back to ``page_sanctuary``. Never calls ``ui_goto()``."""
        timeout = Timer(self.RETURN_SANCTUARY_TIMEOUT_SECONDS, count=0).start()
        back_throttle = Timer(self.RETURN_SANCTUARY_BACK_INTERVAL_SECONDS, count=0).clear()
        back_clicks = 0

        for _ in range(self.MAX_RETURN_SANCTUARY_POLLS):
            if self.device.image is None:
                self.device.screenshot()
            if self._appear_button(POPUP_CANCEL) or self._appear_button(POPUP_CONFIRM):
                self._cancel_popup_or_raise(reason="popup_while_returning_sanctuary")
                continue
            if self._appear_button(TOUCH_TO_CLOSE):
                self._dismiss_safe_reward_overlay()
                continue
            if self._is_in_sanctuary():
                return True
            if timeout.reached() or back_clicks >= self.MAX_RETURN_SANCTUARY_STEPS:
                break
            if back_throttle.reached():
                if self._appear_button(BACK):
                    self.device.click(BACK)
                else:
                    self.device.click(BACK_FALLBACK_BUTTON)
                back_clicks += 1
                back_throttle.reset()
            self._sleep_if_supported(0.3)
            self.device.screenshot()

        if self.device.image is not None and self._is_in_sanctuary():
            return True
        logger.warning("AlchemistTower: timed out returning to page_sanctuary")
        return False

    def _run_weekly_charms(self) -> tuple[bool, bool]:
        """Run Tab 1 weekly charm crafting using equipment cores only.

        Returns:
            ``(ok, completed_week)`` where ``completed_week=True`` strictly when both
            charm cards are verified at ``0/4`` on live OCR.
        """
        floor = _config_int_nonneg(
            self.config,
            "AlchemistTower_EquipmentCoreFloor",
            "SanctuaryDaily.AlchemistTower.EquipmentCoreFloor",
            default=0,
        )
        # Ensure Tab 1 (强化石) is active.
        if not self._safe_click(TAB_CHARM_BUTTON.area, TAB_CHARM_BUTTON.name):
            return False, False
        self._sleep_if_supported(0.4)
        self.device.screenshot()

        steps = 0
        while steps < self.MAX_WEEKLY_CRAFT_STEPS:
            if self._appear_button(POPUP_CANCEL) or self._appear_button(POPUP_CONFIRM):
                self._cancel_popup_or_raise(reason="unexpected_popup_on_weekly_tab")
                return False, False

            ocr_items = self._ocr_area_items(TAB1_CARDS_AREA, "AlchemistTab1Cards")
            cards = parse_weekly_charm_cards(ocr_items)
            eq_card = cards["equipment_charm"]
            acc_card = cards["accessory_charm"]

            if eq_card.status == "unknown" or acc_card.status == "unknown":
                logger.warning(
                    f"AlchemistTower: weekly charm OCR incomplete/unknown "
                    f"(equipment={eq_card.status}, accessory={acc_card.status}); abort fail-closed"
                )
                return False, False

            if eq_card.status == "done" and acc_card.status == "done":
                logger.info("AlchemistTower: both weekly charm cards verified at 0/4")
                return True, True

            target_card = eq_card if eq_card.status == "craftable" else acc_card
            if target_card.craft_button_area is None:
                return False, False

            logger.info(
                f"AlchemistTower: crafting {target_card.kind} "
                f"({target_card.remain}/{target_card.total})"
            )
            if not self._safe_click(
                target_card.craft_button_area,
                f"AlchemistWeeklyCraft_{target_card.kind}",
                label_text="炼制",
            ):
                return False, False
            steps += 1
            self._sleep_if_supported(0.4)
            self.device.screenshot()

            # Read live equipment core stock/cost before confirming; fail-closed if unreadable or below floor.
            stock_items = self._ocr_area_items(POPUP_TEXT_AREA, "AlchemistCoreStockCheck")
            core_counter = parse_equipment_core_counter(stock_items)
            if core_counter is None:
                logger.warning(
                    "AlchemistTower: failed to read live equipment core stock; "
                    "aborting fail-closed without confirming craft"
                )
                if self._appear_button(POPUP_CANCEL) or self._appear_button(POPUP_CONFIRM):
                    self._cancel_popup_or_raise(reason="unreadable_equipment_core_stock")
                return False, False

            cur_core, req_core = core_counter
            if not has_enough_material(cur_core, req_core, floor):
                logger.info(
                    f"AlchemistTower: equipment core below floor "
                    f"(stock={cur_core}, required={req_core}, floor={floor}); stopping cleanly"
                )
                if self._appear_button(POPUP_CANCEL) or self._appear_button(POPUP_CONFIRM):
                    self._cancel_popup_or_raise(reason="equipment_core_below_floor")
                return True, False

            expected_kws = WEEKLY_CHARM_CONFIRM_KEYWORDS[target_card.kind]
            if not self._confirm_craft_popup_two_frames(expected_kws):
                return False, False

        logger.warning("AlchemistTower: weekly charm craft loop reached step limit")
        return False, False

    def _scroll_gem_set_grid_down(self) -> None:
        x1, y1, x2, y2 = TAB2_SET_GRID_AREA
        mid_x = (x1 + x2) // 2
        self.device.swipe((mid_x, y2 - 20), (mid_x, y1 + 20), duration=(0.3, 0.4))
        self._sleep_if_supported(0.4)
        self.device.screenshot()

    def _run_monthly_gems(self) -> tuple[bool, bool]:
        """Run Tab 2 monthly conversion gem crafting with strict whitelist & zero extraction.

        Returns:
            ``(ok, completed_month)`` where ``completed_month=True`` strictly when the
            target set is verified at ``0/2`` remaining quota on live OCR.
            Insufficient gem powder returns ``(True, False)`` so the month is NOT locked out.
        """
        target_set = _config_str(
            self.config,
            "AlchemistTower_MonthlyGemSet",
            "SanctuaryDaily.AlchemistTower.MonthlyGemSet",
            default="Speed",
        )
        target_stat = _config_str(
            self.config,
            "AlchemistTower_MonthlyGemStat",
            "SanctuaryDaily.AlchemistTower.MonthlyGemStat",
            default="Speed",
        )
        floor = _config_int_nonneg(
            self.config,
            "AlchemistTower_GemPowderFloor",
            "SanctuaryDaily.AlchemistTower.GemPowderFloor",
            default=0,
        )

        if target_set not in MONTHLY_GEM_SET_OPTIONS:
            logger.warning(f"AlchemistTower: unsupported MonthlyGemSet={target_set!r}; abort")
            return False, False
        if target_stat not in MONTHLY_GEM_STAT_OPTIONS:
            logger.warning(
                f"AlchemistTower: unsupported/forbidden MonthlyGemStat={target_stat!r}; abort"
            )
            return False, False

        set_spec = get_gem_set_click_spec(target_set)
        if set_spec is None:
            logger.warning(f"AlchemistTower: missing safe set grid spec for {target_set!r}")
            return False, False

        # Switch to Tab 2 (炼制转换石).
        if not self._safe_click(TAB_GEM_BUTTON.area, TAB_GEM_BUTTON.name):
            return False, False
        self._sleep_if_supported(0.4)
        self.device.screenshot()

        # Pre-check gem powder stock before touching set/stat controls.
        initial_ocr = self._ocr_area_items(FULL_SCREEN_OCR_AREA, "AlchemistTab2Init")
        mat_counter = parse_monthly_gem_material_counter(initial_ocr)
        if mat_counter is None:
            logger.warning("AlchemistTower: unable to read gem powder counter; abort fail-closed")
            return False, False
        cur_powder, req_powder = mat_counter
        if not has_enough_material(cur_powder, req_powder, floor):
            logger.info(
                f"AlchemistTower: gem powder insufficient "
                f"(stock={cur_powder}, required={req_powder}, floor={floor}); "
                "skipping without locking month"
            )
            return True, False

        scroll_steps, set_area = set_spec
        for _ in range(scroll_steps):
            self._scroll_gem_set_grid_down()

        # Select target set and verify via center-panel OCR before any craft click.
        if not self._safe_click(set_area, f"AlchemistGemSet_{target_set}"):
            return False, False
        self._sleep_if_supported(0.4)
        self.device.screenshot()

        steps = 0
        while steps < self.MAX_MONTHLY_CRAFT_STEPS:
            if self._appear_button(POPUP_CANCEL) or self._appear_button(POPUP_CONFIRM):
                self._cancel_popup_or_raise(reason="unexpected_popup_on_monthly_tab")
                return False, False

            screen_ocr = self._ocr_area_items(FULL_SCREEN_OCR_AREA, "AlchemistTab2State")
            if not verify_selected_gem_set_name(screen_ocr, target_set):
                logger.warning(
                    f"AlchemistTower: OCR failed to verify selected set={target_set!r}; "
                    "aborting fail-closed without clicking craft"
                )
                return False, False

            quota = parse_monthly_gem_set_quota(screen_ocr)
            if quota is None:
                logger.warning(
                    f"AlchemistTower: unable to read monthly quota for set={target_set!r}; "
                    "abort fail-closed"
                )
                return False, False
            remain_quota, total_quota = quota
            if remain_quota == 0:
                logger.info(
                    f"AlchemistTower: target set {target_set!r} verified at 0/{total_quota}"
                )
                return True, True

            mat_counter = parse_monthly_gem_material_counter(screen_ocr)
            if mat_counter is None:
                logger.warning("AlchemistTower: lost gem powder counter; abort fail-closed")
                return False, False
            cur_powder, req_powder = mat_counter
            if not has_enough_material(cur_powder, req_powder, floor):
                logger.info(
                    f"AlchemistTower: gem powder insufficient for next craft "
                    f"(stock={cur_powder}, required={req_powder}, floor={floor}); "
                    "stopping without locking month"
                )
                return True, False

            stat_hit = find_monthly_gem_stat_button(screen_ocr, target_stat)
            if stat_hit is None:
                logger.warning(
                    f"AlchemistTower: unable to locate stat button {target_stat!r}; "
                    "abort fail-closed"
                )
                return False, False

            stat_label, stat_area = stat_hit
            if not self._safe_click(
                stat_area, f"AlchemistGemStat_{target_stat}", label_text=stat_label
            ):
                return False, False
            self._sleep_if_supported(0.3)

            logger.info(
                f"AlchemistTower: crafting monthly gem set={target_set}, stat={target_stat} "
                f"(quota={remain_quota}/{total_quota}, powder={cur_powder}/{req_powder})"
            )
            if not self._safe_click(
                GEM_CRAFT_BUTTON_AREA, "AlchemistGemCraftButton", label_text="炼制"
            ):
                return False, False
            steps += 1
            self._sleep_if_supported(0.4)
            self.device.screenshot()

            expected_kws = ("转换石", "轉換石", "conversion gem") + MONTHLY_GEM_SET_KEYWORDS[
                target_set
            ]
            if not self._confirm_craft_popup_two_frames(expected_kws):
                return False, False

        logger.warning("AlchemistTower: monthly gem craft loop reached step limit")
        return False, False

    def run(
        self,
        *,
        already_in_sanctuary: bool = True,
        now: datetime | None = None,
    ) -> bool:
        """Execute enabled & due Alchemist's Steeple routines and return safely to ``page_sanctuary``.

        Returns:
            True when skipped or completed without error; False on recoverable abort
            after verified safe return to ``page_sanctuary``.

        Raises:
            RequestHumanTakeover: if an undismissable popup occurs or returning to
            ``page_sanctuary`` fails.
        """
        need_weekly = is_weekly_charm_enabled(self.config) and not is_weekly_charm_done_this_week(
            self.config, now=now
        )
        need_monthly = is_monthly_gem_enabled(self.config) and not is_monthly_gem_done_this_month(
            self.config, now=now
        )
        if not need_weekly and not need_monthly:
            logger.info("AlchemistTower: disabled or already completed for current period, skip")
            return True

        entered_tower = False
        returned_to_sanctuary = False
        raised_exc = False
        weekly_completed = False
        monthly_completed = False
        overall_ok = True

        try:
            if not already_in_sanctuary and self.device.image is None:
                self.device.screenshot()
            if not self._enter_alchemist_tower():
                return False
            entered_tower = True

            if need_weekly:
                w_ok, w_done = self._run_weekly_charms()
                overall_ok = overall_ok and w_ok
                weekly_completed = w_done

            if need_monthly:
                m_ok, m_done = self._run_monthly_gems()
                overall_ok = overall_ok and m_ok
                monthly_completed = m_done

            # Strict ordering invariant: verify return to page_sanctuary BEFORE persisting stamps.
            if not self._return_to_sanctuary():
                message = (
                    "AlchemistTower: failed to return to page_sanctuary after run; "
                    "refusing to persist completion stamps."
                )
                logger.critical(message)
                raise RequestHumanTakeover(message)
            returned_to_sanctuary = True

            if weekly_completed:
                mark_weekly_charm_done(self.config, now=now)
            if monthly_completed:
                mark_monthly_gem_done(self.config, now=now)

            return overall_ok
        except BaseException:
            raised_exc = True
            raise
        finally:
            if (
                entered_tower
                and not returned_to_sanctuary
                and not raised_exc
                and not self._return_to_sanctuary()
            ):
                message = (
                    "AlchemistTower: failed to return to page_sanctuary after abort; "
                    "human takeover required."
                )
                logger.critical(message)
                raise RequestHumanTakeover(message)

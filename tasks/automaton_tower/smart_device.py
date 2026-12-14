"""Deterministic 3-card OCR + scoring device selector for Automaton Tower.

Designed for unattended climbing without ever raising RequestHumanTakeover on
unrecognized or newly added seasonal devices. When a custom YAML profile is
active, DeviceSelector retains priority; otherwise SmartDevicePreset selects
the highest-scoring offer and verifies the target slot's blue selection halo
before confirming.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from module.base.timer import Timer
from module.logger import logger
from module.ocr.models import OCR_MODEL
from tasks.automaton_tower.assets.assets_automaton_tower import (
    AUTOMATON_TOWER_CLEAR,
    AUTOMATON_TOWER_DEVICE_CONFIRM,
    AUTOMATON_TOWER_NEXT_FLOOR,
)
from tasks.automaton_tower.device_selection import (
    DeviceReader,
    selection_button,
)
from tasks.automaton_tower.policy import DeviceCatalog
from tasks.dungeon.assets.assets_dungeon_state import COMBAT_RESULT_CLEAR

VALID_SMART_DEVICE_PRESETS: tuple[str, ...] = ("none", "violet_front")

# Per-card bounding boxes on 1280x720 global_cn Origin 8.8 device modal
# (left=0, middle=1, right=2; uniform +370px horizontal spacing).
CARD_OCR_AREAS: tuple[tuple[int, int, int, int], ...] = (
    (115, 196, 420, 495),
    (485, 196, 790, 495),
    (855, 196, 1160, 495),
)
CARD_LEVEL_AREAS: tuple[tuple[int, int, int, int], ...] = (
    (215, 42, 325, 82),
    (585, 42, 695, 82),
    (955, 42, 1065, 82),
)

_TITLE_Y_MIN = 228
_TITLE_Y_MAX = 282
_TAG_Y_MAX = 326

_HERO_TITLE_RE = re.compile(r"^(.+?)(?:(?:[1-3]级)?强化装置|专属装置)$")
_LEVEL_RE = re.compile(r"(?:lv\.?\s*([1-3]|max)|([1-3])\s*级)", re.IGNORECASE)
_ATK_BUFF_RE = re.compile(r"(?:攻击力.{0,6}(?:提升|增加)|(?:提升|增加).{0,6}攻击力|攻击强化)")
_DMG_BUFF_RE = re.compile(r"(?<!暴击)伤害(?:量)?(?:叠加)?提升")

_GENERIC_TITLE_TERMS: tuple[str, ...] = (
    "盗贼",
    "战士",
    "骑士",
    "射手",
    "魔导士",
    "精灵师",
    "职业",
    "行动",
    "英雄",
    "克制",
    "技能",
    "冷却",
    "命中",
    "抗性",
    "资源",
    "专注",
    "斗志",
    "治愈",
    "辅助",
    "自然",
    "火焰",
    "寒气",
    "光明",
    "黑暗",
    "多属性",
    "属性",
    "前排",
    "后排",
    "单一攻击",
    "全体攻击",
    "基本技能",
    "反击",
    "反抗",
    "闪避",
    "回避",
    "暴击",
    "攻击",
    "伤害",
    "防御",
    "生命",
    "速度",
    "速攻",
    "穿透",
    "吸血",
    "恢复",
    "防护罩",
    "护盾",
    "免疫",
    "流血",
    "烧伤",
    "诅咒",
    "激爆",
    "特殊钉",
    "伤口",
    "炸弹",
    "效果命中",
    "效果抗性",
    "夹攻",
    "挟攻",
    "追击",
    "连射",
    "追加",
    "额外",
    "神兽",
    "灵魂",
    "中毒",
    "眩晕",
    "沉默",
    "睡眠",
    "挑衅",
    "弱化",
    "回合",
    "战斗",
    "一般",
    "高级",
    "稀有",
    "传说",
    "共用",
    "全体",
    "我军",
    "敌军",
    "叠加",
    "发动",
)

_ALL_PROFESSIONS: tuple[str, ...] = ("盗贼", "骑士", "战士", "射手", "魔导士", "精灵师")
_ALL_ELEMENTS: tuple[str, ...] = ("自然", "火焰", "寒气", "光明", "黑暗")
_OTHER_PROFESSIONS: tuple[str, ...] = ("骑士", "战士", "射手", "魔导士")
_OTHER_ELEMENTS: tuple[str, ...] = ("火焰", "寒气", "光明", "黑暗")

_DEFAULT_CATALOG: DeviceCatalog | None = None


def _get_default_catalog() -> DeviceCatalog:
    global _DEFAULT_CATALOG
    if _DEFAULT_CATALOG is None:
        _DEFAULT_CATALOG = DeviceCatalog()
    return _DEFAULT_CATALOG


def _norm(text: str) -> str:
    return "".join(str(text or "").strip().lower().split())


@dataclass(frozen=True)
class DeviceCardObservation:
    slot: int
    title: str
    rarity: str
    tag: str
    desc: str
    level_text: str = ""

    @property
    def is_empty(self) -> bool:
        return not (self.title.strip() or self.tag.strip() or self.desc.strip())


@dataclass(frozen=True)
class DeviceScore:
    score: int
    reasons: tuple[str, ...]


def _looks_like_other_hero_title(title_norm: str) -> bool:
    if "菲奥雷托" in title_norm:
        return False
    cleaned = re.sub(r"[（(][^）)]+[）)]", "", title_norm)
    match = _HERO_TITLE_RE.match(cleaned)
    if not match:
        return False
    prefix = match.group(1)
    if len(prefix) < 2:
        return False
    return not any(term in prefix for term in _GENERIC_TITLE_TERMS)


def _tier_bonus(rarity_n: str, title_n: str, level_n: str, *, cap: int = 8) -> int:
    tie_bonus = 0
    lvl_match = _LEVEL_RE.search(f"{level_n} {title_n}")
    if lvl_match:
        raw_lvl = (lvl_match.group(1) or lvl_match.group(2) or "").lower()
        if raw_lvl == "max":
            tie_bonus = 8
        elif raw_lvl.isdigit():
            lvl_num = int(raw_lvl)
            if lvl_num >= 3:
                tie_bonus = 8
            elif lvl_num == 2:
                tie_bonus = 6
    if tie_bonus == 0 and any(k in f"{rarity_n} {title_n}" for k in ("传说", "英雄装置", "稀有", "高级装置", "高级")):
        tie_bonus = 5
    return min(tie_bonus, cap)


def score_device_for_preset(
    preset: str,
    title: str,
    tag: str,
    desc: str,
    catalog: DeviceCatalog | None = None,
    *,
    rarity: str = "",
    level_text: str = "",
) -> DeviceScore:
    """Deterministically score a tower device card for the given preset."""
    if preset != "violet_front":
        return DeviceScore(score=0, reasons=("preset:none",))

    title_n = _norm(title)
    tag_n = _norm(tag)
    desc_n = _norm(desc)
    rarity_n = _norm(rarity)
    level_n = _norm(level_text)
    header_n = f"{title_n} {tag_n}"
    combined = f"{title_n} {tag_n} {desc_n}"

    if not combined.strip():
        return DeviceScore(score=0, reasons=("empty",))

    cat = catalog if catalog is not None else _get_default_catalog()
    info = cat.resolve(title) if title.strip() else None

    score = 0
    reasons: list[str] = []

    # 1. Hero exclusives & hard exclusions (short-circuit immediately on any exclusion!)
    is_remnant_violet = "残影的菲奥雷托" in combined or "残影菲奥雷托" in combined
    is_green_violet = (
        (info is not None and info.hero == "菲奥雷托")
        or ("菲奥雷托" in combined and not is_remnant_violet)
    )
    tag_is_shared = "共用" in tag_n or "all" in tag_n
    tag_has_prof_or_elem = any(k in tag_n for k in _ALL_PROFESSIONS + _ALL_ELEMENTS)
    tag_is_hero_exclusive = "英雄" in tag_n and not tag_is_shared

    hard_exclude_penalty = 0
    hard_exclude_reason = ""
    if is_green_violet:
        score += 150
        reasons.append("hero:violet(+150)")
    elif is_remnant_violet:
        hard_exclude_penalty = -120
        hard_exclude_reason = "exclude:remnant_violet(-120)"
    elif info is not None and info.hero is not None and info.hero != "菲奥雷托":
        hard_exclude_penalty = -120
        hard_exclude_reason = f"exclude:hero={info.hero}(-120)"
    elif tag_is_hero_exclusive:
        hard_exclude_penalty = -120
        hard_exclude_reason = "exclude:hero_tag(-120)"
    elif info is None and not tag_is_shared and not tag_has_prof_or_elem and _looks_like_other_hero_title(title_n):
        hard_exclude_penalty = -120
        hard_exclude_reason = "exclude:other_hero(-120)"

    if hard_exclude_penalty == 0:
        other_prof_excluded = (
            info is not None and info.profession is not None and info.profession not in ("盗贼", "精灵师")
        ) or ("盗贼" not in header_n and any(p in header_n for p in _OTHER_PROFESSIONS))
        if other_prof_excluded:
            hard_exclude_penalty = -100
            hard_exclude_reason = "exclude:other_profession(-100)"

    if hard_exclude_penalty == 0:
        other_elem_excluded = (info is not None and bool(info.elements) and "自然" not in info.elements) or (
            "多属性" not in title_n and "自然" not in header_n and any(e in header_n for e in _OTHER_ELEMENTS)
        )
        if other_elem_excluded:
            hard_exclude_penalty = -90
            hard_exclude_reason = "exclude:other_element(-90)"

    if hard_exclude_penalty < 0:
        # Short-circuit: hard-excluded devices MUST NEVER accumulate positive carry bonuses.
        # Keep only a tiny 0..+5 quality tie-breaker so all-excluded offers still break ties.
        tb = _tier_bonus(rarity_n, title_n, level_n, cap=5)
        excl_reasons = [hard_exclude_reason]
        if tb > 0:
            excl_reasons.append(f"tier(+{tb})")
        return DeviceScore(score=hard_exclude_penalty + tb, reasons=tuple(excl_reasons))

    has_front_mention = (
        (info is not None and info.position == "前排")
        or "前排" in header_n
        or "前排英雄" in desc_n
        or "前排我军" in desc_n
    )
    back_row_only = not has_front_mention and (
        (info is not None and info.position == "后排")
        or "后排" in header_n
        or "后排英雄" in desc_n
        or "后排我军" in desc_n
    )
    if back_row_only:
        score -= 50
        reasons.append("exclude:back_row(-50)")

    # 2. Violet front-row core positive weights
    counted_counter = False
    has_front = has_front_mention or "前排" in combined
    if has_front:
        if any(k in combined for k in ("反击", "反抗", "挑衅")):
            score += 120
            reasons.append("front:counter(+120)")
            counted_counter = True
        else:
            score += 65
            reasons.append("front:general(+65)")

    has_thief = (info is not None and info.profession == "盗贼") or "盗贼" in combined
    if has_thief:
        if any(k in combined for k in ("基本技能", "连射", "反击", "反抗", "闪避", "回避", "追加", "额外发动")):
            score += 110
            reasons.append("thief:core(+110)")
        else:
            score += 75
            reasons.append("thief:general(+75)")

    if "单一攻击" in combined:
        if any(k in combined for k in ("额外伤害", "追加", "全体", "溅射", "特殊钉", "诅咒", "激爆", "流血", "烧伤")):
            score += 100
            reasons.append("single_attack:core(+100)")
        else:
            score += 70
            reasons.append("single_attack:general(+70)")

    if "基本技能" in combined:
        if any(k in combined for k in ("连射", "额外发动", "追加", "伤害")):
            score += 95
            reasons.append("basic_skill:core(+95)")
        else:
            score += 65
            reasons.append("basic_skill:general(+65)")

    if not counted_counter and any(k in combined for k in ("反击", "反抗")):
        score += 85
        reasons.append("mech:counter(+85)")

    if any(k in combined for k in ("闪避", "回避")):
        score += 80
        reasons.append("mech:evasion(+80)")

    has_earth = (info is not None and info.elements == ("自然",)) or (
        "自然" in header_n and "多属性" not in title_n
    )
    if has_earth:
        score += 70
        reasons.append("element:earth(+70)")

    # 3. Universal high-synergy bonuses
    if "特殊钉" in combined:
        score += 65
        reasons.append("synergy:nail(+65)")

    if any(k in combined for k in ("诅咒", "激爆", "流血", "烧伤", "伤口", "炸弹")):
        score += 55
        reasons.append("synergy:debuff_dmg(+55)")

    if any(k in combined for k in ("暴击伤害", "暴击率", "暴击强化", "暴击")):
        score += 50
        reasons.append("synergy:crit(+50)")

    if (
        any(k in combined for k in ("穿透", "速攻值", "速度"))
        or _DMG_BUFF_RE.search(combined)
        or _ATK_BUFF_RE.search(combined)
    ):
        score += 45
        reasons.append("synergy:offense(+45)")

    if any(k in combined for k in ("吸血", "恢复", "生命值", "防护罩", "免疫", "解除弱化")):
        score += 35
        reasons.append("synergy:sustain(+35)")

    if "属性相克" in combined:
        score += 25
        reasons.append("synergy:element_adv(+25)")

    if (info is not None and info.profession == "精灵师") or "精灵师" in header_n:
        score += 15
        reasons.append("synergy:soul_weaver(+15)")

    if "效果命中" in combined and not any(
        k in combined for k in ("伤害", "攻击", "反击", "反抗", "特殊钉", "诅咒", "激爆", "流血", "烧伤", "炸弹")
    ):
        score -= 10
        reasons.append("penalty:pure_eff(-10)")

    # 4. Quality / level tie-breaker (capped at +8)
    tie_bonus = _tier_bonus(rarity_n, title_n, level_n, cap=8)
    if tie_bonus > 0:
        score += tie_bonus
        reasons.append(f"tier(+{tie_bonus})")

    return DeviceScore(score=score, reasons=tuple(reasons))


def choose_smart_device(
    preset: str,
    cards: list[DeviceCardObservation],
    catalog: DeviceCatalog | None = None,
) -> tuple[int, list[tuple[DeviceCardObservation, DeviceScore]]]:
    """Score all 3 cards and return (best_slot, scored_cards).

    Falls back to slot 0 if every card is empty (never raises).
    """
    scored = [
        (
            card,
            score_device_for_preset(
                preset,
                card.title,
                card.tag,
                card.desc,
                catalog=catalog,
                rarity=card.rarity,
                level_text=card.level_text,
            ),
        )
        for card in cards
    ]
    if not cards or all(card.is_empty for card in cards):
        return 0, scored
    best_card, _ = max(scored, key=lambda pair: (pair[1].score, -pair[0].slot))
    return best_card.slot, scored


def read_device_cards(image, lang: str = "cn") -> list[DeviceCardObservation]:
    """Read rarity, title, tag, full multi-line description, and level of all 3 cards."""
    if image is None or not hasattr(image, "shape"):
        return [DeviceCardObservation(slot=i, title="", rarity="", tag="", desc="") for i in range(3)]

    h, w = image.shape[:2]
    try:
        model = OCR_MODEL.get_by_lang(lang)
    except (RuntimeError, ValueError, OSError) as exc:
        logger.warning(f"Automaton Tower: smart device OCR model unavailable: {exc}")
        return [DeviceCardObservation(slot=i, title="", rarity="", tag="", desc="") for i in range(3)]

    cards: list[DeviceCardObservation] = []
    for slot, (x1, y1, x2, y2) in enumerate(CARD_OCR_AREAS):
        cx1, cy1 = max(0, min(x1, w)), max(0, min(y1, h))
        cx2, cy2 = max(cx1, min(x2, w)), max(cy1, min(y2, h))
        if cx2 <= cx1 or cy2 <= cy1:
            cards.append(DeviceCardObservation(slot=slot, title="", rarity="", tag="", desc=""))
            continue

        rarity_parts: list[str] = []
        title_parts: list[str] = []
        tag_parts: list[str] = []
        desc_parts: list[str] = []
        try:
            results = model.detect_and_ocr(image[cy1:cy2, cx1:cx2]) or ()
        except (RuntimeError, ValueError, OSError) as exc:
            logger.warning(f"Automaton Tower: smart device card {slot} OCR error: {exc}")
            results = ()

        ordered = sorted(
            results,
            key=lambda item: (
                min(int(pt[1]) for pt in item.box) // 16,
                min(int(pt[0]) for pt in item.box),
            ),
        )
        for item in ordered:
            text = str(item.ocr_text or "").strip()
            if not text:
                continue
            ys = [int(pt[1]) + cy1 for pt in item.box]
            cy = (min(ys) + max(ys)) / 2.0
            if cy < _TITLE_Y_MIN:
                rarity_parts.append(text)
            elif cy < _TITLE_Y_MAX:
                title_parts.append(text)
            elif cy < _TAG_Y_MAX:
                tag_parts.append(text)
            else:
                desc_parts.append(text)

        # Optional level badge read (Lv.1/3 etc.)
        lx1, ly1, lx2, ly2 = CARD_LEVEL_AREAS[slot]
        lx1, ly1 = max(0, min(lx1, w)), max(0, min(ly1, h))
        lx2, ly2 = max(lx1, min(lx2, w)), max(ly1, min(ly2, h))
        level_text = ""
        if lx2 > lx1 and ly2 > ly1:
            try:
                lvl_res = model.detect_and_ocr(image[ly1:ly2, lx1:lx2]) or ()
                level_text = " ".join(str(r.ocr_text or "").strip() for r in lvl_res if r.ocr_text).strip()
            except (RuntimeError, ValueError, OSError):
                level_text = ""

        cards.append(
            DeviceCardObservation(
                slot=slot,
                title="".join(title_parts),
                rarity=" ".join(rarity_parts),
                tag=" ".join(tag_parts),
                desc="".join(desc_parts),
                level_text=level_text,
            )
        )
    return cards


class SmartDeviceSelector:
    """Closed-loop smart device selector that never blocks on unknown cards."""

    def __init__(self, task, preset: str, catalog: DeviceCatalog | None = None):
        self.task = task
        self.preset = preset
        self.catalog = catalog
        self.reader = DeviceReader(task._ocr_lang())

    def _destination(self) -> str | None:
        task = self.task
        if task._is_floor_page():
            return "floor_list"
        if task._is_prepare_page():
            return "prepare"
        if (
            task.appear(AUTOMATON_TOWER_CLEAR, interval=0)
            or task.appear(COMBAT_RESULT_CLEAR, interval=0)
            or task.appear(AUTOMATON_TOWER_NEXT_FLOOR, interval=0)
            or task._settlement_state() is not None
        ):
            return "clear"
        return None

    def _read_cards(self, image) -> list[DeviceCardObservation]:
        return read_device_cards(image, lang=self.task._ocr_lang())

    def run(self, skip_first_screenshot: bool = True) -> bool:
        """Score all 3 cards, select the highest-scoring slot, verify halo, confirm."""
        task = self.task
        timeout = Timer(25).start()
        select_retry = Timer(2, count=0).clear()
        confirm_retry = Timer(2, count=0).clear()
        empty_retry_deadline = Timer(1.0)
        empty_retries = 0
        last_signature: tuple[str, ...] | None = None
        target_slot: int = 0
        confirm_requested = False

        while True:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                task.device.screenshot()

            if task._is_entry_overlay():
                if timeout.reached():
                    logger.warning("Automaton Tower: smart device selection blocked by entry overlay timeout")
                    return False
                task._handle_tower_entry()
                continue

            dialog = task._is_device_dialog()
            if not dialog and self._destination() is not None:
                return True

            if timeout.reached():
                logger.warning("Automaton Tower: smart device selection timeout")
                return False

            if dialog and task.appear(AUTOMATON_TOWER_DEVICE_CONFIRM, interval=0):
                if last_signature is None or (confirm_requested and confirm_retry.reached()):
                    cards = self._read_cards(task.device.image)
                    if all(c.is_empty for c in cards) and last_signature is None:
                        if not empty_retry_deadline.started():
                            empty_retry_deadline.start()
                        if empty_retries < 2 and not empty_retry_deadline.reached():
                            empty_retries += 1
                            continue
                    signature = tuple(f"{c.title}|{c.tag}|{c.desc}" for c in cards)
                    if signature != last_signature:
                        best_slot, scored = choose_smart_device(self.preset, cards, catalog=self.catalog)
                        if all(c.is_empty for c in cards):
                            logger.warning(
                                "Automaton Tower: smart device OCR returned empty on all 3 cards; "
                                "falling back to slot 0 safely"
                            )
                        summary = ", ".join(
                            f"slot{c.slot}='{c.title or '<empty>'}' score={s.score} [{';'.join(s.reasons)}]"
                            for c, s in scored
                        )
                        logger.info(f"Automaton Tower: smart({self.preset}) offers: {summary} -> pick slot {best_slot}")
                        target_slot = best_slot
                        last_signature = signature
                        empty_retries = 0
                        empty_retry_deadline.clear()
                        confirm_requested = False
                        select_retry.clear()
                        confirm_retry.clear()

                selected = self.reader.selected_slot(task.device.image)
                if selected == target_slot:
                    if (
                        AUTOMATON_TOWER_DEVICE_CONFIRM.match_color(task.device.image, threshold=30)
                        and confirm_retry.reached()
                    ):
                        task.device.click(AUTOMATON_TOWER_DEVICE_CONFIRM)
                        confirm_requested = True
                        confirm_retry.reset()
                elif select_retry.reached():
                    task.device.click(selection_button(target_slot))
                    select_retry.reset()
                continue

            ui_additional = getattr(task, "_ui_additional_without_device", task.ui_additional)
            if ui_additional() or task.handle_network_error():
                continue

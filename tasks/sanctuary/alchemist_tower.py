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

import json
import math
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast

import cv2
import numpy as np
from PIL import Image

from module.base.button import Button, ButtonWrapper, ClickButton
from module.base.timer import Timer
from module.config.utils import server_time_offset
from module.exception import RequestHumanTakeover
from module.logger import logger
from module.ocr.language import resolve_ocr_lang
from module.ocr.ocr import OcrWhiteLetterOnComplexBackground
from tasks.base.assets.assets_base_main_page import POPUP_OVERLAY, WHITE_STAR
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
TAB_GEM_BUTTON = ClickButton((24, 158, 86, 200), name="AlchemistTabGem")
BACK_FALLBACK_BUTTON = ClickButton((23, 19, 66, 54), name="AlchemistBackFallback")

# Permanently forbidden zone covering the top-center-right ``萃取转换石`` button
# (live text bbox (704, 105, 793, 120), button frame ~(650, 88, 845, 138), padded
# through y=205 to also cover layout shifts up to (600, 110, 880, 200)).
FORBIDDEN_EXTRACT_ZONE: tuple[int, int, int, int] = (600, 75, 885, 205)

GEM_CRAFT_BUTTON_AREA: tuple[int, int, int, int] = (942, 646, 1222, 694)
TOP_BANNER_MAX_Y = 155
POPUP_TEXT_AREA: tuple[int, int, int, int] = (220, 160, 1060, 620)
# Right-side confirmation button safe zone on Alchemist confirmation popups:
# covers both Tab 1 (y~450..490) and Tab 2 (06h live '炼制' at (803, 524, 849, 550)),
# strictly right of POPUP_CANCEL (x2<=506/557), below FORBIDDEN_EXTRACT_ZONE (y2=205),
# and above GEM_CRAFT_BUTTON_AREA (y1=646).
POPUP_CONFIRM_BUTTON_SAFE_AREA: tuple[int, int, int, int] = (645, 420, 885, 575)
FULL_SCREEN_OCR_AREA: tuple[int, int, int, int] = (0, 0, 1280, 720)
HEADER_OCR_AREA: tuple[int, int, int, int] = (50, 10, 320, 62)
TAB1_CARDS_AREA: tuple[int, int, int, int] = (140, 220, 880, 560)
TAB1_CORE_GRID_AREA: tuple[int, int, int, int] = (886, 170, 1272, 625)
TAB1_REGISTER_MAX_CHECKBOX_AREA: tuple[int, int, int, int] = (1110, 82, 1136, 106)
TAB1_CORE_CRAFT_BUTTON_AREA: tuple[int, int, int, int] = (928, 642, 1230, 696)
TAB1_CORE_COST_PER_CHARM = 100
TAB2_SET_GRID_AREA: tuple[int, int, int, int] = (895, 175, 1260, 325)
TAB2_CENTER_INFO_AREA: tuple[int, int, int, int] = (160, 145, 860, 560)
TAB2_MATERIAL_AREA: tuple[int, int, int, int] = (220, 440, 720, 560)
TAB2_STAT_LIST_AREA: tuple[int, int, int, int] = (885, 355, 1265, 635)
TAB2_QUOTA_BUTTON_AREA: tuple[int, int, int, int] = (920, 635, 1065, 705)

WEEKLY_CHARM_LAST_DONE_PATH = "SanctuaryDaily.AlchemistTowerRuntime.WeeklyCharmLastDone"
MONTHLY_GEM_LAST_DONE_PATH = "SanctuaryDaily.AlchemistTowerRuntime.MonthlyGemLastDone"
MONTHLY_GEM_LAST_CHECKED_PATH = "SanctuaryDaily.AlchemistTowerRuntime.MonthlyGemLastChecked"

DEFAULT_DEMAND_PLAN_PATH = "./log/alchemist_demand.json"
DEFAULT_PROTECTED_CORE_SETS = ""
MONTHLY_GEM_SELECTION_MODES: tuple[str, ...] = ("fixed", "demand_plan")
DEMAND_PLAN_MAX_FUTURE_SKEW_MINUTES = 10
DEMAND_PLAN_MAX_AGE_DAYS_LIMIT = 3650
MAX_DEMAND_CANDIDATES = 10
TAB1_CORE_GRID_MAX_SCROLLS = 2
TAB2_POST_CRAFT_SETTLE_TIMEOUT_SECONDS = 2.5
TAB2_POST_CRAFT_SETTLE_MAX_POLLS = 8
TAB2_POST_CRAFT_SETTLE_INTERVAL_SECONDS = 0.3

CORE_BADGE_TEMPLATE_DIR = (
    Path(__file__).resolve().parents[2]
    / "assets"
    / "global_cn"
    / "sanctuary"
    / "alchemist_core_badges"
)
# Pixel-calibrated on live 1280x720 06d_alch_tab1_cores.png + 06c_alchemist_tab2.png:
# each equipment-core cell's circular set emblem sits at (+29.0, -25.5) px relative to
# the cell's stock number OCR center; 38x38 ROI vs 28x28 template tolerates +/-5px jitter.
CORE_BADGE_OFFSET_XY: tuple[float, float] = (29.0, -25.5)
CORE_BADGE_ROI_HALF_SIZE = 19
CORE_BADGE_MIN_SCORE = 0.72
CORE_BADGE_MIN_MARGIN = 0.08
CORE_BADGE_MIN_ROI_STD = 5.0

MAX_WEEKLY_CRAFT_STEPS = 12
MAX_MONTHLY_CRAFT_STEPS = 4
TAB2_SWITCH_MAX_ATTEMPTS = 3
TAB2_SWITCH_WAIT_SECONDS = 0.8
TAB2_GEM_POWDER_REQUIRED = 84
POPUP_CANCEL_MAX_CLICKS = 3
REWARD_OVERLAY_MAX_CLICKS = 4
REWARD_OVERLAY_CLICK_INTERVAL_SECONDS = 0.6
REWARD_OVERLAY_TIMEOUT_SECONDS = 6.0
REWARD_OVERLAY_MAX_POLLS = 12
CORE_STOCK_WAIT_TIMEOUT_SECONDS = 4.0
CORE_STOCK_WAIT_MAX_POLLS = 8
CORE_STOCK_WAIT_POLL_INTERVAL_SECONDS = 0.3
TAB1_CORE_PAGE_WAIT_TIMEOUT_SECONDS = 5.0
TAB1_CORE_PAGE_WAIT_MAX_POLLS = 16
TAB1_EXIT_PRECHECK_MAX_POLLS = 4
TAB1_EXIT_PRECHECK_INTERVAL_SECONDS = 0.25
TAB1_EXIT_TIMEOUT_SECONDS = 10.0
TAB1_EXIT_MAX_BACK_CLICKS = 3
TAB1_EXIT_MAX_POLLS = 36
ENTER_TOWER_TIMEOUT_SECONDS = 12.0
MAX_ENTER_TOWER_POLLS = 40
CONFIRM_WAIT_TIMEOUT_SECONDS = 5.0
CONFIRM_WAIT_MAX_POLLS = 20
RETURN_SANCTUARY_TIMEOUT_SECONDS = 15.0
RETURN_SANCTUARY_BACK_INTERVAL_SECONDS = 2.2
MAX_RETURN_SANCTUARY_STEPS = 8
MAX_RETURN_SANCTUARY_POLLS = 60

_PUNCT_RE = re.compile(r"[\s!！?？.。:：;；,，·•\-—_()（）\[\]【】<>《》'\"“”‘’]+")
_TOKEN_SPLIT_RE = re.compile(r"[\s!！?？.。:：;；,，·•\-—_()（）\[\]【】<>《》'\"“”‘’/／]+")
_COUNTER_RE = re.compile(r"([\d,]+)\s*[/／]\s*([\d,]+)")
_CRAFT_TIMES_RE = re.compile(r"(?:炼制|煉製)\s*(\d+)\s*次|craft\s*(\d+)", re.IGNORECASE)
_STOCK_NUMBER_RE = re.compile(r"^\s*[\d,]+\s*$")
_SET_BRACKET_RE = re.compile(r"[【\[]\s*[^】\]]{1,16}(?:套装|套裝|set)\s*[】\]]", re.IGNORECASE)
_REWARD_RESULT_KEYWORDS: tuple[str, ...] = ("获得", "獲得", "acquired", "obtained")
_GOLD_COST_RE = re.compile(
    r"(?:(?:金币|金幣|gold)\s*[:：]?\s*([\d,]+)|([\d,]+)\s*(?:金币|金幣|gold))",
    re.IGNORECASE,
)

# Explicit stat phrases that overlap with set names (e.g. 攻击力(%) vs 攻击套装,
# 暴击率 vs 暴击套装, 效果命中 vs 命中套装). Stripped before set-name matching.
_EXPLICIT_STAT_PHRASE_RE = re.compile(
    r"(?:"
    r"攻击力\s*[（(]\s*[%％]\s*[）)]|攻擊力\s*[（(]\s*[%％]\s*[）)]|"
    r"防御力\s*[（(]\s*[%％]\s*[）)]|防禦力\s*[（(]\s*[%％]\s*[）)]|"
    r"生命值\s*[（(]\s*[%％]\s*[）)]|"
    r"攻击力\s*[%％]|攻擊力\s*[%％]|防御力\s*[%％]|防禦力\s*[%％]|生命值\s*[%％]|"
    r"攻击力|攻擊力|防御力|防禦力|生命值|"
    r"暴击几率|暴擊機率|暴击率|暴擊率|暴击伤害|暴擊傷害|效果命中|效果抗性|"
    r"critical\s+hit\s+chance|critical\s+hit\s+damage|"
    r"crit(?:ical)?\s*(?:rate|chance|damage)|"
    r"effect\s+resistance|effectiveness|"
    r"attack\s*(?:[%％]|percent)|defense\s*(?:[%％]|percent)|health\s*(?:[%％]|percent)"
    r")",
    re.IGNORECASE,
)

# Strip live graded gem title format "上级{stat}转换石" (e.g. "上级速度转换石【反击套装】" ->
# " 【反击套装】") so a stat word between grade and 转换石 cannot spoof or conflict with a set
# name while preserving "【...套装】" and legacy "{set}套装" phrases.
_GRADED_STAT_GEM_RE = re.compile(
    r"(?:上级|上級|下级|下級|greater|lesser)\s*"
    r"(?:速度|(?<![a-z])speed(?![a-z])|"
    r"攻击|攻擊|防御|防禦|生命|"
    r"(?<![a-z])(?:attack|defense|health)(?![a-z]))"
    r"(?:\s*[（(]\s*[%％]\s*[）)]|\s*[%％])?"
    r"\s*(?:装备|裝備|equipment)?\s*"
    r"(?:转换石|轉換石|conversion\s*gem)",
    re.IGNORECASE,
)

# Strip stat word directly preceding a graded conversion gem title
# (e.g. "速度 上级装备转换石" -> " 上级装备转换石") so stat-named gems cannot spoof a set name.
_STAT_GEM_PREFIX_RE = re.compile(
    r"(?:速度|(?<![a-z])(?:speed|attack|defense|health))"
    r"(?=\s*(?:上级|上級|下级|下級|greater|lesser)\s*(?:装备|裝備|equipment)?\s*(?:转换石|轉換石|conversion\s*gem))",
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

POPUP_CONFIRM_SAFE_LABELS = frozenset({
    "炼制",
    "煉製",
    "确定",
    "確定",
    "确认",
    "確認",
    "craft",
    "confirm",
})

_CONCISE_CRAFT_PROMPT_CN_RE = re.compile(
    r"是否(?:进行|進行)\s*(?:(\d+)\s*次)?\s*(?:炼制|煉製)"
)
_CONCISE_CRAFT_PROMPT_EN_RE = re.compile(
    r"(?:proceed\s+with|confirm)\s+(?:(\d+)\s*(?:times?|x)\s+)?craft(?:ing)?"
    r"|craft\s+(\d+)\s*(?:times?|x)",
    re.IGNORECASE,
)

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

CRAFT_ACTION_KEYWORDS: tuple[str, ...] = (
    "炼制",
    "煉製",
    "craft",
    "制作",
    "製作",
)

MONTHLY_GEM_PRODUCT_KEYWORDS: tuple[str, ...] = (
    "转换石",
    "轉換石",
    "conversion gem",
)

TAB2_PAGE_KEYWORDS: tuple[str, ...] = (
    "转换石",
    "轉換石",
    "炼制转换石",
    "煉製轉換石",
    "选择套装",
    "選擇套裝",
    "选择能力值",
    "選擇能力值",
)

TAB1_EXCLUSIVE_KEYWORDS: tuple[str, ...] = (
    "请选择要炼制的强化石",
    "請選擇要煉製的強化石",
)

MONTHLY_GEM_FORBIDDEN_KEYWORDS: tuple[str, ...] = (
    "随机",
    "隨機",
    "random",
)

WEEKLY_CHARM_FORBIDDEN_KEYWORDS: dict[str, tuple[str, ...]] = {
    "equipment_charm": (
        "饰品",
        "飾品",
        "accessory",
    ),
    "accessory_charm": (
        "装备强化石",
        "裝備強化石",
        "equipment charm",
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

# Maps set_key -> (scroll_steps, visible_row_index, col_index).
# Verified on 06c_alchemist_tab2.png: Row 1 Col 4 is Counter (blue fist + return arrow),
# while Row 1 Col 5 is an unmapped red slashed-circle set emblem.
# Every selection MUST still pass post-click verify_selected_gem_title() fail-closed.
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
    "Counter": (0, 1, 4),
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

_ALL_SET_KEYWORDS_NORM: frozenset[str] = frozenset(
    kw.lower()
    for kws in MONTHLY_GEM_SET_KEYWORDS.values()
    for kw in kws
)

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

# Maps alchemist-demand-contract-v1 canonical stat names (and internal keys) -> MONTHLY_GEM_STAT_OPTIONS.
# Explicitly excludes "Random".
DEMAND_STAT_TO_INTERNAL: dict[str, str] = {
    "Speed": "Speed",
    "Attack": "AttackFlat",
    "AttackFlat": "AttackFlat",
    "Defense": "DefenseFlat",
    "DefenseFlat": "DefenseFlat",
    "Health": "HealthFlat",
    "HealthFlat": "HealthFlat",
    "CriticalChance": "CritRate",
    "CritRate": "CritRate",
    "CriticalDamage": "CritDamage",
    "CritDamage": "CritDamage",
    "AttackPercent": "AttackPercent",
    "DefensePercent": "DefensePercent",
    "HealthPercent": "HealthPercent",
    "Effectiveness": "Effectiveness",
    "EffectResistance": "EffectResistance",
}

DEMAND_PLAN_VALID_TIERS: frozenset[str] = frozenset({"hard_deficit", "pool_lowest_stock"})

_CORE_BADGE_TEMPLATE_CACHE: dict[Path, dict[str, np.ndarray]] = {}


@dataclass(frozen=True)
class AlchemistGemCandidate:
    """One validated entry from ``alchemist_demand.json`` ``monthly_gem_queue``."""

    set_key: str
    stat_key: str
    raw_stat: str
    tier: str = ""
    demand: int = 0
    stock: int = 0
    deficit: int = 0
    reason: str = ""


@dataclass(frozen=True)
class AlchemistDemandPlan:
    """Validated ``alchemist_demand.json`` schema v1 plan."""

    schema_version: int
    generated_at: datetime
    max_age_days: float
    weekly_charm_order: tuple[str, ...]
    protected_core_sets: tuple[str, ...]
    monthly_gem_queue: tuple[AlchemistGemCandidate, ...]


def parse_protected_core_sets(
    raw: str | Sequence[str] | None,
) -> tuple[frozenset[str], tuple[str, ...]]:
    """Parse canonical set names into ``(valid_sets, invalid_tokens)`` fail-closed."""
    if raw is None:
        return frozenset(), ()
    if isinstance(raw, str):
        tokens = [part.strip() for part in raw.split(",") if part.strip()]
    else:
        tokens = [str(part).strip() for part in raw if str(part).strip()]
    valid: set[str] = set()
    invalid: list[str] = []
    for token in tokens:
        if token in MONTHLY_GEM_SET_OPTIONS:
            valid.add(token)
        else:
            invalid.append(token)
    return frozenset(valid), tuple(invalid)


def load_alchemist_demand_plan(
    path: str | Path | None,
    *,
    now: datetime | None = None,
) -> tuple[AlchemistDemandPlan | None, str]:
    """Load and strictly validate ``alchemist_demand.json`` (schema v1) fail-closed.

    Returns ``(plan, "ok")`` on success, or ``(None, reason)`` on any validation failure.
    """
    if path is None or not str(path).strip():
        return None, "empty_path"
    plan_path = Path(str(path).strip())
    if not plan_path.is_file():
        return None, "file_not_found"

    try:
        raw_text = plan_path.read_text(encoding="utf-8")
        data = json.loads(raw_text)
    except (OSError, ValueError, TypeError):
        return None, "invalid_json"

    if not isinstance(data, dict):
        return None, "invalid_json_root"

    schema_ver = data.get("schema_version")
    if isinstance(schema_ver, bool) or not isinstance(schema_ver, int) or schema_ver != 1:
        return None, "invalid_schema_version"

    raw_gen = data.get("generated_at")
    if not isinstance(raw_gen, str) or not raw_gen.strip():
        return None, "invalid_generated_at"
    iso_str = raw_gen.strip()
    if iso_str.endswith(("Z", "z")):
        iso_str = iso_str[:-1] + "+00:00"
    try:
        gen_dt = datetime.fromisoformat(iso_str)
    except ValueError:
        return None, "invalid_generated_at"

    raw_max_age = data.get("max_age_days")
    if (
        isinstance(raw_max_age, bool)
        or not isinstance(raw_max_age, (int, float))
        or not math.isfinite(float(raw_max_age))
    ):
        return None, "invalid_max_age_days"
    max_age_days = float(raw_max_age)
    if max_age_days <= 0 or max_age_days > DEMAND_PLAN_MAX_AGE_DAYS_LIMIT:
        return None, "invalid_max_age_days"

    ref_now = now if now is not None else datetime.now().astimezone()
    gen_cmp = gen_dt
    now_cmp = ref_now
    if gen_cmp.tzinfo is not None and now_cmp.tzinfo is None:
        now_cmp = now_cmp.astimezone()
    elif gen_cmp.tzinfo is None and now_cmp.tzinfo is not None:
        gen_cmp = gen_cmp.replace(tzinfo=now_cmp.tzinfo)

    age = now_cmp - gen_cmp
    if age < -timedelta(minutes=DEMAND_PLAN_MAX_FUTURE_SKEW_MINUTES):
        return None, "generated_at_in_future"
    try:
        max_age_delta = timedelta(days=max_age_days)
    except OverflowError:
        return None, "invalid_max_age_days"
    if age > max_age_delta:
        return None, "plan_expired"

    raw_order = data.get("weekly_charm_order")
    if not isinstance(raw_order, list) or not raw_order:
        return None, "invalid_weekly_charm_order"
    charm_order: list[str] = []
    for item in raw_order:
        if not isinstance(item, str) or item not in WEEKLY_CHARM_KINDS:
            return None, "invalid_weekly_charm_order"
        if item not in charm_order:
            charm_order.append(item)
    if not charm_order:
        return None, "invalid_weekly_charm_order"

    raw_protected = data.get("protected_core_sets")
    if not isinstance(raw_protected, list):
        return None, "invalid_protected_core_sets"
    protected_sets: list[str] = []
    for item in raw_protected:
        if not isinstance(item, str) or item not in MONTHLY_GEM_SET_OPTIONS:
            return None, "invalid_protected_core_sets"
        if item not in protected_sets:
            protected_sets.append(item)

    raw_queue = data.get("monthly_gem_queue")
    if not isinstance(raw_queue, list) or not raw_queue:
        return None, "invalid_monthly_gem_queue"
    queue: list[AlchemistGemCandidate] = []
    for entry in raw_queue:
        if not isinstance(entry, dict):
            return None, "invalid_monthly_gem_queue"
        set_val = entry.get("set")
        stat_val = entry.get("stat")
        if not isinstance(set_val, str) or set_val not in MONTHLY_GEM_SET_OPTIONS:
            return None, "invalid_monthly_gem_queue"
        if not isinstance(stat_val, str) or stat_val.strip().lower() == "random":
            return None, "invalid_monthly_gem_queue"
        internal_stat = DEMAND_STAT_TO_INTERNAL.get(stat_val)
        if internal_stat is None or internal_stat not in MONTHLY_GEM_STAT_OPTIONS:
            return None, "invalid_monthly_gem_queue"
        tier_val = entry.get("tier")
        if tier_val is not None and (
            not isinstance(tier_val, str) or tier_val not in DEMAND_PLAN_VALID_TIERS
        ):
            return None, "invalid_monthly_gem_queue"
        parsed_counts: dict[str, int] = {}
        for count_key in ("demand", "stock", "deficit"):
            raw_count = entry.get(count_key)
            if raw_count is None:
                parsed_counts[count_key] = 0
            elif isinstance(raw_count, bool) or not isinstance(raw_count, int):
                return None, "invalid_monthly_gem_queue"
            else:
                parsed_counts[count_key] = raw_count
        queue.append(
            AlchemistGemCandidate(
                set_key=set_val,
                stat_key=internal_stat,
                raw_stat=stat_val,
                tier=str(tier_val or ""),
                demand=parsed_counts["demand"],
                stock=parsed_counts["stock"],
                deficit=parsed_counts["deficit"],
                reason=str(entry.get("reason", "") or ""),
            )
        )

    return (
        AlchemistDemandPlan(
            schema_version=1,
            generated_at=gen_dt,
            max_age_days=max_age_days,
            weekly_charm_order=tuple(charm_order),
            protected_core_sets=tuple(protected_sets),
            monthly_gem_queue=tuple(queue),
        ),
        "ok",
    )


def _load_core_badge_templates(
    template_dir: Path | None = None,
) -> dict[str, np.ndarray]:
    """Load calibrated 28x28 RGB set badge templates from disk (cached)."""
    target_dir = template_dir or CORE_BADGE_TEMPLATE_DIR
    cached = _CORE_BADGE_TEMPLATE_CACHE.get(target_dir)
    if cached is not None:
        return cached
    loaded: dict[str, np.ndarray] = {}
    if target_dir.is_dir():
        for png_path in sorted(target_dir.glob("*.png")):
            try:
                arr = np.array(Image.open(png_path).convert("RGB"))
            except OSError:
                continue
            if arr.ndim == 3 and arr.shape[2] == 3 and arr.shape[0] >= 16 and arr.shape[1] >= 16:
                loaded[png_path.stem] = arr
    _CORE_BADGE_TEMPLATE_CACHE[target_dir] = loaded
    return loaded


def identify_core_cell_badge(
    image: np.ndarray | None,
    stock_box: tuple[int, int, int, int],
    *,
    templates: Mapping[str, np.ndarray] | None = None,
    min_score: float = CORE_BADGE_MIN_SCORE,
    min_margin: float = CORE_BADGE_MIN_MARGIN,
) -> tuple[str, float, float]:
    """Identify the set badge on a Tab 1 equipment-core cell fail-closed.

    Returns ``(set_name_or_UNKNOWN, best_score, margin_to_second)``.
    Any missing image, out-of-bounds/blank ROI, unmapped distractor match, low score,
    or insufficient separation from runner-up returns ``"UNKNOWN"``.
    """
    if not isinstance(image, np.ndarray) or image.ndim != 3 or image.shape[2] < 3:
        return "UNKNOWN", 0.0, 0.0
    valid_box = _valid_box4(stock_box)
    if valid_box is None:
        return "UNKNOWN", 0.0, 0.0

    tpl_map = templates if templates is not None else _load_core_badge_templates()
    if not tpl_map:
        return "UNKNOWN", 0.0, 0.0

    scx = (valid_box[0] + valid_box[2]) / 2.0
    scy = (valid_box[1] + valid_box[3]) / 2.0
    bx = round(scx + CORE_BADGE_OFFSET_XY[0])
    by = round(scy + CORE_BADGE_OFFSET_XY[1])
    h, w = image.shape[:2]
    x1 = bx - CORE_BADGE_ROI_HALF_SIZE
    y1 = by - CORE_BADGE_ROI_HALF_SIZE
    x2 = bx + CORE_BADGE_ROI_HALF_SIZE
    y2 = by + CORE_BADGE_ROI_HALF_SIZE
    if x1 < 0 or y1 < 0 or x2 > w or y2 > h:
        return "UNKNOWN", 0.0, 0.0

    roi = image[y1:y2, x1:x2, :3]
    if roi.size == 0 or float(np.std(roi)) < CORE_BADGE_MIN_ROI_STD:
        return "UNKNOWN", 0.0, 0.0

    cv2_any = cast(Any, cv2)
    scored: list[tuple[float, str]] = []
    for name, tpl in tpl_map.items():
        if roi.shape[0] < tpl.shape[0] or roi.shape[1] < tpl.shape[1]:
            continue
        res = cv2_any.matchTemplate(roi, tpl, cv2_any.TM_CCOEFF_NORMED)
        score = float(res.max())
        if math.isfinite(score):
            scored.append((score, name))

    if not scored:
        return "UNKNOWN", 0.0, 0.0
    scored.sort(key=lambda entry: entry[0], reverse=True)
    best_score, best_name = scored[0]
    second_score = scored[1][0] if len(scored) >= 2 else 0.0
    margin = best_score - second_score

    if (
        best_name.startswith("_")
        or best_name not in MONTHLY_GEM_SET_OPTIONS
        or best_score < min_score
        or margin < min_margin
    ):
        return "UNKNOWN", best_score, margin
    return best_name, best_score, margin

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


def is_tab2_gem_page(ocr_results: Sequence[Any]) -> bool:
    """Return True when OCR confirms the screen is on Tab 2 (炼制转换石), not Tab 1."""
    norm_parts: list[str] = []
    for row in ocr_results:
        item = _extract_ocr_item(row)
        if item is None:
            continue
        text, box = item
        cy = (box[1] + box[3]) / 2.0
        if cy < 70:
            continue
        norm = normalize_alchemist_text(text)
        if norm:
            norm_parts.append(norm)

    if not norm_parts:
        return False

    joined_norm = "".join(norm_parts)
    if any(normalize_alchemist_text(kw) in joined_norm for kw in TAB1_EXCLUSIVE_KEYWORDS):
        return False

    if any(normalize_alchemist_text(kw) in joined_norm for kw in TAB2_PAGE_KEYWORDS):
        return True

    mat_counter = parse_monthly_gem_material_counter(ocr_results)
    return mat_counter is not None and mat_counter[1] == TAB2_GEM_POWDER_REQUIRED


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


def is_tab1_core_select_page(ocr_results: Sequence[Any]) -> bool:
    """Return True when OCR confirms the Tab 1 equipment-core selection page."""
    has_needed = False
    has_held = False
    has_per_unit = False
    has_craft_times = False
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
        if not norm:
            continue
        if "所需材料" in norm or "requiredmaterial" in norm:
            has_needed = True
        if "持有材料" in norm or "ownedmaterial" in norm or "heldmaterial" in norm:
            has_held = True
        if (
            "每次需要" in norm
            or "根源材料" in norm
            or "登记最大数量" in norm
            or "登記最大數量" in norm
        ):
            has_per_unit = True
        if cx >= 886 and cy >= 625 and _CRAFT_TIMES_RE.search(text):
            has_craft_times = True
    return (has_needed and (has_held or has_per_unit or has_craft_times)) or (
        has_held and (has_per_unit or has_craft_times)
    )


def parse_tab1_core_needed_counter(
    ocr_results: Sequence[Any],
) -> tuple[int, int] | None:
    """Parse Tab 1 core-selection center counter ``needed_cur/needed_max`` (e.g. ``0/400``)."""
    return _parse_material_counter_by_labels(
        ocr_results,
        label_keywords=("所需材料", "材料", "required", "material"),
        fallback_area=(280, 470, 700, 535),
        min_required=TAB1_CORE_COST_PER_CHARM,
    )


def parse_tab1_craft_times_button(
    ocr_results: Sequence[Any],
) -> tuple[int, tuple[int, int, int, int]] | None:
    """Parse the bottom-right ``炼制N次`` button inside ``TAB1_CORE_CRAFT_BUTTON_AREA``."""
    bx1, by1, bx2, by2 = TAB1_CORE_CRAFT_BUTTON_AREA
    for row in ocr_results:
        item = _extract_ocr_item(row)
        if item is None:
            continue
        text, box = item
        cx = (box[0] + box[2]) / 2.0
        cy = (box[1] + box[3]) / 2.0
        if not (bx1 <= cx <= bx2 and by1 <= cy <= by2):
            continue
        if is_in_forbidden_extract_zone(box) or contains_forbidden_alchemist_spend_text(text):
            continue
        match = _CRAFT_TIMES_RE.search(text)
        if not match:
            continue
        token = match.group(1) or match.group(2)
        times = _parse_int_token(token)
        if times is not None and times >= 0:
            return times, box
    return None


def parse_tab1_core_stock_cells(
    ocr_results: Sequence[Any],
) -> list[tuple[int, tuple[int, int, int, int]]]:
    """Parse right-panel equipment core stock cells sorted descending by stock.

    Strictly filters out anything overlapping ``FORBIDDEN_EXTRACT_ZONE``.
    """
    gx1, gy1, gx2, gy2 = TAB1_CORE_GRID_AREA
    cells: list[tuple[int, tuple[int, int, int, int]]] = []
    for row in ocr_results:
        item = _extract_ocr_item(row)
        if item is None:
            continue
        text, box = item
        cx = (box[0] + box[2]) / 2.0
        cy = (box[1] + box[3]) / 2.0
        if not (gx1 <= cx <= gx2 and gy1 <= cy <= gy2):
            continue
        if is_in_forbidden_extract_zone(box):
            continue
        if not _STOCK_NUMBER_RE.match(text):
            continue
        stock = _parse_int_token(text)
        if stock is None or stock < 0:
            continue
        cells.append((stock, box))
    cells.sort(key=lambda entry: entry[0], reverse=True)
    return cells


def select_safe_core_cell(
    cells: Sequence[tuple[int, tuple[int, int, int, int]]],
    *,
    needed_max: int,
    floor: int,
    register_max_checked: bool,
    unit_cost: int = TAB1_CORE_COST_PER_CHARM,
    protected_sets: Collection[str] = (),
    cell_badges: Mapping[tuple[int, int, int, int], str] | None = None,
) -> tuple[str, tuple[int, int, int, int] | None, int]:
    """Select the highest-stock core cell that cannot breach ``EquipmentCoreFloor``.

    When ``protected_sets`` is non-empty, enforces Fail-Closed badge protection:
    - Any cell matching ``protected_sets`` is skipped.
    - Any cell with missing/``UNKNOWN`` badge is skipped.
    - Only high-confidence non-protected canonical set cells are eligible.

    Returns ``(status, click_box, stock)`` where ``status`` is one of:
    - ``"ok"``: safe to click ``click_box``
    - ``"all_protected_or_unknown"``: safe cells exist, but every cell is either
      protected or ``UNKNOWN`` (Fail-Closed skip)
    - ``"floor_protected_register_max"``: stock satisfies single-craft floor, but
      clicking while ``登记最大数量`` is checked could deduct up to ``needed_max``
      and breach ``floor`` (Fail-Closed skip)
    - ``"insufficient_stock"``: no eligible cell satisfies ``unit_cost + floor``
    - ``"no_cells"``: no valid safe cells outside ``FORBIDDEN_EXTRACT_ZONE``
    """
    if unit_cost <= 0 or needed_max < unit_cost or floor < 0:
        return "insufficient_stock", None, 0

    safe_cells = sorted(
        (
            (stock, box)
            for stock, box in cells
            if stock >= 0 and not is_in_forbidden_extract_zone(box)
        ),
        key=lambda entry: entry[0],
        reverse=True,
    )
    if not safe_cells:
        return "no_cells", None, 0

    protected_set_norm = frozenset(s for s in protected_sets if s in MONTHLY_GEM_SET_OPTIONS)
    if protected_set_norm:
        raw_max_stock = safe_cells[0][0]
        if cell_badges is None:
            return "all_protected_or_unknown", None, raw_max_stock
        eligible_cells: list[tuple[int, tuple[int, int, int, int]]] = []
        for stock, box in safe_cells:
            badge = cell_badges.get(box, "UNKNOWN")
            if badge in MONTHLY_GEM_SET_OPTIONS and badge not in protected_set_norm:
                eligible_cells.append((stock, box))
        if not eligible_cells:
            return "all_protected_or_unknown", None, raw_max_stock
        safe_cells = eligible_cells

    max_stock = safe_cells[0][0]
    batch_need = max(unit_cost, needed_max)

    if floor == 0:
        for stock, box in safe_cells:
            if stock >= unit_cost:
                return "ok", box, stock
        return "insufficient_stock", None, max_stock

    if register_max_checked:
        for stock, box in safe_cells:
            if stock >= batch_need + floor:
                return "ok", box, stock
        if max_stock >= unit_cost + floor:
            return "floor_protected_register_max", None, max_stock
        return "insufficient_stock", None, max_stock

    for stock, box in safe_cells:
        if stock >= unit_cost + floor:
            return "ok", box, stock
    return "insufficient_stock", None, max_stock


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
        # Ignore entire static top header/banner strip (cy < 155), including
        # "各套装每月可炼制2次。" even when OCR misreads individual characters.
        if cy < TOP_BANNER_MAX_Y:
            continue
        norm = normalize_alchemist_text(text)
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

    # 5) Standalone N/2 capsule on the bottom-right craft button (live 06e/06f layout).
    qx1, qy1, qx2, qy2 = TAB2_QUOTA_BUTTON_AREA
    for text, _, _, cx, cy in parsed_items:
        if not (qx1 <= cx <= qx2 and qy1 <= cy <= qy2):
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


def _strip_stat_phrases_for_set_match(text: str) -> str:
    """Strip explicit stat phrases and stat-named graded gem titles before set matching."""
    cleaned = _EXPLICIT_STAT_PHRASE_RE.sub(" ", str(text or ""))
    cleaned = _GRADED_STAT_GEM_RE.sub(" ", cleaned)
    cleaned = _STAT_GEM_PREFIX_RE.sub(" ", cleaned)
    return cleaned


def _matches_set_keyword_in_texts(stripped_texts: Sequence[str], kw: str) -> bool:
    """Match a set keyword via standalone token or explicit set/gem compound."""
    kw_norm = normalize_alchemist_text(kw)
    if not kw_norm:
        return False
    is_ascii = kw_norm.isascii()

    for raw in stripped_texts:
        if not raw.strip():
            continue
        for token in _TOKEN_SPLIT_RE.split(raw):
            if normalize_alchemist_text(token) == kw_norm:
                return True

        norm = normalize_alchemist_text(raw)
        if not norm:
            continue
        if is_ascii:
            if re.search(
                rf"(?<![a-z]){re.escape(kw_norm)}(?:set|gem|conversion)",
                norm,
            ):
                return True
        else:
            if any(
                (kw_norm + suffix) in norm
                for suffix in (
                    "套装",
                    "套裝",
                    "套",
                    "转换石",
                    "轉換石",
                    "上级",
                    "上級",
                    "下级",
                    "下級",
                )
            ):
                return True
    return False


def _items_in_area(
    items: Sequence[tuple[str, tuple[int, int, int, int]]],
    area: tuple[int, int, int, int],
) -> list[tuple[str, tuple[int, int, int, int]]]:
    """Filter OCR items whose center lies inside ``area``."""
    x1, y1, x2, y2 = area
    matched: list[tuple[str, tuple[int, int, int, int]]] = []
    for text, box in items:
        cx = (box[0] + box[2]) / 2.0
        cy = (box[1] + box[3]) / 2.0
        if x1 <= cx <= x2 and y1 <= cy <= y2:
            matched.append((text, box))
    return matched


def _filter_popup_overlay_items(
    items: Sequence[tuple[str, tuple[int, int, int, int]]],
) -> list[tuple[str, tuple[int, int, int, int]]]:
    """Filter out static top-banner UI copy/buttons (y2 <= 155) when inspecting overlays.

    Strictly preserves all popup-body items (y >= 160) and never weakens
    ``FORBIDDEN_EXTRACT_ZONE`` click protection.
    """
    filtered: list[tuple[str, tuple[int, int, int, int]]] = []
    for text, box in items:
        if box[3] <= TOP_BANNER_MAX_Y:
            continue
        norm = normalize_alchemist_text(text)
        if "可萃取" in norm or "各套装" in norm or "各套裝" in norm:
            continue
        if box[1] < TOP_BANNER_MAX_Y and "eachset" in norm:
            continue
        filtered.append((text, box))
    return filtered


def build_monthly_gem_confirm_rules(
    target_set: str,
) -> tuple[tuple[tuple[str, ...], ...], tuple[str, ...]]:
    """Build AND-of-OR required keyword groups and forbidden keywords for monthly gem craft."""
    target_kws = MONTHLY_GEM_SET_KEYWORDS.get(target_set, ())
    other_set_kws: list[str] = []
    for other_set, kws in MONTHLY_GEM_SET_KEYWORDS.items():
        if other_set != target_set:
            other_set_kws.extend(kws)
    required_groups = (
        CRAFT_ACTION_KEYWORDS,
        MONTHLY_GEM_PRODUCT_KEYWORDS,
        target_kws,
    )
    forbidden = MONTHLY_GEM_FORBIDDEN_KEYWORDS + tuple(other_set_kws)
    return required_groups, forbidden


def build_weekly_charm_confirm_rules(
    charm_kind: str,
) -> tuple[tuple[tuple[str, ...], ...], tuple[str, ...]]:
    """Build AND-of-OR required keyword groups and forbidden keywords for weekly charm craft."""
    product_kws = WEEKLY_CHARM_CONFIRM_KEYWORDS.get(charm_kind, ())
    forbidden = WEEKLY_CHARM_FORBIDDEN_KEYWORDS.get(charm_kind, ())
    required_groups = (
        CRAFT_ACTION_KEYWORDS,
        product_kws,
    )
    return required_groups, forbidden


def verify_selected_gem_set_name(
    ocr_results: Sequence[Any],
    set_key: str,
) -> bool:
    """Verify via center-panel OCR that the currently selected gem matches ``set_key``.

    Reads only the center preview/info panel (``x < 880, y >= 70``), strips explicit
    stat phrases and stat-prefixed graded gem titles (e.g. ``攻击力(%)``,
    ``速度 上级装备转换石``), requires a clean match for ``set_key``, and rejects any
    conflicting non-target set keyword (standalone token or set/gem compound).
    """
    target_keywords = MONTHLY_GEM_SET_KEYWORDS.get(set_key)
    if not target_keywords:
        return False

    stripped_center_texts: list[str] = []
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
        cleaned = _strip_stat_phrases_for_set_match(text)
        if cleaned.strip():
            stripped_center_texts.append(cleaned)

    if not stripped_center_texts:
        return False

    matched_target = any(
        _matches_set_keyword_in_texts(stripped_center_texts, kw)
        for kw in target_keywords
    )
    if not matched_target:
        return False

    # Reject if any other distinct set appears as a standalone token or set/gem compound.
    for other_set, other_keywords in MONTHLY_GEM_SET_KEYWORDS.items():
        if other_set == set_key:
            continue
        if any(
            _matches_set_keyword_in_texts(stripped_center_texts, kw)
            for kw in other_keywords
        ):
            return False
    return True


def _matches_stat_in_gem_title(raw_text: str, stat_key: str) -> bool:
    """Match a stat inside a full Tab 2 center gem title after stripping set brackets.

    Example: ``上级速度转换石【速度套装】`` -> strips ``【速度套装】`` -> ``上级速度转换石`` -> matches ``Speed``.
    Generic unselected title ``上级装备转换石`` never matches any stat.
    """
    if stat_key not in MONTHLY_GEM_STAT_OPTIONS:
        return False
    stripped = _SET_BRACKET_RE.sub(" ", str(raw_text or ""))
    # Also strip trailing bare set suffix like "速度套装" when not bracketed.
    stripped = re.sub(r"[\u4e00-\u9fff]{1,4}(?:套装|套裝)", " ", stripped)
    stripped = re.sub(r"\b[a-z]+\s+set\b", " ", stripped, flags=re.IGNORECASE)
    norm = normalize_alchemist_text(stripped)
    if not norm:
        return False
    if "随机" in norm or "隨機" in norm or "random" in norm:
        return False

    has_percent = (
        ("%" in stripped)
        or ("％" in stripped)
        or ("percent" in norm)
        or ("百分比" in norm)
    )

    if stat_key == "Speed":
        return "速度" in norm or bool(re.search(r"(?<![a-z])speed(?![a-z])", stripped, re.IGNORECASE))
    if stat_key == "AttackFlat":
        return (not has_percent) and any(
            k in norm for k in ("攻击力", "攻擊力", "攻击转换石", "攻擊轉換石", "attack")
        )
    if stat_key == "AttackPercent":
        return has_percent and any(k in norm for k in ("攻击力", "攻擊力", "攻击", "攻擊", "attack"))
    if stat_key == "DefenseFlat":
        return (not has_percent) and any(
            k in norm for k in ("防御力", "防禦力", "防御转换石", "防禦轉換石", "defense")
        )
    if stat_key == "DefensePercent":
        return has_percent and any(k in norm for k in ("防御力", "防禦力", "防御", "防禦", "defense"))
    if stat_key == "HealthFlat":
        return (not has_percent) and any(
            k in norm for k in ("生命值", "生命转换石", "生命轉換石", "health")
        )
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
            for k in ("暴击伤害", "暴擊傷害", "criticalhitdamage", "critdamage")
        )
    if stat_key == "Effectiveness":
        return any(k in norm for k in ("效果命中", "effectiveness"))
    if stat_key == "EffectResistance":
        return any(k in norm for k in ("效果抗性", "effectresistance"))
    return False


def verify_selected_gem_title(
    ocr_results: Sequence[Any],
    set_key: str,
    stat_key: str,
) -> bool:
    """Verify via center-panel full title that BOTH ``set_key`` and ``stat_key`` are selected.

    On live UI (06e -> 06f), clicking the set icon alone leaves the center title as
    generic ``上级装备转换石``. Only after clicking both the set icon AND stat row does
    the title become e.g. ``上级速度转换石【速度套装】``. Both set and stat MUST match.
    """
    if set_key not in MONTHLY_GEM_SET_KEYWORDS or stat_key not in MONTHLY_GEM_STAT_OPTIONS:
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
        if "可萃取" in norm or "各套装" in norm or "各套裝" in norm:
            continue
        if "随机" in norm or "隨機" in norm or "random" in norm:
            return False
        center_texts.append(text)

    if not center_texts:
        return False

    joined_norm = normalize_alchemist_text(" ".join(center_texts))
    if not any(normalize_alchemist_text(kw) in joined_norm for kw in MONTHLY_GEM_PRODUCT_KEYWORDS):
        return False

    if not verify_selected_gem_set_name(ocr_results, set_key):
        return False

    return any(_matches_stat_in_gem_title(t, stat_key) for t in center_texts)


def _valid_box4(box: Any) -> tuple[int, int, int, int] | None:
    """Return a normalized non-degenerate 4-int bounding box tuple, or ``None`` if invalid."""
    if not isinstance(box, tuple) or len(box) != 4:
        return None
    coords: list[int] = []
    for v in box:
        if isinstance(v, (bool, np.bool_)) or not isinstance(
            v, (int, float, np.integer, np.floating)
        ):
            return None
        try:
            fv = float(v)
        except OverflowError:
            return None
        if not math.isfinite(fv):
            return None
        coords.append(int(fv))
    x1, y1, x2, y2 = coords
    if x2 <= x1 or y2 <= y1:
        return None
    return (x1, y1, x2, y2)


def find_alchemist_popup_confirm_button_in_items(
    ocr_results: Sequence[Any],
    *,
    cancel_box: tuple[int, int, int, int] | None = None,
) -> tuple[str, tuple[int, int, int, int]] | None:
    """Locate a safe right-side craft confirmation button (e.g. blue ``炼制``) via OCR.

    Fail-closed guards:
    - Restricts candidates strictly to ``POPUP_CONFIRM_BUTTON_SAFE_AREA``
      (right of ``POPUP_CANCEL`` and outside ``FORBIDDEN_EXTRACT_ZONE``).
    - Rejects immediately if any text in that zone contains forbidden spend/extract
      keywords or cancel labels.
    - When ``cancel_box`` is provided, additionally requires the candidate button to lie
      strictly right of ``cancel_box`` (``box[0] >= cancel_box[2] + 40``) and vertically
      aligned on the same row (``abs(cy(box) - cy(cancel_box)) <= 45``) so popup body
      lines can never masquerade as the confirmation button.
    - Accepts only explicit safe confirmation labels in ``POPUP_CONFIRM_SAFE_LABELS``.
    """
    parsed_items: list[tuple[str, tuple[int, int, int, int]]] = []
    for row in ocr_results:
        item = _extract_ocr_item(row)
        if item is not None:
            parsed_items.append(item)

    zone_items = _items_in_area(parsed_items, POPUP_CONFIRM_BUTTON_SAFE_AREA)
    if not zone_items:
        return None

    for text, _ in zone_items:
        if (
            contains_forbidden_alchemist_spend_text(text)
            or FORBIDDEN_EQUIPMENT_CONSUME_RE.search(text)
        ):
            return None
        if normalize_alchemist_text(text) in POPUP_CANCEL_LABELS:
            return None

    valid_cancel = _valid_box4(cancel_box)
    cancel_cy = (
        (valid_cancel[1] + valid_cancel[3]) / 2.0
        if valid_cancel is not None
        else None
    )

    for text, box in zone_items:
        if is_in_forbidden_extract_zone(box):
            continue
        if normalize_alchemist_text(text) not in POPUP_CONFIRM_SAFE_LABELS:
            continue
        if valid_cancel is not None and cancel_cy is not None:
            if box[0] < valid_cancel[2] + 40:
                continue
            box_cy = (box[1] + box[3]) / 2.0
            if abs(box_cy - cancel_cy) > 45.0:
                continue
        return text, box
    return None


def _popup_mentions_set_stat_or_product(
    texts: Sequence[str],
    stripped_texts: Sequence[str],
    joined_norm: str,
) -> bool:
    """Return True if popup text mentions any set, stat, or craft product name."""
    if any(
        _matches_set_keyword_in_texts(stripped_texts, kw)
        for kw in _ALL_SET_KEYWORDS_NORM
    ):
        return True
    if any(_EXPLICIT_STAT_PHRASE_RE.search(t) for t in texts):
        return True
    for stat_key in MONTHLY_GEM_STAT_OPTIONS:
        if any(_matches_stat_in_gem_title(t, stat_key) for t in texts):
            return True
    product_hints = (
        MONTHLY_GEM_PRODUCT_KEYWORDS
        + WEEKLY_CHARM_CONFIRM_KEYWORDS["equipment_charm"]
        + WEEKLY_CHARM_CONFIRM_KEYWORDS["accessory_charm"]
    )
    return any(normalize_alchemist_text(kw) in joined_norm for kw in product_hints)


def _match_concise_craft_prompt(
    joined_raw: str,
    *,
    expected_craft_times: int | None,
    allow_unsized_concise_prompt: bool,
) -> tuple[bool, str]:
    """Validate concise live confirmation prompts such as ``是否进行4次炼制？``."""
    cn_match = _CONCISE_CRAFT_PROMPT_CN_RE.search(joined_raw)
    en_match = None if cn_match else _CONCISE_CRAFT_PROMPT_EN_RE.search(joined_raw)
    match = cn_match or en_match
    if match is None:
        return False, "product_mismatch"

    count_token = match.group(1) if cn_match else (match.group(1) or match.group(2))
    parsed_count = _parse_int_token(count_token) if count_token else None

    if expected_craft_times is not None:
        if expected_craft_times < 1:
            return False, "craft_times_mismatch"
        if parsed_count is None:
            if allow_unsized_concise_prompt:
                return True, "ok"
            return False, "craft_times_mismatch"
        if parsed_count != expected_craft_times:
            return False, "craft_times_mismatch"
        return True, "ok"

    if parsed_count is not None:
        if parsed_count >= 1:
            return True, "ok"
        return False, "craft_times_mismatch"
    if allow_unsized_concise_prompt:
        return True, "ok"
    return False, "craft_times_mismatch"


def verify_alchemist_craft_confirm_popup(
    ocr_texts: Sequence[Any],
    expected_product_keywords: Sequence[str] = (),
    *,
    required_keyword_groups: Sequence[Sequence[str]] | None = None,
    forbidden_extra_keywords: Sequence[str] = (),
    max_gold_cost: int | None = None,
    allow_concise_craft_prompt: bool = False,
    expected_craft_times: int | None = None,
    allow_unsized_concise_prompt: bool = False,
) -> tuple[bool, str]:
    """Fail-closed pure validator for the final craft confirmation popup.

    Checks:
    1. Non-empty OCR text.
    2. Zero forbidden spend/extract/currency/equipment-consume keywords.
    3. Zero caller-supplied ``forbidden_extra_keywords`` (e.g. ``随机``/wrong charm kind/
       conflicting non-target set keywords).
    4. Optional gold cost ceiling if ``max_gold_cost`` is specified.
    5. AND-of-OR match across ``required_keyword_groups`` (plus ``expected_product_keywords``
       when provided for backward compatibility).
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
    stripped_texts = [_strip_stat_phrases_for_set_match(t) for t in texts]

    for fkw in forbidden_extra_keywords:
        fnorm = normalize_alchemist_text(fkw)
        if not fnorm:
            continue
        if fnorm in _ALL_SET_KEYWORDS_NORM:
            if _matches_set_keyword_in_texts(stripped_texts, fnorm):
                return False, "forbidden_popup_keyword"
        elif fnorm in joined_norm:
            return False, "forbidden_popup_keyword"

    groups: list[list[str]] = []
    if required_keyword_groups is not None:
        if not required_keyword_groups:
            return False, "product_mismatch"
        for grp in required_keyword_groups:
            norm_grp = [
                normalize_alchemist_text(kw)
                for kw in grp
                if normalize_alchemist_text(kw)
            ]
            if not norm_grp:
                return False, "product_mismatch"
            groups.append(norm_grp)
    if expected_product_keywords:
        norm_exp = [
            normalize_alchemist_text(kw)
            for kw in expected_product_keywords
            if normalize_alchemist_text(kw)
        ]
        if norm_exp:
            groups.append(norm_exp)

    if not groups:
        return False, "product_mismatch"

    full_matched = True
    for group in groups:
        is_set_group = all(kw in _ALL_SET_KEYWORDS_NORM for kw in group)
        if is_set_group:
            if not any(_matches_set_keyword_in_texts(stripped_texts, kw) for kw in group):
                full_matched = False
                break
        else:
            if not any(kw in joined_norm for kw in group):
                full_matched = False
                break

    if full_matched:
        return True, "ok"

    if allow_concise_craft_prompt and not _popup_mentions_set_stat_or_product(
        texts, stripped_texts, joined_norm
    ):
        return _match_concise_craft_prompt(
            joined_raw,
            expected_craft_times=expected_craft_times,
            allow_unsized_concise_prompt=allow_unsized_concise_prompt,
        )

    return False, "product_mismatch"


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


def _last_daily_reset_time(config, *, now: datetime | None = None) -> datetime:
    """Compute the latest server daily reset timestamp aligned with ``server_time_offset()``."""
    hour, minute = _resolve_server_update_hm(config)
    local_now = now if now is not None else datetime.now()
    diff = server_time_offset()
    server_now = local_now - diff
    server_day = server_now - timedelta(hours=hour, minutes=minute)
    day_start_server = server_day.replace(
        hour=hour, minute=minute, second=0, microsecond=0
    )
    return day_start_server + diff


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


def get_monthly_gem_selection_mode(config) -> str:
    """Return configured Tab 2 selection mode (``"fixed"`` or ``"demand_plan"``)."""
    mode = _config_str(
        config,
        "AlchemistTower_MonthlyGemSelectionMode",
        "SanctuaryDaily.AlchemistTower.MonthlyGemSelectionMode",
        default="fixed",
    )
    return mode or "fixed"


def is_monthly_gem_checked_today(config, *, now: datetime | None = None) -> bool:
    """Return True if ``demand_plan`` mode already checked Tab 2 since the latest daily reset."""
    last_checked = _read_runtime_stamp(
        config,
        "AlchemistTowerRuntime_MonthlyGemLastChecked",
        MONTHLY_GEM_LAST_CHECKED_PATH,
    )
    if last_checked is None:
        return False
    reset = _last_daily_reset_time(config, now=now)
    if last_checked.tzinfo is None and reset.tzinfo is not None:
        last_checked = last_checked.replace(tzinfo=reset.tzinfo)
    elif last_checked.tzinfo is not None and reset.tzinfo is None:
        reset = reset.replace(tzinfo=last_checked.tzinfo)
    return last_checked >= reset


def mark_monthly_gem_checked(config, *, now: datetime | None = None) -> None:
    _write_runtime_stamp(
        config,
        "AlchemistTowerRuntime_MonthlyGemLastChecked",
        MONTHLY_GEM_LAST_CHECKED_PATH,
        now,
    )
    logger.info("AlchemistTower: persisted MonthlyGemLastChecked stamp")


def should_run_alchemist_tower(config, *, now: datetime | None = None) -> bool:
    """Return True only when at least one Alchemist Tower feature is enabled and due."""
    need_weekly = is_weekly_charm_enabled(config) and not is_weekly_charm_done_this_week(
        config, now=now
    )
    if get_monthly_gem_selection_mode(config) == "demand_plan":
        need_monthly = is_monthly_gem_enabled(config) and not is_monthly_gem_checked_today(
            config, now=now
        )
    else:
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
    MAX_DEMAND_CANDIDATES = MAX_DEMAND_CANDIDATES
    TAB1_CORE_GRID_MAX_SCROLLS = TAB1_CORE_GRID_MAX_SCROLLS
    TAB2_POST_CRAFT_SETTLE_TIMEOUT_SECONDS = TAB2_POST_CRAFT_SETTLE_TIMEOUT_SECONDS
    TAB2_POST_CRAFT_SETTLE_MAX_POLLS = TAB2_POST_CRAFT_SETTLE_MAX_POLLS
    TAB2_POST_CRAFT_SETTLE_INTERVAL_SECONDS = TAB2_POST_CRAFT_SETTLE_INTERVAL_SECONDS
    TAB2_SWITCH_MAX_ATTEMPTS = TAB2_SWITCH_MAX_ATTEMPTS
    TAB2_SWITCH_WAIT_SECONDS = TAB2_SWITCH_WAIT_SECONDS
    POPUP_CANCEL_MAX_CLICKS = POPUP_CANCEL_MAX_CLICKS
    REWARD_OVERLAY_MAX_CLICKS = REWARD_OVERLAY_MAX_CLICKS
    REWARD_OVERLAY_CLICK_INTERVAL_SECONDS = REWARD_OVERLAY_CLICK_INTERVAL_SECONDS
    REWARD_OVERLAY_TIMEOUT_SECONDS = REWARD_OVERLAY_TIMEOUT_SECONDS
    REWARD_OVERLAY_MAX_POLLS = REWARD_OVERLAY_MAX_POLLS
    CORE_STOCK_WAIT_TIMEOUT_SECONDS = CORE_STOCK_WAIT_TIMEOUT_SECONDS
    CORE_STOCK_WAIT_MAX_POLLS = CORE_STOCK_WAIT_MAX_POLLS
    CORE_STOCK_WAIT_POLL_INTERVAL_SECONDS = CORE_STOCK_WAIT_POLL_INTERVAL_SECONDS
    TAB1_CORE_PAGE_WAIT_TIMEOUT_SECONDS = TAB1_CORE_PAGE_WAIT_TIMEOUT_SECONDS
    TAB1_CORE_PAGE_WAIT_MAX_POLLS = TAB1_CORE_PAGE_WAIT_MAX_POLLS
    TAB1_EXIT_PRECHECK_MAX_POLLS = TAB1_EXIT_PRECHECK_MAX_POLLS
    TAB1_EXIT_PRECHECK_INTERVAL_SECONDS = TAB1_EXIT_PRECHECK_INTERVAL_SECONDS
    TAB1_EXIT_TIMEOUT_SECONDS = TAB1_EXIT_TIMEOUT_SECONDS
    TAB1_EXIT_MAX_BACK_CLICKS = TAB1_EXIT_MAX_BACK_CLICKS
    TAB1_EXIT_MAX_POLLS = TAB1_EXIT_MAX_POLLS
    ENTER_TOWER_TIMEOUT_SECONDS = ENTER_TOWER_TIMEOUT_SECONDS
    MAX_ENTER_TOWER_POLLS = MAX_ENTER_TOWER_POLLS
    CONFIRM_WAIT_TIMEOUT_SECONDS = CONFIRM_WAIT_TIMEOUT_SECONDS
    CONFIRM_WAIT_MAX_POLLS = CONFIRM_WAIT_MAX_POLLS
    RETURN_SANCTUARY_TIMEOUT_SECONDS = RETURN_SANCTUARY_TIMEOUT_SECONDS
    RETURN_SANCTUARY_BACK_INTERVAL_SECONDS = RETURN_SANCTUARY_BACK_INTERVAL_SECONDS
    MAX_RETURN_SANCTUARY_STEPS = MAX_RETURN_SANCTUARY_STEPS
    MAX_RETURN_SANCTUARY_POLLS = MAX_RETURN_SANCTUARY_POLLS

    def __init__(self, config, device=None, task="SanctuaryDaily"):
        super().__init__(config, device=device, task=task)
        self._may_have_entered_tower = False
        self._last_return_page: str | None = None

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

    def _is_blocking_popup_still_visible(self) -> bool:
        """Return True if any native popup, TOUCH_TO_CLOSE overlay, OCR cancel, or forbidden copy remains."""
        if (
            self._appear_button(POPUP_CANCEL)
            or self._appear_button(POPUP_CONFIRM)
            or self._appear_button(TOUCH_TO_CLOSE)
        ):
            return True
        items = self._ocr_area_items(POPUP_TEXT_AREA, "AlchemistPopupCancelVerify")
        filtered = _filter_popup_overlay_items(items)
        if self._find_ocr_cancel_button(filtered) is not None:
            return True
        joined = " ".join(t for t, _ in filtered)
        if contains_forbidden_alchemist_spend_text(joined):
            return True
        return bool(FORBIDDEN_EQUIPMENT_CONSUME_RE.search(joined))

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
                items = _filter_popup_overlay_items(
                    self._ocr_area_items(POPUP_TEXT_AREA, "AlchemistPopupCancel")
                )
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
            if not self._is_blocking_popup_still_visible():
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
        """Close post-craft reward overlay via TOUCH_TO_CLOSE only when zero forbidden text appears.

        Fail-closed:
        - Immediately delegates both ``POPUP_CANCEL`` and ``POPUP_CONFIRM`` to
          ``_cancel_popup_or_raise()`` and returns ``False``.
        - Enforces an explicit click cap (``<= 4``) and throttle interval on ``TOUCH_TO_CLOSE``.
        - Never returns ``True`` if ``TOUCH_TO_CLOSE`` or any blocking popup remains visible.
        """
        timeout = Timer(self.REWARD_OVERLAY_TIMEOUT_SECONDS, count=0).start()
        click_throttle = Timer(
            self.REWARD_OVERLAY_CLICK_INTERVAL_SECONDS, count=0
        ).clear()
        touch_clicks = 0

        for _ in range(self.REWARD_OVERLAY_MAX_POLLS):
            if self.device.image is None:
                self.device.screenshot()
            if self._appear_button(POPUP_CANCEL) or self._appear_button(POPUP_CONFIRM):
                self._cancel_popup_or_raise(reason="unexpected_popup_after_craft")
                return False
            if not self._appear_button(TOUCH_TO_CLOSE):
                return True

            items = self._ocr_area_items(POPUP_TEXT_AREA, "AlchemistRewardOverlay")
            filtered = _filter_popup_overlay_items(items)
            joined = " ".join(t for t, _ in filtered)
            if (
                contains_forbidden_alchemist_spend_text(joined)
                or FORBIDDEN_EQUIPMENT_CONSUME_RE.search(joined)
            ):
                self._cancel_popup_or_raise(reason="forbidden_text_on_reward_overlay")
                return False

            if touch_clicks >= self.REWARD_OVERLAY_MAX_CLICKS or timeout.reached():
                logger.warning(
                    f"AlchemistTower: reward overlay remained visible after "
                    f"{touch_clicks} TOUCH_TO_CLOSE clicks; aborting fail-closed"
                )
                return False

            if (
                self.REWARD_OVERLAY_CLICK_INTERVAL_SECONDS <= 0
                or click_throttle.reached()
            ):
                self.device.click(TOUCH_TO_CLOSE)
                touch_clicks += 1
                click_throttle.reset()
            self._sleep_if_supported(self.REWARD_OVERLAY_CLICK_INTERVAL_SECONDS)
            self.device.screenshot()

        if self.device.image is not None:
            if self._appear_button(POPUP_CANCEL) or self._appear_button(POPUP_CONFIRM):
                self._cancel_popup_or_raise(reason="unexpected_popup_after_craft")
                return False
            if not self._appear_button(TOUCH_TO_CLOSE):
                return True

        logger.warning(
            f"AlchemistTower: reward overlay did not close within poll budget "
            f"(clicks={touch_clicks}); aborting fail-closed"
        )
        return False

    def _find_alchemist_popup_confirm_button(
        self,
    ) -> tuple[ButtonWrapper | None, tuple[str, tuple[int, int, int, int]] | None]:
        """Find a safe craft confirmation button without ever calling ``handle_popup_confirm()``.

        Matches ``POPUP_CONFIRM`` first; if absent (live Alchemist popup uses a blue
        ``炼制`` button instead of generic ``确定``), falls back to strict OCR inside
        ``POPUP_CONFIRM_BUTTON_SAFE_AREA``.
        """
        if self._appear_button(POPUP_CONFIRM):
            return POPUP_CONFIRM, None
        cancel_box: tuple[int, int, int, int] | None = None
        if self._appear_button(POPUP_CANCEL):
            cancel_box = _valid_box4(getattr(POPUP_CANCEL, "button", None))
        items = self._ocr_area_items(
            POPUP_CONFIRM_BUTTON_SAFE_AREA, "AlchemistPopupConfirmButton"
        )
        matched = find_alchemist_popup_confirm_button_in_items(
            items, cancel_box=cancel_box
        )
        if matched is None:
            return None, None
        return None, matched

    def _confirm_craft_popup_two_frames(
        self,
        expected_product_keywords: Sequence[str] = (),
        *,
        required_keyword_groups: Sequence[Sequence[str]] | None = None,
        forbidden_extra_keywords: Sequence[str] = (),
        max_gold_cost: int | None = None,
        allow_concise_craft_prompt: bool = False,
        expected_craft_times: int | None = None,
        allow_unsized_concise_prompt: bool = False,
    ) -> bool:
        """Require two consecutive fresh frames of the craft confirmation popup to pass validation.

        If either frame contains forbidden spend/extract text or mismatches the expected
        product name, cancels via ``POPUP_CANCEL`` (or raises ``RequestHumanTakeover``)
        and returns ``False`` without ever clicking the confirmation button.
        """
        wait_timer = Timer(self.CONFIRM_WAIT_TIMEOUT_SECONDS, count=0).start()
        for poll_idx in range(self.CONFIRM_WAIT_MAX_POLLS):
            if poll_idx > 0:
                if wait_timer.reached():
                    break
                self._sleep_if_supported(0.25)
                self.device.screenshot()
            elif self.device.image is None:
                self.device.screenshot()
            if self._appear_button(POPUP_CONFIRM) or self._appear_button(POPUP_CANCEL):
                break
        else:
            logger.warning("AlchemistTower: craft confirmation popup did not appear")
            return False

        if not self._appear_button(POPUP_CONFIRM) and not self._appear_button(POPUP_CANCEL):
            logger.warning("AlchemistTower: craft confirmation popup did not appear")
            return False

        confirm_wrapper: ButtonWrapper | None = None
        confirm_ocr_btn: tuple[str, tuple[int, int, int, int]] | None = None
        for frame_idx in range(2):
            if frame_idx > 0:
                self._sleep_if_supported(0.2)
                self.device.screenshot()
            confirm_wrapper, confirm_ocr_btn = self._find_alchemist_popup_confirm_button()
            if confirm_wrapper is None and confirm_ocr_btn is None:
                if self._appear_button(POPUP_CANCEL):
                    self._cancel_popup_or_raise(reason="confirm_button_missing")
                return False
            popup_items = self._ocr_area_items(
                POPUP_TEXT_AREA, f"AlchemistConfirmFrame{frame_idx + 1}"
            )
            ok, reason = verify_alchemist_craft_confirm_popup(
                popup_items,
                expected_product_keywords,
                required_keyword_groups=required_keyword_groups,
                forbidden_extra_keywords=forbidden_extra_keywords,
                max_gold_cost=max_gold_cost,
                allow_concise_craft_prompt=allow_concise_craft_prompt,
                expected_craft_times=expected_craft_times,
                allow_unsized_concise_prompt=allow_unsized_concise_prompt,
            )
            if not ok:
                logger.warning(
                    f"AlchemistTower: confirmation popup rejected on frame {frame_idx + 1} "
                    f"(reason={reason}); cancelling fail-closed"
                )
                self._cancel_popup_or_raise(reason=f"confirm_rejected_{reason}")
                return False

        if confirm_wrapper is not None:
            self.device.click(confirm_wrapper)
        elif confirm_ocr_btn is not None:
            label_text, box = confirm_ocr_btn
            if not self._safe_click(
                box, "AlchemistPopupConfirmButton", label_text=label_text
            ):
                self._cancel_popup_or_raise(reason="confirm_button_unsafe")
                return False
        else:
            self._cancel_popup_or_raise(reason="confirm_button_missing")
            return False
        self._sleep_if_supported(0.4)
        self.device.screenshot()
        return self._dismiss_safe_reward_overlay()

    def _confirm_or_complete_craft(
        self,
        expected_product_keywords: Sequence[str] = (),
        *,
        required_keyword_groups: Sequence[Sequence[str]] | None = None,
        forbidden_extra_keywords: Sequence[str] = (),
        max_gold_cost: int | None = None,
        direct_complete_check: Callable[[], bool] | None = None,
        allow_concise_craft_prompt: bool = False,
        expected_craft_times: int | None = None,
        allow_unsized_concise_prompt: bool = False,
    ) -> bool:
        """Handle both live post-craft outcomes fail-closed without ``handle_popup_confirm()``.

        1. Confirmation popup appears (``POPUP_CONFIRM`` / ``POPUP_CANCEL``): delegates to
           ``_confirm_craft_popup_two_frames()`` (strict two-frame AND validation).
        2. Direct craft animation / reward overlay (no confirmation popup): closes
           ``TOUCH_TO_CLOSE`` via ``_dismiss_safe_reward_overlay()``, or succeeds when
           ``direct_complete_check()`` verifies craft completion with zero forbidden text.
        """
        wait_timer = Timer(self.CONFIRM_WAIT_TIMEOUT_SECONDS, count=0).start()
        for poll_idx in range(self.CONFIRM_WAIT_MAX_POLLS):
            if poll_idx > 0:
                if wait_timer.reached():
                    break
                self._sleep_if_supported(0.25)
                self.device.screenshot()
            elif self.device.image is None:
                self.device.screenshot()

            if self._appear_button(POPUP_CONFIRM) or self._appear_button(POPUP_CANCEL):
                return self._confirm_craft_popup_two_frames(
                    expected_product_keywords,
                    required_keyword_groups=required_keyword_groups,
                    forbidden_extra_keywords=forbidden_extra_keywords,
                    max_gold_cost=max_gold_cost,
                    allow_concise_craft_prompt=allow_concise_craft_prompt,
                    expected_craft_times=expected_craft_times,
                    allow_unsized_concise_prompt=allow_unsized_concise_prompt,
                )

            if self._appear_button(TOUCH_TO_CLOSE):
                return self._dismiss_safe_reward_overlay()

            if direct_complete_check is not None and direct_complete_check():
                return True

        logger.warning("AlchemistTower: neither craft confirmation popup nor direct completion appeared")
        return False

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

    def _is_in_main(self) -> bool:
        if self.device.image is None:
            return False
        return bool(
            WHITE_STAR.match_template_luma(self.device.image)
            and POPUP_OVERLAY.match_color(self.device.image, threshold=30)
        )

    def _is_register_max_checked(self) -> bool:
        """Detect whether Tab 1 ``登记最大数量`` checkbox has a green checkmark.

        Fail-closed default: returns ``True`` when the frame is unavailable or blank so
        the floor guard never underestimates the batch consumption.
        """
        image = getattr(self.device, "image", None)
        if not isinstance(image, np.ndarray) or image.ndim != 3:
            return True
        x1, y1, x2, y2 = TAB1_REGISTER_MAX_CHECKBOX_AREA
        h, w = image.shape[:2]
        if x2 > w or y2 > h or x1 < 0 or y1 < 0:
            return True
        patch = image[y1:y2, x1:x2]
        if patch.size == 0 or int(patch.max()) == 0:
            return True
        r = patch[:, :, 0].astype(np.int16)
        g = patch[:, :, 1].astype(np.int16)
        b = patch[:, :, 2].astype(np.int16)
        green_mask = (g >= 120) & ((g - r) >= 30) & ((g - b) >= 20)
        return float(np.mean(green_mask)) >= 0.04

    def _enter_alchemist_tower(self) -> bool:
        """Enter Alchemist's Steeple from ``page_sanctuary`` without calling ``ui_goto()``."""
        if self.device.image is None:
            self.device.screenshot()
        if self._appear_button(POPUP_CANCEL) or self._appear_button(POPUP_CONFIRM):
            self._cancel_popup_or_raise(reason="popup_before_enter_tower")
            return False
        if self._is_in_alchemist_tower():
            self._may_have_entered_tower = True
            return True

        timeout = Timer(self.ENTER_TOWER_TIMEOUT_SECONDS, count=0).start()
        retry = Timer(1.5, count=0).clear()
        for _ in range(self.MAX_ENTER_TOWER_POLLS):
            if self._appear_button(POPUP_CANCEL) or self._appear_button(POPUP_CONFIRM):
                self._cancel_popup_or_raise(reason="popup_while_entering_tower")
                return False
            if self._is_in_alchemist_tower():
                self._may_have_entered_tower = True
                return True
            if timeout.reached():
                break
            if retry.reached() and self._appear_button(ALCHEMISTS_TOWER):
                self._may_have_entered_tower = True
                self.device.click(ALCHEMISTS_TOWER)
                retry.reset()
            self._sleep_if_supported(0.3)
            self.device.screenshot()

        if self.device.image is not None and self._is_in_alchemist_tower():
            self._may_have_entered_tower = True
            return True
        logger.warning("AlchemistTower: timed out entering Alchemist's Steeple")
        return False

    def _return_to_sanctuary(self) -> bool:
        """Bounded fail-closed BACK loop back to ``page_sanctuary``.

        Checks both ``_is_in_sanctuary()`` and ``_is_in_main()`` on every frame and
        uses a >=2.0s BACK interval so a double BACK never overshoots into ``page_main``
        and clicks the player avatar at ``(46, 35)``. Never calls ``ui_goto()``.
        """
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
                if not self._dismiss_safe_reward_overlay():
                    logger.warning(
                        "AlchemistTower: stuck reward overlay prevented return to page_sanctuary"
                    )
                    break
                continue
            if self._is_in_sanctuary():
                self._last_return_page = "page_sanctuary"
                return True
            if self._is_in_main():
                self._last_return_page = "page_main"
                logger.info(
                    "AlchemistTower: already on page_main during return; "
                    "stopping BACK clicks immediately to avoid clicking player avatar"
                )
                return True
            if timeout.reached() or back_clicks >= self.MAX_RETURN_SANCTUARY_STEPS:
                break
            if back_throttle.reached():
                if self._is_in_main():
                    self._last_return_page = "page_main"
                    return True
                if self._appear_button(BACK):
                    self.device.click(BACK)
                else:
                    self.device.click(BACK_FALLBACK_BUTTON)
                back_clicks += 1
                back_throttle.reset()
            self._sleep_if_supported(0.3)
            self.device.screenshot()

        if self.device.image is not None:
            if self._is_in_sanctuary():
                self._last_return_page = "page_sanctuary"
                return True
            if self._is_in_main():
                self._last_return_page = "page_main"
                logger.info(
                    "AlchemistTower: settled on page_main after BACK; stopping safely"
                )
                return True
        logger.warning("AlchemistTower: timed out returning to page_sanctuary")
        return False

    def _poll_tab1_core_select_page(
        self,
    ) -> list[tuple[str, tuple[int, int, int, int]]] | None:
        """Bounded short poll waiting for the Tab 1 equipment-core selection page."""
        timeout = Timer(self.TAB1_CORE_PAGE_WAIT_TIMEOUT_SECONDS, count=0).start()
        for poll_idx in range(self.TAB1_CORE_PAGE_WAIT_MAX_POLLS):
            if poll_idx > 0:
                if timeout.reached():
                    break
                self._sleep_if_supported(self.CORE_STOCK_WAIT_POLL_INTERVAL_SECONDS)
            self.device.screenshot()
            if self._appear_button(POPUP_CANCEL) or self._appear_button(POPUP_CONFIRM):
                return None
            page_ocr = self._ocr_area_items(FULL_SCREEN_OCR_AREA, "AlchemistTab1CorePage")
            if is_tab1_core_select_page(page_ocr):
                return page_ocr
        return None

    def _exit_tab1_core_select_page(self) -> bool:
        """Return from the Tab 1 core-selection page back to the Tab 1 dual-card screen.

        Guards against double-BACK overshoot to ``page_sanctuary`` / ``page_main``:
        1. Short pre-check before the first BACK waits for Tab 1 card fade-in or confirms
           we are still on ``is_tab1_core_select_page()``.
        2. Enforces ``>= RETURN_SANCTUARY_BACK_INTERVAL_SECONDS`` (2.2s) between BACK
           clicks and re-checks ``_is_in_sanctuary()`` / ``_is_in_main()`` immediately
           before every click so ``page_main`` halts with zero avatar clicks.
        """
        def _tab1_cards_visible() -> bool:
            cards = parse_weekly_charm_cards(
                self._ocr_area_items(TAB1_CARDS_AREA, "AlchemistTab1Cards")
            )
            return (
                cards["equipment_charm"].status != "unknown"
                and cards["accessory_charm"].status != "unknown"
            )

        # Phase 1: short pre-check before sending the first BACK click.
        for pre_idx in range(self.TAB1_EXIT_PRECHECK_MAX_POLLS):
            if self.device.image is None:
                self.device.screenshot()
            if self._is_in_sanctuary():
                self._last_return_page = "page_sanctuary"
                return False
            if self._is_in_main():
                self._last_return_page = "page_main"
                logger.info(
                    "AlchemistTower: on page_main before exiting Tab 1 core page; "
                    "stopping BACK clicks immediately to avoid clicking player avatar"
                )
                return False
            if self._appear_button(POPUP_CANCEL) or self._appear_button(POPUP_CONFIRM):
                self._cancel_popup_or_raise(reason="popup_exiting_tab1_core_page")
            if self._appear_button(TOUCH_TO_CLOSE) and not self._dismiss_safe_reward_overlay():
                return False
            if _tab1_cards_visible():
                return True
            page_ocr = self._ocr_area_items(FULL_SCREEN_OCR_AREA, "AlchemistTab1CorePage")
            if is_tab1_core_select_page(page_ocr):
                break
            if pre_idx + 1 < self.TAB1_EXIT_PRECHECK_MAX_POLLS:
                self._sleep_if_supported(self.TAB1_EXIT_PRECHECK_INTERVAL_SECONDS)
                self.device.screenshot()

        # Phase 2: bounded BACK loop throttled by >= RETURN_SANCTUARY_BACK_INTERVAL_SECONDS.
        timeout = Timer(self.TAB1_EXIT_TIMEOUT_SECONDS, count=0).start()
        back_throttle = Timer(self.RETURN_SANCTUARY_BACK_INTERVAL_SECONDS, count=0).clear()
        back_clicks = 0

        for _ in range(self.TAB1_EXIT_MAX_POLLS):
            if self.device.image is None:
                self.device.screenshot()
            if self._is_in_sanctuary():
                self._last_return_page = "page_sanctuary"
                return False
            if self._is_in_main():
                self._last_return_page = "page_main"
                logger.info(
                    "AlchemistTower: reached page_main while exiting Tab 1 core page; "
                    "stopping BACK clicks immediately to avoid clicking player avatar"
                )
                return False
            if self._appear_button(POPUP_CANCEL) or self._appear_button(POPUP_CONFIRM):
                self._cancel_popup_or_raise(reason="popup_exiting_tab1_core_page")
                continue
            if self._appear_button(TOUCH_TO_CLOSE) and not self._dismiss_safe_reward_overlay():
                return False
            if _tab1_cards_visible():
                return True
            if timeout.reached() or back_clicks >= self.TAB1_EXIT_MAX_BACK_CLICKS:
                break
            if back_throttle.reached():
                if self._is_in_sanctuary():
                    self._last_return_page = "page_sanctuary"
                    return False
                if self._is_in_main():
                    self._last_return_page = "page_main"
                    logger.info(
                        "AlchemistTower: reached page_main before BACK click in Tab 1 exit; "
                        "stopping immediately to avoid clicking player avatar"
                    )
                    return False
                if self._appear_button(BACK):
                    self.device.click(BACK)
                else:
                    self.device.click(BACK_FALLBACK_BUTTON)
                back_clicks += 1
                back_throttle.reset()
            self._sleep_if_supported(0.3)
            self.device.screenshot()

        if self.device.image is not None:
            if self._is_in_sanctuary():
                self._last_return_page = "page_sanctuary"
                return False
            if self._is_in_main():
                self._last_return_page = "page_main"
                return False
        return _tab1_cards_visible()

    def _poll_equipment_core_counter(self) -> tuple[int, int] | None:
        """Bounded short poll waiting for Tab 1 craft popup / equipment core stock OCR."""
        timeout = Timer(self.CORE_STOCK_WAIT_TIMEOUT_SECONDS, count=0).start()
        popup_text_polls = 0
        for poll_idx in range(self.CORE_STOCK_WAIT_MAX_POLLS):
            if poll_idx > 0:
                if timeout.reached():
                    break
                self._sleep_if_supported(self.CORE_STOCK_WAIT_POLL_INTERVAL_SECONDS)
            self.device.screenshot()
            stock_items = self._ocr_area_items(POPUP_TEXT_AREA, "AlchemistCoreStockCheck")
            core_counter = parse_equipment_core_counter(stock_items)
            if core_counter is not None:
                return core_counter
            if (
                self._appear_button(POPUP_CONFIRM) or self._appear_button(POPUP_CANCEL)
            ) and stock_items:
                popup_text_polls += 1
                if popup_text_polls >= 2:
                    return None
        return None

    def _scroll_tab1_core_grid_down(self) -> None:
        x1, y1, x2, y2 = TAB1_CORE_GRID_AREA
        mid_x = (x1 + x2) // 2
        self.device.swipe((mid_x, y2 - 40), (mid_x, y1 + 40), duration=(0.3, 0.4))
        self._sleep_if_supported(0.4)
        self.device.screenshot()

    def _run_weekly_charms(self, *, now: datetime | None = None) -> tuple[bool, bool]:
        """Run Tab 1 weekly charm crafting via the multi-set equipment-core selection page.

        Supports:
        - Dynamic ``weekly_charm_order`` from valid ``alchemist_demand.json`` (both cards
          still craft to ``0/4``).
        - Fail-Closed protected equipment-core badge filtering (union of config
          ``ProtectedCoreSets`` and valid demand plan ``protected_core_sets``), with
          bounded downward scrolling up to ``TAB1_CORE_GRID_MAX_SCROLLS`` (2).

        Returns:
            ``(ok, completed_week)`` where ``completed_week=True`` strictly when both
            charm cards are verified at ``0/4`` on live OCR after returning to Tab 1.
        """
        floor = _config_int_nonneg(
            self.config,
            "AlchemistTower_EquipmentCoreFloor",
            "SanctuaryDaily.AlchemistTower.EquipmentCoreFloor",
            default=0,
        )
        demand_plan_path = _config_str(
            self.config,
            "AlchemistTower_DemandPlanPath",
            "SanctuaryDaily.AlchemistTower.DemandPlanPath",
            default=DEFAULT_DEMAND_PLAN_PATH,
        )
        cfg_protected_raw = _config_str(
            self.config,
            "AlchemistTower_ProtectedCoreSets",
            "SanctuaryDaily.AlchemistTower.ProtectedCoreSets",
            default=DEFAULT_PROTECTED_CORE_SETS,
        )
        cfg_protected_sets, invalid_protected_tokens = parse_protected_core_sets(
            cfg_protected_raw
        )
        if invalid_protected_tokens:
            logger.warning(
                "AlchemistTower: invalid ProtectedCoreSets token(s) "
                f"({sorted(invalid_protected_tokens)!r}); aborting weekly charms fail-closed "
                "with zero clicks"
            )
            return False, False

        demand_plan: AlchemistDemandPlan | None = None
        if demand_plan_path:
            demand_plan, plan_reason = load_alchemist_demand_plan(demand_plan_path, now=now)
            if demand_plan is None:
                logger.info(
                    f"AlchemistTower: Tab 1 demand plan unavailable "
                    f"(path={demand_plan_path!r}, reason={plan_reason}); "
                    "using default weekly charm order and config ProtectedCoreSets"
                )

        default_order: tuple[str, ...] = ("equipment_charm", "accessory_charm")
        if demand_plan is not None:
            ordered = list(demand_plan.weekly_charm_order)
            for fallback_kind in default_order:
                if fallback_kind not in ordered:
                    ordered.append(fallback_kind)
            charm_order = tuple(ordered)
        else:
            charm_order = default_order

        effective_protected_sets: frozenset[str] = cfg_protected_sets | (
            frozenset(demand_plan.protected_core_sets)
            if demand_plan is not None
            else frozenset()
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

            target_card: WeeklyCharmCard | None = None
            for kind in charm_order:
                candidate_card = cards[kind]
                if candidate_card.status == "craftable":
                    target_card = candidate_card
                    break
            if (
                target_card is None
                or target_card.craft_button_area is None
                or target_card.remain is None
            ):
                return False, False
            prev_remain = target_card.remain

            logger.info(
                f"AlchemistTower: opening core selection for {target_card.kind} "
                f"({target_card.remain}/{target_card.total})"
            )
            if not self._safe_click(
                target_card.craft_button_area,
                f"AlchemistWeeklyCraft_{target_card.kind}",
                label_text="炼制",
            ):
                return False, False
            steps += 1

            core_page_ocr = self._poll_tab1_core_select_page()
            if core_page_ocr is None:
                logger.warning(
                    "AlchemistTower: failed to confirm Tab 1 equipment-core selection page; "
                    "aborting fail-closed without clicking craft"
                )
                if self._appear_button(POPUP_CANCEL) or self._appear_button(POPUP_CONFIRM):
                    self._cancel_popup_or_raise(reason="unexpected_popup_instead_of_core_page")
                return False, False

            needed_counter = parse_tab1_core_needed_counter(core_page_ocr)
            if needed_counter is None:
                logger.warning(
                    "AlchemistTower: unable to read Tab 1 所需材料 counter on core selection page; "
                    "exiting fail-closed"
                )
                self._exit_tab1_core_select_page()
                return False, False
            _, needed_max = needed_counter

            sel_status = "no_cells"
            sel_box: tuple[int, int, int, int] | None = None
            sel_stock = 0
            sel_badge = "UNCHECKED"
            register_max_checked = self._is_register_max_checked()

            for scroll_idx in range(self.TAB1_CORE_GRID_MAX_SCROLLS + 1):
                cells = parse_tab1_core_stock_cells(core_page_ocr)
                cell_badges: dict[tuple[int, int, int, int], str] | None = None
                if effective_protected_sets:
                    cell_badges = {}
                    for stock_val, box in cells:
                        badge_name, badge_score, badge_margin = identify_core_cell_badge(
                            self.device.image, box
                        )
                        cell_badges[box] = badge_name
                        if badge_name in effective_protected_sets or badge_name == "UNKNOWN":
                            logger.info(
                                f"AlchemistTower: skipping core cell stock={stock_val} "
                                f"badge={badge_name} (score={badge_score:.3f}, margin={badge_margin:.3f})"
                            )

                register_max_checked = self._is_register_max_checked()
                sel_status, sel_box, sel_stock = select_safe_core_cell(
                    cells,
                    needed_max=needed_max,
                    floor=floor,
                    register_max_checked=register_max_checked,
                    unit_cost=TAB1_CORE_COST_PER_CHARM,
                    protected_sets=effective_protected_sets,
                    cell_badges=cell_badges,
                )
                if sel_status == "ok" and sel_box is not None:
                    if cell_badges is not None:
                        sel_badge = cell_badges.get(sel_box, "UNKNOWN")
                    break

                if (
                    effective_protected_sets
                    and scroll_idx < self.TAB1_CORE_GRID_MAX_SCROLLS
                    and sel_status
                    in (
                        "all_protected_or_unknown",
                        "insufficient_stock",
                        "floor_protected_register_max",
                    )
                ):
                    logger.info(
                        f"AlchemistTower: no safe unprotected core cell on scroll {scroll_idx} "
                        f"(reason={sel_status}); scrolling core grid down "
                        f"({scroll_idx + 1}/{self.TAB1_CORE_GRID_MAX_SCROLLS})"
                    )
                    self._scroll_tab1_core_grid_down()
                    if self._appear_button(POPUP_CANCEL) or self._appear_button(POPUP_CONFIRM):
                        self._cancel_popup_or_raise(
                            reason="unexpected_popup_scrolling_tab1_core_grid"
                        )
                        return False, False
                    core_page_ocr = self._ocr_area_items(
                        FULL_SCREEN_OCR_AREA, "AlchemistTab1CorePageScroll"
                    )
                    if not is_tab1_core_select_page(core_page_ocr):
                        logger.warning(
                            "AlchemistTower: left Tab 1 core selection page after scroll; "
                            "aborting fail-closed"
                        )
                        self._exit_tab1_core_select_page()
                        return False, False
                    continue
                break

            if sel_status != "ok" or sel_box is None:
                logger.info(
                    f"AlchemistTower: equipment core selection stopped safely "
                    f"(reason={sel_status}, max_stock={sel_stock}, needed_max={needed_max}, "
                    f"floor={floor}, register_max_checked={register_max_checked}, "
                    f"protected_sets={sorted(effective_protected_sets)}); "
                    "returning to Tab 1 without locking week"
                )
                self._exit_tab1_core_select_page()
                return True, False

            if effective_protected_sets:
                logger.info(
                    f"AlchemistTower: selected unprotected core cell badge={sel_badge} "
                    f"stock={sel_stock} box={sel_box}"
                )

            if not self._safe_click(sel_box, f"AlchemistCoreCell_{sel_stock}"):
                self._exit_tab1_core_select_page()
                return False, False
            self._sleep_if_supported(0.4)
            self.device.screenshot()

            if self._appear_button(POPUP_CANCEL) or self._appear_button(POPUP_CONFIRM):
                self._cancel_popup_or_raise(reason="unexpected_popup_after_core_cell_click")
                return False, False

            after_select_ocr = self._ocr_area_items(
                FULL_SCREEN_OCR_AREA, "AlchemistTab1CoreSelected"
            )
            needed_after = parse_tab1_core_needed_counter(after_select_ocr)
            craft_btn = parse_tab1_craft_times_button(after_select_ocr)
            if (
                needed_after is None
                or needed_after[0] < TAB1_CORE_COST_PER_CHARM
                or craft_btn is None
                or craft_btn[0] < 1
            ):
                logger.warning(
                    f"AlchemistTower: post-selection verification failed "
                    f"(needed={needed_after}, craft_btn={craft_btn}); aborting fail-closed"
                )
                self._exit_tab1_core_select_page()
                return False, False

            committed_cores = needed_after[0]
            craft_times, craft_btn_area = craft_btn
            effective_committed_cores = max(
                committed_cores, craft_times * TAB1_CORE_COST_PER_CHARM
            )
            if sel_stock - effective_committed_cores < floor:
                logger.warning(
                    f"AlchemistTower: committed core count would breach floor "
                    f"(stock={sel_stock}, committed={committed_cores}, "
                    f"craft_times={craft_times}, effective={effective_committed_cores}, "
                    f"floor={floor}); aborting without clicking craft"
                )
                self._exit_tab1_core_select_page()
                return True, False

            logger.info(
                f"AlchemistTower: crafting {target_card.kind} x{craft_times} "
                f"(cores={committed_cores}/{needed_after[1]}, stock={sel_stock}, floor={floor})"
            )
            if not self._safe_click(
                craft_btn_area,
                f"AlchemistTab1CoreCraft_{target_card.kind}",
                label_text=f"炼制{craft_times}次",
            ):
                self._exit_tab1_core_select_page()
                return False, False
            self._sleep_if_supported(0.4)
            self.device.screenshot()

            required_groups, forbidden_kws = build_weekly_charm_confirm_rules(target_card.kind)

            def _weekly_direct_complete(
                _kind: str = target_card.kind, _prev_remain: int = prev_remain
            ) -> bool:
                popup_items = _filter_popup_overlay_items(
                    _items_in_area(
                        self._ocr_area_items(POPUP_TEXT_AREA, "AlchemistTab1PostCraftPopup"),
                        POPUP_TEXT_AREA,
                    )
                )
                popup_joined = " ".join(t for t, _ in popup_items)
                if (
                    contains_forbidden_alchemist_spend_text(popup_joined)
                    or FORBIDDEN_EQUIPMENT_CONSUME_RE.search(popup_joined)
                ):
                    return False
                popup_norm = normalize_alchemist_text(popup_joined)
                if any(kw in popup_norm for kw in _REWARD_RESULT_KEYWORDS):
                    return True
                card_items = _items_in_area(
                    self._ocr_area_items(TAB1_CARDS_AREA, "AlchemistTab1PostCraftCards"),
                    TAB1_CARDS_AREA,
                )
                updated_cards = parse_weekly_charm_cards(card_items)
                updated = updated_cards[_kind]
                return (
                    updated.remain is not None
                    and updated.total is not None
                    and updated.remain < _prev_remain
                )

            if not self._confirm_or_complete_craft(
                required_keyword_groups=required_groups,
                forbidden_extra_keywords=forbidden_kws,
                direct_complete_check=_weekly_direct_complete,
                allow_concise_craft_prompt=True,
                expected_craft_times=craft_times,
                allow_unsized_concise_prompt=False,
            ):
                self._exit_tab1_core_select_page()
                return False, False

            # Ensure we are back on Tab 1 dual-card screen before re-verifying quotas.
            if not self._exit_tab1_core_select_page():
                logger.warning(
                    "AlchemistTower: unable to confirm return to Tab 1 card screen after craft"
                )
                return False, False

        logger.warning("AlchemistTower: weekly charm craft loop reached step limit")
        return False, False

    def _scroll_gem_set_grid_down(self) -> None:
        x1, y1, x2, y2 = TAB2_SET_GRID_AREA
        mid_x = (x1 + x2) // 2
        self.device.swipe((mid_x, y2 - 20), (mid_x, y1 + 20), duration=(0.3, 0.4))
        self._sleep_if_supported(0.4)
        self.device.screenshot()

    def _scroll_gem_set_grid_up(self) -> None:
        x1, y1, x2, y2 = TAB2_SET_GRID_AREA
        mid_x = (x1 + x2) // 2
        self.device.swipe((mid_x, y1 + 20), (mid_x, y2 - 20), duration=(0.3, 0.4))
        self._sleep_if_supported(0.4)
        self.device.screenshot()

    def _guard_tab2_no_popup_or_overlay(self, *, reason: str) -> bool:
        """Fail-closed guard before/after Tab 2 grid scrolls or set selection clicks.

        Cancels unexpected ``POPUP_CANCEL``/``POPUP_CONFIRM`` and returns ``False``;
        dismisses ``TOUCH_TO_CLOSE`` safely or returns ``False`` if it cannot be closed.
        """
        if self.device.image is None:
            self.device.screenshot()
        if self._appear_button(POPUP_CANCEL) or self._appear_button(POPUP_CONFIRM):
            self._cancel_popup_or_raise(reason=reason)
            return False
        if self._appear_button(TOUCH_TO_CLOSE):
            if not self._dismiss_safe_reward_overlay():
                return False
            if self._appear_button(POPUP_CANCEL) or self._appear_button(POPUP_CONFIRM):
                self._cancel_popup_or_raise(reason=reason)
                return False
        return True

    def _wait_monthly_gem_post_craft_settle(
        self,
        *,
        prev_quota: int,
        prev_powder: int,
    ) -> tuple[bool, list[tuple[str, tuple[int, int, int, int]]] | None]:
        """Wait for Tab 2 post-craft animation to settle so quota/powder reflect the deduction.

        Prevents clicking ``AlchemistGemCraftButton`` a second time while the previous
        craft animation is still finishing.

        Returns:
            ``(True, ocr_items)`` on settled deduction or clean timeout;
            ``(False, None)`` fail-closed on unexpected popup cancellation or
            undismissable/forbidden ``TOUCH_TO_CLOSE`` overlay.
        """
        timeout = Timer(self.TAB2_POST_CRAFT_SETTLE_TIMEOUT_SECONDS, count=0).start()
        last_ocr: list[tuple[str, tuple[int, int, int, int]]] | None = None
        for poll_idx in range(self.TAB2_POST_CRAFT_SETTLE_MAX_POLLS):
            if poll_idx > 0:
                if timeout.reached():
                    break
                self._sleep_if_supported(self.TAB2_POST_CRAFT_SETTLE_INTERVAL_SECONDS)
                self.device.screenshot()
            elif self.device.image is None:
                self.device.screenshot()

            if self._appear_button(POPUP_CANCEL) or self._appear_button(POPUP_CONFIRM):
                self._cancel_popup_or_raise(reason="unexpected_popup_during_tab2_settle")
                return False, None
            if self._appear_button(TOUCH_TO_CLOSE):
                if not self._dismiss_safe_reward_overlay():
                    return False, None
                continue

            screen_ocr = self._ocr_area_items(FULL_SCREEN_OCR_AREA, "AlchemistTab2Settle")
            last_ocr = screen_ocr
            quota = self._read_monthly_gem_quota_with_fallback(
                screen_ocr, "AlchemistTab2SettleQuotaCrop"
            )
            mat = parse_monthly_gem_material_counter(screen_ocr)
            if (quota is not None and quota[0] < prev_quota) or (
                mat is not None and mat[0] < prev_powder
            ):
                return True, screen_ocr
        return True, last_ocr

    def _read_monthly_gem_quota_with_fallback(
        self,
        full_ocr: Sequence[tuple[str, tuple[int, int, int, int]]],
        crop_ocr_name: str,
    ) -> tuple[int, int] | None:
        """Parse monthly gem quota from full OCR, falling back to cropped button OCR."""
        quota = parse_monthly_gem_set_quota(full_ocr)
        if quota is not None:
            return quota
        crop_items = _items_in_area(
            self._ocr_area_items(TAB2_QUOTA_BUTTON_AREA, crop_ocr_name),
            TAB2_QUOTA_BUTTON_AREA,
        )
        return parse_monthly_gem_set_quota(crop_items)

    def _switch_to_tab2(self) -> list[tuple[str, tuple[int, int, int, int]]] | None:
        """Click Tab 2 (炼制转换石) and verify via OCR with up to 3 attempts."""
        max_attempts = max(1, int(self.TAB2_SWITCH_MAX_ATTEMPTS))
        wait_seconds = max(0.8, float(self.TAB2_SWITCH_WAIT_SECONDS))
        last_texts: list[str] = []

        for attempt in range(1, max_attempts + 1):
            if self.device.image is not None and (
                self._appear_button(POPUP_CANCEL) or self._appear_button(POPUP_CONFIRM)
            ):
                self._cancel_popup_or_raise(reason="unexpected_popup_switching_tab2")
                return None

            if not self._safe_click(TAB_GEM_BUTTON.area, TAB_GEM_BUTTON.name):
                return None
            self._sleep_if_supported(wait_seconds)
            self.device.screenshot()

            if self._appear_button(POPUP_CANCEL) or self._appear_button(POPUP_CONFIRM):
                self._cancel_popup_or_raise(reason="unexpected_popup_switching_tab2")
                return None

            ocr_items = self._ocr_area_items(FULL_SCREEN_OCR_AREA, "AlchemistTab2Init")
            if is_tab2_gem_page(ocr_items):
                if attempt > 1:
                    logger.info(
                        f"AlchemistTower: confirmed Tab 2 switch on attempt "
                        f"{attempt}/{max_attempts}"
                    )
                return ocr_items

            last_texts = [text for text, _ in ocr_items[:6]]
            still_tab1 = any(
                normalize_alchemist_text(kw)
                in normalize_alchemist_text("".join(text for text, _ in ocr_items))
                for kw in TAB1_EXCLUSIVE_KEYWORDS
            )
            logger.warning(
                f"AlchemistTower: Tab 2 switch not confirmed "
                f"(attempt {attempt}/{max_attempts}, still_tab1={still_tab1}, "
                f"sample={last_texts!r})"
            )

        logger.warning(
            f"AlchemistTower: failed to switch to Tab 2 after {max_attempts} attempts "
            f"(last_sample={last_texts!r}); abort fail-closed"
        )
        return None

    def _run_monthly_gems(self, *, now: datetime | None = None) -> tuple[bool, bool]:
        """Run Tab 2 monthly conversion gem crafting with strict whitelist & zero extraction.

        Dispatches to ``demand_plan`` queue mode when ``MonthlyGemSelectionMode == "demand_plan"``,
        or preserves the original ``fixed`` mode behavior.
        """
        mode = get_monthly_gem_selection_mode(self.config)
        if mode == "demand_plan":
            return self._run_monthly_gems_demand_plan(now=now)
        if mode != "fixed":
            logger.warning(
                f"AlchemistTower: unsupported MonthlyGemSelectionMode={mode!r}; abort fail-closed"
            )
            return False, False
        return self._run_monthly_gems_fixed()

    def _run_monthly_gems_fixed(self) -> tuple[bool, bool]:
        """Run Tab 2 monthly conversion gem crafting in fixed set+stat mode.

        Live flow (06c -> 06e -> 06f):
        1. Click target set icon -> verify no popup/extract entered.
        2. Click target stat row -> verify no popup/extract entered.
        3. Verify center full title matches BOTH set AND stat (e.g. ``上级速度转换石【速度套装】``),
           verify remaining monthly quota ``N/2`` (``N >= 1``) and powder ``>= required + floor``.
        4. Click craft button and complete via strict confirm/direct-result handling.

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

        # Switch to Tab 2 (炼制转换石) with OCR confirmation & retry.
        initial_ocr = self._switch_to_tab2()
        if initial_ocr is None:
            return False, False

        # Pre-check gem powder stock before touching set/stat controls.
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

        # Step 1: Click target set icon and verify no unexpected popup/extract opened.
        if not self._safe_click(set_area, f"AlchemistGemSet_{target_set}"):
            return False, False
        self._sleep_if_supported(0.4)
        self.device.screenshot()

        steps = 0
        while steps < self.MAX_MONTHLY_CRAFT_STEPS:
            if self._appear_button(POPUP_CANCEL) or self._appear_button(POPUP_CONFIRM):
                self._cancel_popup_or_raise(reason="unexpected_popup_on_monthly_tab")
                return False, False

            pre_stat_ocr = self._ocr_area_items(FULL_SCREEN_OCR_AREA, "AlchemistTab2State")
            pre_quota = self._read_monthly_gem_quota_with_fallback(
                pre_stat_ocr, "AlchemistTab2PreQuotaCrop"
            )
            if pre_quota is not None and pre_quota[0] == 0:
                logger.info(
                    f"AlchemistTower: target set {target_set!r} verified at 0/{pre_quota[1]}"
                )
                return True, True

            # On round 2+, check whether both set & stat stayed selected after the previous
            # craft so we avoid re-clicking the stat row (which could toggle it off). If
            # selection was reset, re-click both set icon and stat row before verifying.
            if steps > 0 and verify_selected_gem_title(pre_stat_ocr, target_set, target_stat):
                screen_ocr = pre_stat_ocr
            else:
                if steps > 0:
                    if not self._safe_click(set_area, f"AlchemistGemSet_{target_set}"):
                        return False, False
                    self._sleep_if_supported(0.4)
                    self.device.screenshot()
                    if self._appear_button(POPUP_CANCEL) or self._appear_button(POPUP_CONFIRM):
                        self._cancel_popup_or_raise(reason="unexpected_popup_after_set_reselect")
                        return False, False
                    pre_stat_ocr = self._ocr_area_items(
                        FULL_SCREEN_OCR_AREA, "AlchemistTab2State"
                    )
                    re_quota = self._read_monthly_gem_quota_with_fallback(
                        pre_stat_ocr, "AlchemistTab2PreQuotaCrop"
                    )
                    if re_quota is not None and re_quota[0] == 0:
                        logger.info(
                            f"AlchemistTower: target set {target_set!r} verified at 0/{re_quota[1]}"
                        )
                        return True, True

                # Step 2: Locate and click target stat row before reading full center title.
                stat_hit = find_monthly_gem_stat_button(pre_stat_ocr, target_stat)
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
                self._sleep_if_supported(0.4)
                self.device.screenshot()

                if self._appear_button(POPUP_CANCEL) or self._appear_button(POPUP_CONFIRM):
                    self._cancel_popup_or_raise(reason="unexpected_popup_after_stat_click")
                    return False, False

                # Step 3: Verify center full title matches BOTH set AND stat, plus quota & powder.
                screen_ocr = self._ocr_area_items(FULL_SCREEN_OCR_AREA, "AlchemistTab2Selected")
                if not verify_selected_gem_title(screen_ocr, target_set, target_stat):
                    logger.warning(
                        f"AlchemistTower: center title OCR failed dual verification for "
                        f"set={target_set!r}, stat={target_stat!r}; aborting fail-closed without clicking craft"
                    )
                    return False, False

            quota = self._read_monthly_gem_quota_with_fallback(
                screen_ocr, "AlchemistTab2QuotaCrop"
            )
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

            required_groups, forbidden_kws = build_monthly_gem_confirm_rules(target_set)

            def _monthly_direct_complete(_prev_quota: int = remain_quota) -> bool:
                popup_items = _filter_popup_overlay_items(
                    _items_in_area(
                        self._ocr_area_items(POPUP_TEXT_AREA, "AlchemistTab2PostCraftPopup"),
                        POPUP_TEXT_AREA,
                    )
                )
                popup_joined = " ".join(t for t, _ in popup_items)
                if (
                    contains_forbidden_alchemist_spend_text(popup_joined)
                    or FORBIDDEN_EQUIPMENT_CONSUME_RE.search(popup_joined)
                ):
                    return False
                popup_norm = normalize_alchemist_text(popup_joined)
                if any(kw in popup_norm for kw in _REWARD_RESULT_KEYWORDS):
                    return True
                quota_items = _items_in_area(
                    self._ocr_area_items(TAB2_QUOTA_BUTTON_AREA, "AlchemistTab2PostCraftQuota"),
                    TAB2_QUOTA_BUTTON_AREA,
                )
                updated_quota = parse_monthly_gem_set_quota(quota_items)
                return updated_quota is not None and updated_quota[0] < _prev_quota

            if not self._confirm_or_complete_craft(
                required_keyword_groups=required_groups,
                forbidden_extra_keywords=forbidden_kws,
                direct_complete_check=_monthly_direct_complete,
                allow_concise_craft_prompt=True,
                expected_craft_times=1,
                allow_unsized_concise_prompt=True,
            ):
                return False, False

            settle_ok, _ = self._wait_monthly_gem_post_craft_settle(
                prev_quota=remain_quota,
                prev_powder=cur_powder,
            )
            if not settle_ok:
                return False, False

        logger.warning("AlchemistTower: monthly gem craft loop reached step limit")
        return False, False

    def _run_monthly_gems_demand_plan(
        self, *, now: datetime | None = None
    ) -> tuple[bool, bool]:
        """Run Tab 2 monthly conversion gem crafting driven by ``alchemist_demand.json``.

        Fail-Closed rules:
        - Missing, corrupted, expired, future-dated, or invalid plan aborts immediately
          and NEVER falls back to hardcoded ``Speed+Speed``.
        - Iterates at most ``MAX_DEMAND_CANDIDATES`` (10) queue entries, resetting the
          Tab 2 set-grid scroll state cleanly whenever switching between top/bottom rows.
        - Skips candidates at ``0/2`` monthly quota and stops safely whenever powder drops
          below ``84 + floor``.

        Returns:
            ``(ok, checked_today)`` where ``checked_today=True`` persists
            ``MonthlyGemLastChecked`` AFTER verified safe return to ``page_sanctuary``.
        """
        demand_plan_path = _config_str(
            self.config,
            "AlchemistTower_DemandPlanPath",
            "SanctuaryDaily.AlchemistTower.DemandPlanPath",
            default=DEFAULT_DEMAND_PLAN_PATH,
        )
        floor = _config_int_nonneg(
            self.config,
            "AlchemistTower_GemPowderFloor",
            "SanctuaryDaily.AlchemistTower.GemPowderFloor",
            default=0,
        )

        plan, plan_reason = load_alchemist_demand_plan(demand_plan_path, now=now)
        if plan is None:
            logger.warning(
                f"AlchemistTower: demand_plan mode aborted fail-closed "
                f"(path={demand_plan_path!r}, reason={plan_reason}); "
                "refusing fallback to fixed Speed+Speed"
            )
            return False, False

        initial_ocr = self._switch_to_tab2()
        if initial_ocr is None:
            return False, False

        mat_counter = parse_monthly_gem_material_counter(initial_ocr)
        if mat_counter is None:
            logger.warning("AlchemistTower: unable to read gem powder counter; abort fail-closed")
            return False, False
        cur_powder, req_powder = mat_counter
        if not has_enough_material(cur_powder, req_powder, floor):
            logger.info(
                f"AlchemistTower: gem powder insufficient in demand_plan mode "
                f"(stock={cur_powder}, required={req_powder}, floor={floor}); "
                "stopping cleanly and marking daily check"
            )
            return True, True

        grid_scroll_level = 0
        exhausted_sets: set[str] = set()
        checked_candidates = 0

        for cand in plan.monthly_gem_queue:
            target_set = cand.set_key
            target_stat = cand.stat_key
            if target_set in exhausted_sets:
                logger.info(
                    f"AlchemistTower: skipping demand candidate set={target_set!r} "
                    f"stat={target_stat!r} (set already observed at 0/2)"
                )
                continue
            if checked_candidates >= self.MAX_DEMAND_CANDIDATES:
                break
            checked_candidates += 1

            if not has_enough_material(cur_powder, TAB2_GEM_POWDER_REQUIRED, floor):
                logger.info(
                    f"AlchemistTower: gem powder below threshold before candidate #{checked_candidates} "
                    f"(stock={cur_powder}, required={TAB2_GEM_POWDER_REQUIRED}, floor={floor}); "
                    "stopping cleanly"
                )
                return True, True

            set_spec = get_gem_set_click_spec(target_set)
            if set_spec is None:
                logger.warning(
                    f"AlchemistTower: missing safe set grid spec for demand candidate "
                    f"{target_set!r}; abort fail-closed"
                )
                return False, False

            target_scroll, set_area = set_spec
            while grid_scroll_level < target_scroll:
                if not self._guard_tab2_no_popup_or_overlay(
                    reason="unexpected_popup_before_tab2_scroll"
                ):
                    return False, False
                self._scroll_gem_set_grid_down()
                grid_scroll_level += 1
                if not self._guard_tab2_no_popup_or_overlay(
                    reason="unexpected_popup_after_tab2_scroll"
                ):
                    return False, False
            while grid_scroll_level > target_scroll:
                if not self._guard_tab2_no_popup_or_overlay(
                    reason="unexpected_popup_before_tab2_scroll"
                ):
                    return False, False
                self._scroll_gem_set_grid_up()
                grid_scroll_level -= 1
                if not self._guard_tab2_no_popup_or_overlay(
                    reason="unexpected_popup_after_tab2_scroll"
                ):
                    return False, False

            if not self._guard_tab2_no_popup_or_overlay(
                reason="unexpected_popup_before_tab2_set_click"
            ):
                return False, False

            logger.info(
                f"AlchemistTower: demand candidate #{checked_candidates}/{self.MAX_DEMAND_CANDIDATES} "
                f"set={target_set} stat={target_stat} (raw={cand.raw_stat}, tier={cand.tier})"
            )
            if not self._safe_click(set_area, f"AlchemistGemSet_{target_set}"):
                return False, False
            self._sleep_if_supported(0.4)
            self.device.screenshot()

            cand_steps = 0
            while cand_steps < self.MAX_MONTHLY_CRAFT_STEPS:
                if self._appear_button(POPUP_CANCEL) or self._appear_button(POPUP_CONFIRM):
                    self._cancel_popup_or_raise(reason="unexpected_popup_on_monthly_tab")
                    return False, False

                pre_stat_ocr = self._ocr_area_items(FULL_SCREEN_OCR_AREA, "AlchemistTab2State")
                pre_mat = parse_monthly_gem_material_counter(pre_stat_ocr)
                if pre_mat is not None:
                    cur_powder, req_powder = pre_mat
                    if not has_enough_material(cur_powder, req_powder, floor):
                        logger.info(
                            f"AlchemistTower: gem powder insufficient in demand_plan mode "
                            f"(stock={cur_powder}, required={req_powder}, floor={floor}); "
                            "stopping cleanly"
                        )
                        return True, True

                pre_quota = self._read_monthly_gem_quota_with_fallback(
                    pre_stat_ocr, "AlchemistTab2PreQuotaCrop"
                )
                if pre_quota is not None and pre_quota[0] == 0:
                    exhausted_sets.add(target_set)
                    logger.info(
                        f"AlchemistTower: demand candidate {target_set!r} at "
                        f"0/{pre_quota[1]}; advancing to next candidate"
                    )
                    break

                if cand_steps > 0 and verify_selected_gem_title(
                    pre_stat_ocr, target_set, target_stat
                ):
                    screen_ocr = pre_stat_ocr
                else:
                    if cand_steps > 0:
                        if not self._guard_tab2_no_popup_or_overlay(
                            reason="unexpected_popup_before_set_reselect"
                        ):
                            return False, False
                        if not self._safe_click(set_area, f"AlchemistGemSet_{target_set}"):
                            return False, False
                        self._sleep_if_supported(0.4)
                        self.device.screenshot()
                        if self._appear_button(POPUP_CANCEL) or self._appear_button(POPUP_CONFIRM):
                            self._cancel_popup_or_raise(reason="unexpected_popup_after_set_reselect")
                            return False, False
                        pre_stat_ocr = self._ocr_area_items(
                            FULL_SCREEN_OCR_AREA, "AlchemistTab2State"
                        )
                        re_quota = self._read_monthly_gem_quota_with_fallback(
                            pre_stat_ocr, "AlchemistTab2PreQuotaCrop"
                        )
                        if re_quota is not None and re_quota[0] == 0:
                            exhausted_sets.add(target_set)
                            logger.info(
                                f"AlchemistTower: demand candidate {target_set!r} at "
                                f"0/{re_quota[1]}; advancing to next candidate"
                            )
                            break

                    stat_hit = find_monthly_gem_stat_button(pre_stat_ocr, target_stat)
                    if stat_hit is None:
                        logger.warning(
                            f"AlchemistTower: unable to locate stat button {target_stat!r} "
                            f"for demand candidate {target_set!r}; abort fail-closed"
                        )
                        return False, False

                    stat_label, stat_area = stat_hit
                    if not self._safe_click(
                        stat_area, f"AlchemistGemStat_{target_stat}", label_text=stat_label
                    ):
                        return False, False
                    self._sleep_if_supported(0.4)
                    self.device.screenshot()

                    if self._appear_button(POPUP_CANCEL) or self._appear_button(POPUP_CONFIRM):
                        self._cancel_popup_or_raise(reason="unexpected_popup_after_stat_click")
                        return False, False

                    screen_ocr = self._ocr_area_items(
                        FULL_SCREEN_OCR_AREA, "AlchemistTab2Selected"
                    )
                    if not verify_selected_gem_title(screen_ocr, target_set, target_stat):
                        logger.warning(
                            f"AlchemistTower: center title OCR failed dual verification for "
                            f"demand candidate set={target_set!r}, stat={target_stat!r}; "
                            "aborting fail-closed without clicking craft"
                        )
                        return False, False

                quota = self._read_monthly_gem_quota_with_fallback(
                    screen_ocr, "AlchemistTab2QuotaCrop"
                )
                if quota is None:
                    logger.warning(
                        f"AlchemistTower: unable to read monthly quota for set={target_set!r}; "
                        "abort fail-closed"
                    )
                    return False, False
                remain_quota, total_quota = quota
                if remain_quota == 0:
                    exhausted_sets.add(target_set)
                    logger.info(
                        f"AlchemistTower: demand candidate {target_set!r} at "
                        f"0/{total_quota}; advancing to next candidate"
                    )
                    break

                mat_counter = parse_monthly_gem_material_counter(screen_ocr)
                if mat_counter is None:
                    logger.warning("AlchemistTower: lost gem powder counter; abort fail-closed")
                    return False, False
                cur_powder, req_powder = mat_counter
                if not has_enough_material(cur_powder, req_powder, floor):
                    logger.info(
                        f"AlchemistTower: gem powder insufficient for next craft "
                        f"(stock={cur_powder}, required={req_powder}, floor={floor}); "
                        "stopping cleanly"
                    )
                    return True, True

                logger.info(
                    f"AlchemistTower: crafting demand gem set={target_set}, stat={target_stat} "
                    f"(quota={remain_quota}/{total_quota}, powder={cur_powder}/{req_powder})"
                )
                if not self._safe_click(
                    GEM_CRAFT_BUTTON_AREA, "AlchemistGemCraftButton", label_text="炼制"
                ):
                    return False, False
                cand_steps += 1
                self._sleep_if_supported(0.4)
                self.device.screenshot()

                required_groups, forbidden_kws = build_monthly_gem_confirm_rules(target_set)

                def _monthly_direct_complete(_prev_quota: int = remain_quota) -> bool:
                    popup_items = _filter_popup_overlay_items(
                        _items_in_area(
                            self._ocr_area_items(POPUP_TEXT_AREA, "AlchemistTab2PostCraftPopup"),
                            POPUP_TEXT_AREA,
                        )
                    )
                    popup_joined = " ".join(t for t, _ in popup_items)
                    if (
                        contains_forbidden_alchemist_spend_text(popup_joined)
                        or FORBIDDEN_EQUIPMENT_CONSUME_RE.search(popup_joined)
                    ):
                        return False
                    popup_norm = normalize_alchemist_text(popup_joined)
                    if any(kw in popup_norm for kw in _REWARD_RESULT_KEYWORDS):
                        return True
                    quota_items = _items_in_area(
                        self._ocr_area_items(TAB2_QUOTA_BUTTON_AREA, "AlchemistTab2PostCraftQuota"),
                        TAB2_QUOTA_BUTTON_AREA,
                    )
                    updated_quota = parse_monthly_gem_set_quota(quota_items)
                    return updated_quota is not None and updated_quota[0] < _prev_quota

                if not self._confirm_or_complete_craft(
                    required_keyword_groups=required_groups,
                    forbidden_extra_keywords=forbidden_kws,
                    direct_complete_check=_monthly_direct_complete,
                    allow_concise_craft_prompt=True,
                    expected_craft_times=1,
                    allow_unsized_concise_prompt=True,
                ):
                    return False, False

                settle_ok, settled_ocr = self._wait_monthly_gem_post_craft_settle(
                    prev_quota=remain_quota,
                    prev_powder=cur_powder,
                )
                if not settle_ok:
                    return False, False
                if settled_ocr is not None:
                    settled_mat = parse_monthly_gem_material_counter(settled_ocr)
                    if settled_mat is not None:
                        cur_powder, req_powder = settled_mat
                        if not has_enough_material(cur_powder, req_powder, floor):
                            logger.info(
                                f"AlchemistTower: gem powder insufficient after craft "
                                f"(stock={cur_powder}, required={req_powder}, floor={floor}); "
                                "stopping cleanly"
                            )
                            return True, True
            else:
                logger.warning(
                    f"AlchemistTower: demand candidate {target_set!r} reached step limit; "
                    "abort fail-closed"
                )
                return False, False

        logger.info(
            f"AlchemistTower: demand_plan queue exhausted ({checked_candidates} candidate(s) checked); "
            "marking daily check"
        )
        return True, True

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
        monthly_mode = get_monthly_gem_selection_mode(self.config)
        need_weekly = is_weekly_charm_enabled(self.config) and not is_weekly_charm_done_this_week(
            self.config, now=now
        )
        if monthly_mode == "demand_plan":
            need_monthly = is_monthly_gem_enabled(self.config) and not is_monthly_gem_checked_today(
                self.config, now=now
            )
        else:
            need_monthly = is_monthly_gem_enabled(self.config) and not is_monthly_gem_done_this_month(
                self.config, now=now
            )
        if not need_weekly and not need_monthly:
            logger.info("AlchemistTower: disabled or already completed for current period, skip")
            return True

        self._may_have_entered_tower = False
        returned_to_sanctuary = False
        raised_takeover = False
        weekly_completed = False
        monthly_completed = False
        overall_ok = True

        try:
            if not already_in_sanctuary and self.device.image is None:
                self.device.screenshot()
            if not self._enter_alchemist_tower():
                return False
            self._may_have_entered_tower = True

            if need_weekly:
                w_ok, w_done = self._run_weekly_charms(now=now)
                overall_ok = overall_ok and w_ok
                weekly_completed = w_done
                if not w_ok:
                    logger.warning(
                        "AlchemistTower: weekly charm routine aborted abnormally; "
                        "skipping monthly gem routine and returning safely to page_sanctuary"
                    )
                    need_monthly = False

            if need_monthly and need_weekly:
                if self.device.image is None:
                    self.device.screenshot()
                if self._appear_button(POPUP_CANCEL) or self._appear_button(POPUP_CONFIRM):
                    self._cancel_popup_or_raise(reason="popup_before_monthly_tab")
                    overall_ok = False
                    need_monthly = False
                elif not self._is_in_alchemist_tower():
                    logger.warning(
                        "AlchemistTower: not confirmed inside Alchemist's Steeple before "
                        "monthly tab switch; skipping monthly routine fail-closed"
                    )
                    overall_ok = False
                    need_monthly = False

            if need_monthly:
                m_ok, m_done = self._run_monthly_gems(now=now)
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
                if monthly_mode == "demand_plan":
                    mark_monthly_gem_checked(self.config, now=now)
                else:
                    mark_monthly_gem_done(self.config, now=now)

            return overall_ok
        except RequestHumanTakeover:
            raised_takeover = True
            raise
        finally:
            if not returned_to_sanctuary and not raised_takeover:
                need_return = self._may_have_entered_tower or (
                    self.device.image is not None and not self._is_in_sanctuary()
                )
                if need_return and not self._return_to_sanctuary():
                    message = (
                        "AlchemistTower: failed to return to page_sanctuary before exit; "
                        "human takeover required."
                    )
                    logger.critical(message)
                    raise RequestHumanTakeover(message)

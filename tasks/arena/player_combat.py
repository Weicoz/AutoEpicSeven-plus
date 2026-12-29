"""Zero-skystone regular Arena player-opponent flag clearing (PR-4).

Hard safety invariants:
- Strictly opt-in (`Arena.Arena.PlayerCombat is True`, default False).
- Strictly zero Skystone spending: never calls `handle_popup_confirm()`, never buys
  flags, never performs paid list refreshes (hard-locked to free refreshes only).
- Supports `easy_only` (prefer solo/duo or clearly weaker defenses; return None on
  full high-point teams to trigger free refresh check instead of feeding points)
  and `any` strategies.
- Stops immediately on consecutive loss limit (default 2), max battles limit,
  0 free flags, or any spending/flag-refill popup.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

import cv2
import numpy as np

from module.base.button import ClickButton
from module.base.timer import Timer
from module.exception import RequestHumanTakeover
from module.logger import logger
from module.ocr.ocr import Ocr
from tasks.arena.assets.assets_arena import (
    AUTO_BATTLE_RESULT_CONFIRM,
    AUTO_FIGHT,
    AUTO_FIGHT_EXIST,
    BATTLE_START,
    CHALLENGE,
    NPC_OPPONENT,
    OPPONENT,
)
from tasks.arena.unequipped_popup import (
    contains_forbidden_spending_text,
    find_cancel_button_area,
)
from tasks.base.assets.assets_base_page import BACK
from tasks.base.assets.assets_base_popup import (
    POPUP_CANCEL,
    POPUP_CONFIRM,
    TOUCH_TO_CLOSE,
)

# 1280x720 verified layout from live capture `08b_arena_player.png`
PLAYER_OPPONENT_TAB_BUTTON = ClickButton(
    (1030, 88, 1230, 148), name="ARENA_PLAYER_OPPONENT_TAB"
)
PLAYER_LIST_HEADER_AREA = (325, 92, 500, 136)
PLAYER_REFRESH_AREA = (795, 96, 978, 138)
PLAYER_REFRESH_BUTTON = ClickButton(PLAYER_REFRESH_AREA, name="ARENA_PLAYER_REFRESH")
PLAYER_OWN_POINTS_AREA = (70, 328, 200, 362)
PLAYER_RESULT_BANNER_AREA = (360, 70, 920, 320)

# 3 opponent cards on the regular player list page.
# Click area targets the left text column to avoid opening hero inspection/magnifying glass.
PLAYER_ROW_LAYOUTS: tuple[dict[str, tuple[int, int, int, int] | tuple[int, int]], ...] = (
    {
        "row_area": (300, 180, 955, 285),
        "info_area": (385, 192, 560, 282),
        "click_area": (395, 200, 545, 272),
        "slot_y": (185, 265),
    },
    {
        "row_area": (300, 305, 955, 410),
        "info_area": (385, 320, 560, 410),
        "click_area": (395, 328, 545, 400),
        "slot_y": (313, 393),
    },
    {
        "row_area": (300, 430, 955, 535),
        "info_area": (385, 448, 560, 538),
        "click_area": (395, 456, 545, 528),
        "slot_y": (441, 521),
    },
)

PLAYER_DEFENSE_SLOT_XS: tuple[tuple[int, int], ...] = (
    (570, 650),
    (655, 735),
    (740, 820),
    (825, 905),
)

# Verified against `08b_arena_player.png`:
#   occupied hero slot: mean_v 138-158, std_v 68-83, bright 0.37-0.57, edge 0.25-0.29
#   empty slot:         mean_v 36-50,   std_v 1.6-10, bright 0.00,      edge 0.000-0.004
DEFENSE_SLOT_MIN_MEAN_V = 85.0
DEFENSE_SLOT_MIN_STD_V = 28.0
DEFENSE_SLOT_MIN_BRIGHT_RATIO = 0.10
DEFENSE_SLOT_MIN_EDGE_RATIO = 0.06
DEFENSE_SLOT_BRIGHT_THRESHOLD = 120

EASY_ONLY_LOW_POINTS_MARGIN = 150
PLAYER_COMBAT_MAX_FREE_REFRESHES = 2

_FREE_REFRESH_EXACT_TOKENS = frozenset({"免费", "免費", "free"})
_FREE_REFRESH_FORBIDDEN_CN = (
    "金币",
    "金幣",
    "分",
    "秒",
    "时",
    "時",
    "小时",
    "小時",
    "刷新",
    "付费",
    "付費",
)
_FREE_REFRESH_FORBIDDEN_EN = (
    "gold",
    "coin",
    "min",
    "sec",
    "hr",
    "hour",
    "cost",
    "pay",
    "paid",
)
_DIGIT_RE = re.compile(r"[0-9０-９]")
_POINTS_RE = re.compile(r"(?:积分|積分|pts?|points?)?\s*([0-9][0-9,\s]{1,8})", re.IGNORECASE)
_CLEAN_REFRESH_RE = re.compile(r"[\s·•\-_~`'\".,!！?？()（）\[\]【】]+")

_DEFEATED_KEYWORDS = (
    "已战胜",
    "已戰勝",
    "已击败",
    "已擊敗",
    "已完成",
    "defeated",
    "victory",
)
_RESULT_LOSS_KEYWORDS = (
    "失败",
    "失敗",
    "战败",
    "戰敗",
    "defeat",
    "lose",
    "lost",
)
_RESULT_WIN_KEYWORDS = (
    "胜利",
    "勝利",
    "战胜",
    "戰勝",
    "victory",
    "win",
)
_PLAYER_LIST_HEADER_KEYWORDS = (
    "交战对手",
    "交戰對手",
    "opponent",
)


@dataclass(frozen=True)
class PlayerOpponentCandidate:
    row_index: int
    name: str
    points: int | None
    hero_count: int
    defeated: bool = False


def normalize_player_combat_strategy(raw: object) -> str:
    if isinstance(raw, str):
        value = raw.strip().lower()
        if value in {"easy_only", "any"}:
            return value
    return "easy_only"


def clamp_player_combat_int(
    raw: object,
    *,
    default: int,
    minimum: int,
    maximum: int,
) -> int:
    if isinstance(raw, bool):
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, value))


def parse_arena_points(text: str) -> int | None:
    """Parse Arena points like '积分2,197', '2,508', or '2,424 / 2,600' -> 2424."""
    if not isinstance(text, str) or not text.strip():
        return None
    primary = text.split("/", 1)[0].strip()
    match = _POINTS_RE.search(primary)
    if not match:
        return None
    digits = re.sub(r"[^0-9]", "", match.group(1))
    if not digits:
        return None
    try:
        val = int(digits)
    except ValueError:
        return None
    return val if 0 <= val <= 100000 else None


def parse_opponent_row_text(texts: Iterable[str]) -> tuple[str, int | None, bool]:
    """Parse one opponent card's OCR lines into (name, points, defeated)."""
    name_parts: list[str] = []
    points: int | None = None
    defeated = False

    for raw in texts:
        text = str(raw or "").strip()
        if not text:
            continue
        lower = text.lower()
        if any(token in lower for token in _DEFEATED_KEYWORDS):
            defeated = True
            continue
        if any(marker in lower for marker in ("积分", "積分", "pts", "point")):
            parsed = parse_arena_points(text)
            if parsed is not None:
                points = parsed
                continue
        if points is None and re.fullmatch(r"[0-9][0-9,\s]{2,7}", text):
            parsed = parse_arena_points(text)
            if parsed is not None:
                points = parsed
                continue
        name_parts.append(text)

    name = " ".join(name_parts).strip()
    return name, points, defeated


def count_defense_heroes_in_row(image: np.ndarray, row_index: int) -> int:
    """Count occupied defense hero avatar slots (0..4) in a 1280x720 Arena row.

    Channel-order agnostic (works identically on RGB and BGR images).
    """
    if (
        not isinstance(image, np.ndarray)
        or image.ndim < 2
        or not (0 <= row_index < len(PLAYER_ROW_LAYOUTS))
    ):
        return 0
    height, width = image.shape[:2]
    y1, y2 = PLAYER_ROW_LAYOUTS[row_index]["slot_y"]
    if y2 > height:
        return 0

    occupied = 0
    for x1, x2 in PLAYER_DEFENSE_SLOT_XS:
        if x2 > width:
            continue
        patch = image[y1:y2, x1:x2]
        if patch.size == 0:
            continue
        if patch.ndim == 3:
            value_channel = patch.max(axis=2)
            gray = patch.mean(axis=2).astype(np.uint8)
        else:
            value_channel = patch
            gray = patch.astype(np.uint8)
        mean_v = float(value_channel.mean())
        std_v = float(value_channel.std())
        bright_ratio = float((gray > DEFENSE_SLOT_BRIGHT_THRESHOLD).mean())
        edges = cv2.Canny(gray, 50, 150)
        edge_ratio = float((edges > 0).mean())
        if (
            mean_v >= DEFENSE_SLOT_MIN_MEAN_V
            and std_v >= DEFENSE_SLOT_MIN_STD_V
            and bright_ratio >= DEFENSE_SLOT_MIN_BRIGHT_RATIO
            and edge_ratio >= DEFENSE_SLOT_MIN_EDGE_RATIO
        ):
            occupied += 1
    return occupied


def is_free_refresh_text(texts: Iterable[str] | str) -> bool:
    """Strictly validate that the refresh button is FREE with zero cost/timer risk.

    Fail-Closed: any digit, timer separator, currency/spending word, empty string,
    or ambiguous label returns False.
    """
    if isinstance(texts, str):
        parts = [texts]
    else:
        parts = [str(item) for item in texts if item is not None]
    cleaned_parts = [p.strip() for p in parts if p and p.strip()]
    if not cleaned_parts:
        return False

    joined = " ".join(cleaned_parts)
    if _DIGIT_RE.search(joined):
        return False
    if ":" in joined or "：" in joined:
        return False
    if contains_forbidden_spending_text(cleaned_parts):
        return False

    lower_joined = joined.lower()
    if any(word in lower_joined for word in _FREE_REFRESH_FORBIDDEN_CN):
        return False
    for word in _FREE_REFRESH_FORBIDDEN_EN:
        if re.search(rf"(?<![a-z0-9]){re.escape(word)}s?(?![a-z0-9])", lower_joined):
            return False

    compact = _CLEAN_REFRESH_RE.sub("", lower_joined)
    return compact in _FREE_REFRESH_EXACT_TOKENS


def classify_battle_result_text(texts: Iterable[str] | str) -> str | None:
    """Classify Arena settlement banner text into 'win', 'loss', or None."""
    if isinstance(texts, str):
        parts = [texts]
    else:
        parts = [str(item) for item in texts if item is not None]
    joined = " ".join(p.strip() for p in parts if p and p.strip()).lower()
    if not joined:
        return None
    # Check loss first so ambiguous text never resets consecutive-loss guard.
    if any(word in joined for word in _RESULT_LOSS_KEYWORDS):
        return "loss"
    if any(word in joined for word in _RESULT_WIN_KEYWORDS):
        return "win"
    return None


def select_player_opponent(
    candidates: Sequence[PlayerOpponentCandidate],
    *,
    strategy: str = "easy_only",
    player_points: int | None = None,
) -> PlayerOpponentCandidate | None:
    """Select the safest regular player opponent from visible list rows.

    - `easy_only`:
        1. Prefer 1-2 hero solo/duo defenses (`1 <= hero_count <= 2`), fewest heroes then lowest points.
        2. Else prefer incomplete 3-hero defenses (`hero_count == 3`) or clearly lower-point
           opponents (`points <= player_points - 150`), picking lowest points (then fewest heroes).
        3. If all remaining opponents are full 4-hero high-point teams, return None so the caller
           checks for a free refresh instead of feeding points.
    - `any`:
        Pick the undefeated opponent with fewest valid heroes (`1..4` before anomalous `0`),
        breaking ties by lowest points.
    """
    mode = normalize_player_combat_strategy(strategy)
    eligible = [
        c
        for c in candidates
        if not c.defeated and (bool(c.name) or c.points is not None or c.hero_count > 0)
    ]
    if not eligible:
        return None

    def _points_key(c: PlayerOpponentCandidate) -> int:
        return c.points if c.points is not None else 10**9

    if mode == "any":
        return min(
            eligible,
            key=lambda c: (
                c.hero_count if c.hero_count > 0 else 5,
                _points_key(c),
                c.row_index,
            ),
        )

    # easy_only Tier 1: solo/duo welfare defense (1..2 heroes; exclude anomalous hero_count == 0)
    welfare = [c for c in eligible if 1 <= c.hero_count <= 2]
    if welfare:
        return min(welfare, key=lambda c: (c.hero_count, _points_key(c), c.row_index))

    # easy_only Tier 2: 3-hero incomplete defense OR significantly lower points
    low_point_cutoff = (
        player_points - EASY_ONLY_LOW_POINTS_MARGIN
        if isinstance(player_points, int) and not isinstance(player_points, bool)
        else None
    )
    tier2 = [
        c
        for c in eligible
        if c.hero_count == 3
        or (
            low_point_cutoff is not None
            and c.points is not None
            and c.points <= low_point_cutoff
        )
    ]
    if tier2:
        return min(tier2, key=lambda c: (_points_key(c), c.hero_count, c.row_index))

    # All remaining opponents are full 4-hero high-point teams -> do not feed points.
    return None


def _ocr_area_texts(image: np.ndarray, area: tuple[int, int, int, int], *, lang: str, name: str) -> list[str]:
    if not isinstance(image, np.ndarray):
        return []
    ocr = Ocr(ClickButton(area, name=name), lang=lang, name=name)
    boxes = ocr.detect_and_ocr(image)
    return [
        str(getattr(item, "ocr_text", "") or "").strip()
        for item in boxes
        if str(getattr(item, "ocr_text", "") or "").strip()
    ]


def scan_player_opponents_from_image(
    image: np.ndarray,
    *,
    lang: str = "cn",
) -> dict[str, object]:
    """Read-only parser for a 1280x720 regular Arena player opponent screen."""
    refresh_texts = _ocr_area_texts(
        image, PLAYER_REFRESH_AREA, lang=lang, name="ArenaPlayerRefresh"
    )
    own_texts = _ocr_area_texts(
        image, PLAYER_OWN_POINTS_AREA, lang=lang, name="ArenaPlayerOwnPoints"
    )
    player_points = None
    for text in own_texts:
        parsed = parse_arena_points(text)
        if parsed is not None:
            player_points = parsed
            break

    candidates: list[PlayerOpponentCandidate] = []
    for row_index, layout in enumerate(PLAYER_ROW_LAYOUTS):
        info_texts = _ocr_area_texts(
            image,
            layout["info_area"],  # type: ignore[arg-type]
            lang=lang,
            name=f"ArenaPlayerRow{row_index}",
        )
        name, points, defeated = parse_opponent_row_text(info_texts)
        hero_count = count_defense_heroes_in_row(image, row_index)
        candidates.append(
            PlayerOpponentCandidate(
                row_index=row_index,
                name=name,
                points=points,
                hero_count=hero_count,
                defeated=defeated,
            )
        )

    return {
        "refresh_texts": refresh_texts,
        "free_refresh": is_free_refresh_text(refresh_texts),
        "player_points": player_points,
        "candidates": candidates,
    }


class ArenaPlayerCombatMixin:
    PLAYER_COMBAT_ROUND_TIMEOUT_SECONDS = 180
    PLAYER_COMBAT_TAB_SWITCH_TIMEOUT_SECONDS = 10
    PLAYER_COMBAT_SELECT_TIMEOUT_SECONDS = 8
    PLAYER_COMBAT_CHALLENGE_PENDING_SECONDS = 5
    PLAYER_COMBAT_BATTLE_START_PENDING_SECONDS = 6
    PLAYER_COMBAT_SPENDING_OCR_PROBE_INTERVAL_SECONDS = 2.0
    PLAYER_COMBAT_POPUP_CANCEL_MAX_CLICKS = 3
    PLAYER_COMBAT_POPUP_CANCEL_CONFIRM_SECONDS = 0.6
    PLAYER_COMBAT_REFRESH_SETTLE_SECONDS = 1.0
    PLAYER_COMBAT_LEAVE_PREPARE_TIMEOUT_SECONDS = 12
    PLAYER_COMBAT_LEAVE_PREPARE_BACK_INTERVAL_SECONDS = 1.5
    PLAYER_COMBAT_LEAVE_PREPARE_OCR_INTERVAL_SECONDS = 2.0

    def _arena_player_combat_enabled(self) -> bool:
        return getattr(self.config, "Arena_PlayerCombat", False) is True

    def _arena_player_combat_strategy(self) -> str:
        return normalize_player_combat_strategy(
            getattr(self.config, "Arena_PlayerCombatStrategy", "easy_only")
        )

    def _arena_player_combat_max_battles(self) -> int:
        return clamp_player_combat_int(
            getattr(self.config, "Arena_PlayerCombatMaxBattles", 5),
            default=5,
            minimum=1,
            maximum=10,
        )

    def _arena_player_combat_max_losses(self) -> int:
        return clamp_player_combat_int(
            getattr(self.config, "Arena_PlayerCombatMaxLosses", 2),
            default=2,
            minimum=1,
            maximum=10,
        )

    def _ocr_player_area_texts(self, area: tuple[int, int, int, int], *, name: str) -> list[str]:
        image = getattr(self.device, "image", None)
        if not isinstance(image, np.ndarray):
            return []
        return _ocr_area_texts(image, area, lang=self._ocr_lang(), name=name)

    def _is_player_opponent_list_page(self) -> bool:
        if self.appear(NPC_OPPONENT) or self._is_battle_prepare_page():
            return False
        if not (self._is_arena_page_ready(interval=0) or self.appear(CHALLENGE)):
            return False
        header_texts = self._ocr_player_area_texts(
            PLAYER_LIST_HEADER_AREA, name="ArenaPlayerListHeader"
        )
        if not header_texts:
            return False
        joined = " ".join(header_texts).lower()
        if "npc" in joined:
            return False
        return any(word in joined for word in _PLAYER_LIST_HEADER_KEYWORDS)

    def _ensure_player_opponent_tab(self, skip_first_screenshot: bool = True) -> bool:
        timeout = Timer(self.PLAYER_COMBAT_TAB_SWITCH_TIMEOUT_SECONDS, count=20).start()
        click_timer = Timer(1.5, count=0).clear()

        while 1:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.device.screenshot()

            if timeout.reached():
                logger.warning("Arena Player: switch to regular opponent tab timeout")
                return False

            if self.handle_network_error():
                timeout.reset()
                continue

            if self._detect_and_dismiss_player_spending_popup():
                return False

            if self._is_player_opponent_list_page():
                return True

            if click_timer.reached():
                logger.info("Arena Player: click regular opponent tab")
                self.device.click(PLAYER_OPPONENT_TAB_BUTTON)
                click_timer.reset()

    def _has_player_spending_popup_visible(self, boxes: list | None = None) -> bool:
        if self.appear(POPUP_CANCEL) or self.appear(POPUP_CONFIRM):
            return True
        if boxes:
            texts = [str(getattr(item, "ocr_text", "") or "") for item in boxes]
            if texts and contains_forbidden_spending_text(texts):
                return True
        return False

    def _dismiss_player_spending_popup(self, boxes: list | None = None) -> bool:
        """Cancel a spending/flag-refill popup via POPUP_CANCEL only; NEVER click POPUP_CONFIRM."""
        logger.warning(
            "Arena Player: spending/refill popup detected; cancelling via POPUP_CANCEL "
            "and aborting zero-skystone run"
        )
        current_boxes = list(boxes) if boxes is not None else []
        for attempt in range(self.PLAYER_COMBAT_POPUP_CANCEL_MAX_CLICKS):
            if self.appear(POPUP_CANCEL):
                self.device.click(POPUP_CANCEL)
            else:
                if not current_boxes:
                    current_boxes = self._ocr_arena_popup_boxes()
                cancel_area = find_cancel_button_area(current_boxes)
                if cancel_area is None:
                    if not self._has_player_spending_popup_visible(current_boxes):
                        return True
                    logger.warning(
                        "Arena Player: spending popup has no safe cancel button; "
                        "refusing to click POPUP_CONFIRM"
                    )
                    return False
                self.device.click(
                    ClickButton(cancel_area, name="ARENA_PLAYER_POPUP_CANCEL_OCR")
                )

            if hasattr(self.device, "sleep"):
                self.device.sleep(self.PLAYER_COMBAT_POPUP_CANCEL_CONFIRM_SECONDS)
            self.device.screenshot()
            current_boxes = self._ocr_arena_popup_boxes()
            if not self._has_player_spending_popup_visible(current_boxes):
                return True
            logger.warning(
                "Arena Player: spending popup still visible after cancel attempt "
                f"{attempt + 1}/{self.PLAYER_COMBAT_POPUP_CANCEL_MAX_CLICKS}"
            )
        return False

    def _raise_if_player_spending_popup_undismissed(
        self,
        boxes: list | None = None,
        *,
        reason: str = "spending_popup",
    ) -> None:
        if not self._dismiss_player_spending_popup(boxes):
            message = (
                f"Arena Player: strict zero-skystone popup ({reason}) could not be "
                "dismissed without clicking POPUP_CONFIRM; human takeover required."
            )
            logger.critical(message)
            raise RequestHumanTakeover(message)

    def _detect_and_dismiss_player_spending_popup(self, *, check_ocr: bool = False) -> bool:
        """Return True if a spending/refill popup was seen and safely dismissed.

        Raises RequestHumanTakeover whenever a spending popup or POPUP_CONFIRM
        cannot be safely dismissed so no subsequent task can click POPUP_CONFIRM.
        """
        if self.appear(POPUP_CANCEL):
            self._raise_if_player_spending_popup_undismissed(
                reason="popup_cancel_visible"
            )
            return True
        if check_ocr or self.appear(POPUP_CONFIRM):
            boxes = self._ocr_arena_popup_boxes()
            texts = [str(getattr(item, "ocr_text", "") or "") for item in boxes]
            if texts and contains_forbidden_spending_text(texts):
                self._raise_if_player_spending_popup_undismissed(
                    boxes, reason="spending_ocr_text"
                )
                return True
            if self.appear(POPUP_CONFIRM):
                # Never confirm unknown popups in zero-skystone player mode.
                logger.warning(
                    "Arena Player: unexpected POPUP_CONFIRM blocked in zero-skystone mode"
                )
                self._raise_if_player_spending_popup_undismissed(
                    boxes, reason="unexpected_popup_confirm"
                )
                return True
        return False

    def _leave_player_prepare_to_arena_home(
        self, *, skip_first_screenshot: bool = True
    ) -> bool:
        """Return from battle-prepare page to Arena home with strict zero-spend guards.

        Never calls `handle_popup_confirm()` or `ui_additional()`. Raises
        `RequestHumanTakeover` if any spending/refill popup or `POPUP_CONFIRM`
        remains undismissed.
        """
        timeout = Timer(
            self.PLAYER_COMBAT_LEAVE_PREPARE_TIMEOUT_SECONDS, count=16
        ).start()
        back_timer = Timer(
            self.PLAYER_COMBAT_LEAVE_PREPARE_BACK_INTERVAL_SECONDS, count=0
        ).clear()
        ocr_probe_timer = Timer(
            self.PLAYER_COMBAT_LEAVE_PREPARE_OCR_INTERVAL_SECONDS, count=0
        ).clear()

        while 1:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.device.screenshot()

            if timeout.reached():
                logger.warning(
                    "Arena Player: timeout leaving prepare page back to Arena home"
                )
                return False

            if self.handle_network_error():
                timeout.reset()
                continue

            check_ocr = ocr_probe_timer.reached()
            if check_ocr:
                ocr_probe_timer.reset()
            if self._detect_and_dismiss_player_spending_popup(check_ocr=check_ocr):
                back_timer.clear()
                timeout.reset()
                continue

            if self._is_arena_page_ready(interval=0):
                return True

            if self._is_battle_prepare_page() or self.appear(BACK):
                if back_timer.reached():
                    logger.info("Arena Player: click BACK to leave prepare page")
                    self.device.click(BACK)
                    back_timer.reset()
                continue

    def _scan_player_opponents(self) -> tuple[list[PlayerOpponentCandidate], int | None]:
        image = getattr(self.device, "image", None)
        if not isinstance(image, np.ndarray):
            return [], None
        scanned = scan_player_opponents_from_image(image, lang=self._ocr_lang())
        return (
            list(scanned["candidates"]),  # type: ignore[arg-type]
            scanned["player_points"],  # type: ignore[return-value]
        )

    def _try_free_refresh_player_list(self, refresh_count: int) -> str:
        """Attempt a strictly free opponent-list refresh.

        Returns:
            'refreshed' | 'unavailable' | 'spending_blocked'
        """
        if refresh_count >= PLAYER_COMBAT_MAX_FREE_REFRESHES:
            logger.info(
                "Arena Player: free refresh cap reached "
                f"({refresh_count}/{PLAYER_COMBAT_MAX_FREE_REFRESHES})"
            )
            return "unavailable"

        free_only = getattr(self.config, "Arena_PlayerCombatFreeRefreshOnly", True)
        if free_only is not True:
            logger.info(
                "Arena Player: paid refresh is hard-locked off (0 Skystone rule); "
                "allowing free refresh only"
            )

        texts = self._ocr_player_area_texts(
            PLAYER_REFRESH_AREA, name="ArenaPlayerRefresh"
        )
        if not is_free_refresh_text(texts):
            logger.info(
                f"Arena Player: refresh button is not free ({texts!r}); skip refresh"
            )
            return "unavailable"

        logger.info("Arena Player: click free opponent list refresh")
        self.device.click(PLAYER_REFRESH_BUTTON)
        if hasattr(self.device, "sleep"):
            self.device.sleep(self.PLAYER_COMBAT_REFRESH_SETTLE_SECONDS)
        self.device.screenshot()
        if self._detect_and_dismiss_player_spending_popup(check_ocr=True):
            return "spending_blocked"
        return "refreshed"

    def _player_read_battle_result(self) -> str | None:
        texts = self._ocr_player_area_texts(
            PLAYER_RESULT_BANNER_AREA, name="ArenaPlayerResultBanner"
        )
        return classify_battle_result_text(texts)

    def _player_combat_once(
        self,
        *,
        candidate: PlayerOpponentCandidate,
        skip_first_screenshot: bool = True,
    ) -> str:
        """Select a candidate row, enter prepare page, fight on AUTO, and classify result.

        Returns:
            'win' | 'loss' | 'row_unavailable' | 'spending_blocked' | 'failed'
        """
        timeout = Timer(self.PLAYER_COMBAT_ROUND_TIMEOUT_SECONDS, count=360).start()
        select_timeout = Timer(self.PLAYER_COMBAT_SELECT_TIMEOUT_SECONDS, count=12).start()
        challenge_pending = Timer(self.PLAYER_COMBAT_CHALLENGE_PENDING_SECONDS, count=0).clear()
        battle_start_pending = Timer(
            self.PLAYER_COMBAT_BATTLE_START_PENDING_SECONDS, count=0
        ).clear()
        auto_fight_enter = Timer(self.ARENA_NPC_AUTO_FIGHT_ENTER_SECONDS, count=3).clear()
        auto_fight_interval = Timer(
            self.ARENA_NPC_AUTO_FIGHT_CLICK_INTERVAL_SECONDS, count=4
        ).clear()
        unequipped_probe = Timer(
            self.ARENA_UNEQUIPPED_POPUP_PROBE_INTERVAL_SECONDS, count=0
        ).clear()
        spending_ocr_probe = Timer(
            self.PLAYER_COMBAT_SPENDING_OCR_PROBE_INTERVAL_SECONDS, count=0
        ).clear()

        row_click_button = ClickButton(
            PLAYER_ROW_LAYOUTS[candidate.row_index]["click_area"],  # type: ignore[arg-type]
            name=f"ARENA_PLAYER_ROW_{candidate.row_index}",
        )
        stage = "select_row"
        row_clicked = False
        auto_fight_clicks = 0
        unequipped_clicks = 0
        result_outcome: str | None = None
        result_seen = False

        while 1:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.device.screenshot()

            if timeout.reached():
                logger.warning("Arena Player: battle round timeout")
                return "failed"

            if self.handle_network_error():
                timeout.reset()
                continue

            # Once battle finished and returned to Arena home, report outcome.
            if stage == "battle" and result_seen and self._is_arena_page_ready(interval=0):
                return result_outcome or "loss"

            if stage == "select_row":
                if self._detect_and_dismiss_player_spending_popup():
                    return "spending_blocked"

                if self._is_battle_prepare_page():
                    stage = "prepare"
                    timeout.reset()
                    continue

                if not row_clicked:
                    logger.info(
                        f"Arena Player: select row {candidate.row_index} "
                        f"(name={candidate.name!r}, points={candidate.points}, heroes={candidate.hero_count})"
                    )
                    self.device.click(row_click_button)
                    row_clicked = True
                    select_timeout.reset()
                    continue

                if self._is_challenge_ready(interval=1):
                    logger.info("Arena Player: click CHALLENGE")
                    self.device.click(CHALLENGE)
                    stage = "challenge_pending"
                    challenge_pending.reset()
                    timeout.reset()
                    continue

                if self._is_challenge_exhausted() and select_timeout.reached():
                    logger.info(
                        f"Arena Player: row {candidate.row_index} challenge button unavailable/gray"
                    )
                    return "row_unavailable"

                if select_timeout.reached():
                    logger.info(
                        f"Arena Player: row {candidate.row_index} selection timeout"
                    )
                    return "row_unavailable"
                continue

            if stage == "challenge_pending":
                if self._detect_and_dismiss_player_spending_popup():
                    return "spending_blocked"

                if self._is_battle_prepare_page():
                    stage = "prepare"
                    timeout.reset()
                    continue

                if challenge_pending.reached():
                    if self._is_challenge_ready(interval=1):
                        self.device.click(CHALLENGE)
                        challenge_pending.reset()
                        continue
                    return "row_unavailable"
                continue

            if stage == "prepare":
                if self._detect_and_dismiss_player_spending_popup():
                    return "spending_blocked"

                if self.appear_then_click(BATTLE_START, interval=1):
                    logger.info("Arena Player: click BATTLE_START")
                    stage = "battle"
                    battle_start_pending.reset()
                    spending_ocr_probe.clear()
                    auto_fight_enter.reset()
                    auto_fight_interval.clear()
                    unequipped_probe.reset()
                    unequipped_clicks = 0
                    auto_fight_clicks = 0
                    timeout.reset()
                    continue
                continue

            if stage == "battle":
                # Handle unequipped-hero popup ONLY when user opted in, NEVER clicking "don't show".
                if self._arena_ignore_ungeared_hero_popup_enabled():
                    allow_probe = (
                        not result_seen
                        and unequipped_probe.reached()
                        and not self.appear(AUTO_FIGHT_EXIST)
                        and not self.appear(OPPONENT)
                    )
                    if allow_probe:
                        unequipped_probe.reset()
                    unequipped_action = self._handle_unequipped_hero_popup(
                        action_clicks=unequipped_clicks,
                        allow_probe=allow_probe,
                        allow_dont_show=False,
                    )
                    if unequipped_action == "clicked":
                        unequipped_clicks += 1
                        battle_start_pending.reset()
                        spending_ocr_probe.clear()
                        auto_fight_enter.reset()
                        timeout.reset()
                        continue
                    if unequipped_action == "waiting":
                        continue
                    if unequipped_action == "aborted":
                        return "failed"
                    if unequipped_action == "blocked":
                        blocked_boxes = getattr(self, "_arena_blocked_popup_boxes", None) or []
                        self._arena_blocked_popup_boxes = None
                        self._raise_if_player_spending_popup_undismissed(
                            blocked_boxes, reason="unequipped_guard_spending_blocked"
                        )
                        return "spending_blocked"

                # Any remaining POPUP_CANCEL / POPUP_CONFIRM is treated as spending/refill fail-closed.
                if self._detect_and_dismiss_player_spending_popup():
                    return "spending_blocked"

                # Settlement result button visible -> classify win/loss BEFORE confirming.
                if self.appear(AUTO_BATTLE_RESULT_CONFIRM):
                    if result_outcome is None:
                        result_outcome = self._player_read_battle_result()
                        logger.attr("ArenaPlayerResult", result_outcome or "unknown")
                    if self.appear_then_click(
                        AUTO_BATTLE_RESULT_CONFIRM,
                        interval=self.ARENA_NPC_AUTO_RESULT_INTERVAL_SECONDS,
                    ):
                        result_seen = True
                        logger.info("Arena Player: confirm battle result")
                        timeout.reset()
                    continue

                if result_seen:
                    # Dismiss rank-up / promotion TOUCH_TO_CLOSE overlay ONLY after result
                    # confirmation and strictly when no spending popup signal is present.
                    if (
                        not self._has_player_spending_popup_visible()
                        and self.appear(TOUCH_TO_CLOSE)
                    ):
                        popup_boxes = self._ocr_arena_popup_boxes()
                        popup_texts = [
                            str(getattr(item, "ocr_text", "") or "")
                            for item in popup_boxes
                        ]
                        if popup_texts and contains_forbidden_spending_text(popup_texts):
                            self._raise_if_player_spending_popup_undismissed(
                                popup_boxes, reason="touch_to_close_spending_text"
                            )
                            return "spending_blocked"
                        if self.appear_then_click(TOUCH_TO_CLOSE, interval=1):
                            logger.info(
                                "Arena Player: dismiss post-battle TOUCH_TO_CLOSE overlay"
                            )
                            timeout.reset()
                        continue
                    continue

                opponent_visible = self.appear(OPPONENT)
                auto_fight_visible = self.appear(AUTO_FIGHT_EXIST)

                # Enable AUTO_FIGHT when OPPONENT marker shows manual turn.
                if (
                    opponent_visible
                    and auto_fight_clicks < self.ARENA_NPC_AUTO_FIGHT_MAX_CLICKS
                    and auto_fight_enter.reached()
                    and auto_fight_interval.reached()
                ):
                    self.device.click_record_remove(AUTO_FIGHT)
                    self.device.click(AUTO_FIGHT)
                    auto_fight_clicks += 1
                    auto_fight_interval.reset()
                    logger.info(
                        f"Arena Player: auto fight toggle ({auto_fight_clicks})"
                    )
                    battle_start_pending.reset()
                    timeout.reset()
                    continue

                if auto_fight_visible:
                    battle_start_pending.reset()
                    timeout.reset()
                    self.device.stuck_record_clear()
                    continue

                if opponent_visible:
                    battle_start_pending.reset()
                    continue

                if battle_start_pending.reached():
                    # Throttled read-only OCR probe catches dimmed non-template spending
                    # popups even when BATTLE_START is occluded (_is_battle_prepare_page() is False).
                    if spending_ocr_probe.reached():
                        spending_ocr_probe.reset()
                        if self._detect_and_dismiss_player_spending_popup(
                            check_ocr=True
                        ):
                            return "spending_blocked"
                    if self._is_battle_prepare_page() and self.appear_then_click(
                        BATTLE_START, interval=1
                    ):
                        logger.info("Arena Player: retry BATTLE_START")
                        battle_start_pending.reset()
                        spending_ocr_probe.clear()
                        timeout.reset()
                        continue

    def _run_player_combat(self, skip_first_screenshot: bool = True) -> int:
        """Clear remaining free flags on regular Arena player opponents.

        Returns:
            int: Number of completed battles.
        """
        self._arena_player_completed_rounds = 0
        self._arena_player_stop_reason = None
        self._arena_player_exited_cleanly = True

        if not self._arena_player_combat_enabled():
            return 0

        if getattr(self, "_arena_entry_status", "entered") != "entered":
            logger.info(
                "Arena Player: skip during settlement / non-entered status "
                f"({getattr(self, '_arena_entry_status', None)})"
            )
            self._arena_player_stop_reason = "settling"
            return 0

        strategy = self._arena_player_combat_strategy()
        max_battles = self._arena_player_combat_max_battles()
        max_losses = self._arena_player_combat_max_losses()
        logger.info(
            f"Arena Player: start (strategy={strategy}, max_battles={max_battles}, "
            f"max_losses={max_losses}, free_refresh_only=True)"
        )

        # Verify live free flags before entering regular opponent combat.
        # Never fall back to stale `_stored_arena_flag_status()` at entry:
        # manual play can exhaust flags while cached value is still positive.
        flag_status = self._ocr_arena_flag_status(
            skip_first_screenshot=skip_first_screenshot
        )
        if flag_status is None:
            logger.warning(
                "Arena Player: live arena flag OCR failed at entry; "
                "refusing stale cached balance and skipping"
            )
            self._arena_player_stop_reason = "flag_ocr_failed"
            return 0
        if flag_status[0] <= 0:
            logger.info("Arena Player: no free arena flags available, skip")
            self._arena_player_stop_reason = "no_flags"
            return 0

        if not self._ensure_player_opponent_tab(skip_first_screenshot=True):
            self._arena_player_stop_reason = "tab_failed"
            if self._is_battle_prepare_page() and not self._leave_player_prepare_to_arena_home(
                skip_first_screenshot=True
            ):
                self._arena_player_exited_cleanly = False
            return 0

        completed = 0
        consecutive_losses = 0
        free_refreshes = 0
        skipped_rows: set[int] = set()

        while completed < max_battles:
            # Verify free flags before every challenge.
            flag_status = self._stored_arena_flag_status()
            if flag_status is None or flag_status[0] <= 0:
                logger.info(
                    f"Arena Player: free flags depleted after {completed} battles"
                )
                self._arena_player_stop_reason = "no_flags"
                break

            if consecutive_losses >= max_losses:
                logger.info(
                    f"Arena Player: consecutive losses reached limit "
                    f"({consecutive_losses}/{max_losses}), stop"
                )
                self._arena_player_stop_reason = "max_losses"
                break

            candidates, player_points = self._scan_player_opponents()
            filtered_candidates = [
                PlayerOpponentCandidate(
                    row_index=c.row_index,
                    name=c.name,
                    points=c.points,
                    hero_count=c.hero_count,
                    defeated=c.defeated or (c.row_index in skipped_rows),
                )
                for c in candidates
            ]
            target = select_player_opponent(
                filtered_candidates,
                strategy=strategy,
                player_points=player_points,
            )

            if target is None:
                refresh_state = self._try_free_refresh_player_list(free_refreshes)
                if refresh_state == "refreshed":
                    free_refreshes += 1
                    skipped_rows.clear()
                    continue
                if refresh_state == "spending_blocked":
                    self._arena_player_stop_reason = "spending_blocked"
                else:
                    self._arena_player_stop_reason = "no_suitable_opponent"
                break

            self.device.click_record_clear()
            outcome = self._player_combat_once(
                candidate=target,
                skip_first_screenshot=True,
            )

            if outcome == "row_unavailable":
                skipped_rows.add(target.row_index)
                continue

            if outcome == "spending_blocked":
                self._arena_player_stop_reason = "spending_blocked"
                break

            if outcome not in {"win", "loss"}:
                self._arena_player_stop_reason = "failed"
                break

            completed += 1
            self._arena_player_completed_rounds = completed
            self._consume_stored_arena_flags(1)

            if outcome == "win":
                consecutive_losses = 0
                skipped_rows.add(target.row_index)
                logger.info(
                    f"Arena Player: battle {completed}/{max_battles} WIN "
                    "(consecutive_losses reset to 0)"
                )
            else:
                consecutive_losses += 1
                skipped_rows.add(target.row_index)
                logger.info(
                    f"Arena Player: battle {completed}/{max_battles} LOSS "
                    f"(consecutive_losses={consecutive_losses}/{max_losses})"
                )
                if consecutive_losses >= max_losses:
                    logger.info(
                        "Arena Player: consecutive loss limit reached, stopping immediately"
                    )
                    self._arena_player_stop_reason = "max_losses"
                    break

            # Refresh frame on Arena home before scanning next opponent.
            self.device.screenshot()

        if (
            self._arena_player_stop_reason in {"spending_blocked", "failed"}
            or self._is_battle_prepare_page()
        ) and not self._leave_player_prepare_to_arena_home(
            skip_first_screenshot=True
        ):
            self._arena_player_exited_cleanly = False
            if self._arena_player_stop_reason != "spending_blocked":
                self._arena_player_stop_reason = "leave_prepare_failed"

        if self._arena_player_stop_reason is None and completed >= max_battles:
            self._arena_player_stop_reason = "max_battles"

        logger.info(
            f"Arena Player: finished {completed} battles "
            f"(stop_reason={self._arena_player_stop_reason}, "
            f"clean_exit={self._arena_player_exited_cleanly})"
        )
        return completed

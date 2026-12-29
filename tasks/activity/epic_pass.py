"""Fail-closed Epic Pass (史诗通行券) free reward and mission experience claimer.

Strictly zero-spend:
- Never clicks ``购买赛季Rank``, ``升级史诗通行券``, or the ``超值奖励`` row.
- Scans target button and surrounding text against spend keywords before every click.
- Cancels any spend confirmation popup strictly via ``POPUP_CANCEL`` and aborts.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from module.base.button import ClickButton
from module.base.timer import Timer
from module.config.utils import get_server_last_update
from module.logger import logger
from module.ocr.ocr import OcrWhiteLetterOnComplexBackground
from tasks.base.assets.assets_base_popup import POPUP_CANCEL, TOUCH_TO_CLOSE
from tasks.base.page import page_main
from tasks.base.ui import UI

EPIC_PASS_TITLE = "史诗通行券"
FORBIDDEN_SPEND_PATTERN = re.compile(r"天空石|购买|升级|超值|解锁|900|1800|付费")

# Calibrated against 1280x720 global_cn PR-0 captures (01_lobby.png / 02_epic_pass.png).
LOBBY_ENTRY_SEARCH_AREA = (0, 240, 140, 560)
TITLE_AREA = (40, 10, 240, 62)
REWARD_TAB_AREA = (290, 96, 365, 140)
MISSION_TAB_AREA = (485, 96, 560, 140)
FREE_ROW_AREA = (320, 290, 960, 420)
MISSION_CLAIM_AREA = (260, 200, 1220, 660)
POPUP_TEXT_AREA = (300, 120, 980, 580)

# Hard forbidden click rectangles (x1, y1, x2, y2) with safety padding.
HARD_FORBIDDEN_BOXES: tuple[tuple[str, tuple[int, int, int, int]], ...] = (
    ("buy_season_rank", (760, 150, 930, 215)),
    ("upgrade_epic_pass", (990, 545, 1210, 615)),
    ("premium_reward_row", (250, 445, 980, 625)),
)

CLAIMABLE_KEYWORDS = ("领取", "全部领取", "一键领取", "可领取")
CHECKED_PATH_PREFIX = "SpecialActivity.ActivityRuntime.CheckedEvents.epic_pass.LastChecked"


def _normalize_text(text: str | None) -> str:
    return "".join(str(text or "").split())


def _point_in_box(x: float, y: float, box: tuple[int, int, int, int]) -> bool:
    x1, y1, x2, y2 = box
    return x1 <= x <= x2 and y1 <= y <= y2


def _boxes_overlap(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    return not (a[2] <= b[0] or a[0] >= b[2] or a[3] <= b[1] or a[1] >= b[3])


def is_forbidden_area(area: tuple[int, int, int, int]) -> str | None:
    """Return the forbidden zone name if ``area`` touches any hard-blocked zone."""
    cx = (area[0] + area[2]) / 2
    cy = (area[1] + area[3]) / 2
    for name, box in HARD_FORBIDDEN_BOXES:
        if _point_in_box(cx, cy, box) or _boxes_overlap(area, box):
            return name
    return None


def contains_forbidden_spend_text(text: str | None) -> bool:
    return bool(FORBIDDEN_SPEND_PATTERN.search(_normalize_text(text)))


def _expand_area(
    area: tuple[int, int, int, int],
    pad_x: int = 36,
    pad_y: int = 24,
    width: int = 1280,
    height: int = 720,
) -> tuple[int, int, int, int]:
    return (
        max(0, area[0] - pad_x),
        max(0, area[1] - pad_y),
        min(width, area[2] + pad_x),
        min(height, area[3] + pad_y),
    )


def _checked_storage_path(config) -> str:
    from module.config.server import server_family

    family = server_family(config.Emulator_PackageName)
    return f"{CHECKED_PATH_PREFIX}.{family}"


def _parse_iso_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return None
    return None


def _last_reset_time(config, now: datetime | None = None) -> datetime:
    update_time = getattr(config, "LimitedActivity_Scheduler_ServerUpdate", None)
    if not update_time:
        update_time = getattr(config, "Scheduler_ServerUpdate", "02:00")
    reset = get_server_last_update(update_time)
    if now is not None and reset.tzinfo is None and now.tzinfo is not None:
        return reset.replace(tzinfo=now.tzinfo)
    return reset


def is_epic_pass_checked_today(config, *, now: datetime | None = None) -> bool:
    last_checked = _parse_iso_datetime(config.cross_get(_checked_storage_path(config), default=None))
    if last_checked is None:
        return False
    reset = _last_reset_time(config, now=now)
    return last_checked >= reset


def mark_epic_pass_checked_today(config, *, now: datetime | None = None) -> None:
    stamp = (now or datetime.now()).replace(microsecond=0).isoformat()
    config.cross_set(_checked_storage_path(config), stamp)


class EpicPass(UI):
    """Navigate to Epic Pass, claim free mission EXP and free tier rewards only."""

    CLAIM_TIMEOUT_SECONDS = 20
    MAX_CLAIMS_PER_TAB = 6

    def __init__(self, config, device=None, task="LimitedActivity"):
        super().__init__(config, device=device, task=task)

    def _ocr_single_line(self, area: tuple[int, int, int, int], name: str) -> str:
        ocr = OcrWhiteLetterOnComplexBackground(ClickButton(area, name=name), lang="cn")
        return _normalize_text(ocr.ocr_single_line(self.device.image))

    def _ocr_lines(self, area: tuple[int, int, int, int], name: str) -> list[tuple[str, tuple[int, int, int, int]]]:
        """Return ``[(normalized_text, box), ...]`` detected within ``area``."""
        ocr = OcrWhiteLetterOnComplexBackground(ClickButton(area, name=name), lang="cn")
        if hasattr(ocr, "detect_and_ocr"):
            results = ocr.detect_and_ocr(self.device.image)
            lines = []
            for row in results:
                text = _normalize_text(getattr(row, "ocr_text", ""))
                box = getattr(row, "box", None)
                if text and box and len(box) == 4:
                    lines.append((text, (int(box[0]), int(box[1]), int(box[2]), int(box[3]))))
            return lines
        single = _normalize_text(ocr.ocr_single_line(self.device.image))
        return [(single, area)] if single else []

    def _is_on_epic_pass(self) -> bool:
        return EPIC_PASS_TITLE in self._ocr_single_line(TITLE_AREA, "EpicPassTitle")

    def _find_lobby_entry(self) -> tuple[int, int, int, int] | None:
        """Locate the lobby left-column ``史诗通行券`` entry using expanded vertical search."""
        for text, box in self._ocr_lines(LOBBY_ENTRY_SEARCH_AREA, "EpicPassLobbyEntry"):
            if EPIC_PASS_TITLE in text:
                return box
        return None

    def _handle_popup_fail_closed(self) -> str:
        """Inspect active popup. Returns ``'none'``, ``'reward_closed'``, or ``'spend_blocked'``."""
        popup_text = self._ocr_single_line(POPUP_TEXT_AREA, "EpicPassPopup")
        cancel_visible = POPUP_CANCEL.match_template_color(self.device.image)
        if cancel_visible and contains_forbidden_spend_text(popup_text):
            logger.warning(f"EpicPass: spend confirmation popup detected ({popup_text}), cancel via POPUP_CANCEL")
            self.device.click(POPUP_CANCEL)
            return "spend_blocked"
        if TOUCH_TO_CLOSE.match_template_color(self.device.image):
            if contains_forbidden_spend_text(popup_text):
                logger.warning(f"EpicPass: forbidden spend text on overlay ({popup_text}), abort")
                return "spend_blocked"
            self.device.click(TOUCH_TO_CLOSE)
            return "reward_closed"
        return "none"

    def _safe_click_area(self, area: tuple[int, int, int, int], name: str, *, surrounding_text: str = "") -> bool:
        """Fail-closed click guard verifying hard coordinates and spend keywords."""
        forbidden = is_forbidden_area(area)
        if forbidden is not None:
            logger.warning(f"EpicPass: blocked click {name} at {area} (forbidden zone: {forbidden})")
            return False

        h, w = self.device.image.shape[:2] if self.device.image is not None else (720, 1280)
        expanded = _expand_area(area, width=w, height=h)
        nearby_text = surrounding_text or self._ocr_single_line(expanded, f"{name}Guard")
        if contains_forbidden_spend_text(nearby_text):
            logger.warning(f"EpicPass: blocked click {name} at {area} (spend text: {nearby_text})")
            return False

        self.device.click(ClickButton(area, name=name))
        return True

    def _collect_claim_targets(
        self,
        area: tuple[int, int, int, int],
        name: str,
        *,
        allow_keywords: Sequence[str] = CLAIMABLE_KEYWORDS,
    ) -> list[tuple[str, tuple[int, int, int, int]]]:
        targets = []
        for text, box in self._ocr_lines(area, name):
            if not any(kw in text for kw in allow_keywords):
                continue
            if contains_forbidden_spend_text(text):
                logger.warning(f"EpicPass: skip forbidden candidate {text!r} at {box}")
                continue
            if is_forbidden_area(box) is not None:
                logger.warning(f"EpicPass: skip candidate in forbidden zone {text!r} at {box}")
                continue
            targets.append((text, box))
        return targets

    def _claim_visible_in_area(self, area: tuple[int, int, int, int], tag: str) -> tuple[bool, int]:
        """Claim safe targets in ``area``. Returns ``(ok, claimed_count)``."""
        claimed = 0
        for _ in range(self.MAX_CLAIMS_PER_TAB):
            popup_state = self._handle_popup_fail_closed()
            if popup_state == "spend_blocked":
                return False, claimed
            if popup_state == "reward_closed":
                self.device.screenshot()
                continue

            targets = self._collect_claim_targets(area, f"EpicPass{tag}")
            if not targets:
                return True, claimed

            text, box = targets[0]
            if not self._safe_click_area(box, f"EpicPass{tag}Claim", surrounding_text=text):
                return False, claimed
            claimed += 1
            self.device.screenshot()
            popup_state = self._handle_popup_fail_closed()
            if popup_state == "spend_blocked":
                return False, claimed
            if popup_state == "reward_closed":
                self.device.screenshot()
        return True, claimed

    def _enter_epic_pass_from_lobby(self) -> str:
        entry_box = self._find_lobby_entry()
        if entry_box is None:
            logger.info("EpicPass: lobby entry not visible, skip")
            return "missing"
        if not self._safe_click_area(entry_box, "EpicPassEntry", surrounding_text=EPIC_PASS_TITLE):
            return "failed"
        timeout = Timer(10).start()
        while not timeout.reached():
            self.device.screenshot()
            if self._handle_popup_fail_closed() == "spend_blocked":
                return "failed"
            if self._is_on_epic_pass():
                return "entered"
        logger.warning("EpicPass: failed to confirm title anchor after clicking lobby entry")
        return "failed"

    def _return_to_lobby(self) -> None:
        self.ui_goto(page_main, skip_first_screenshot=True)

    def run_claim(self, *, now: datetime | None = None) -> bool:
        """Execute daily idempotent Epic Pass free claim flow.

        Returns:
            True if completed cleanly or safely skipped (already checked today / no entry).
            False on spend-guard abort or unexpected navigation failure.
        """
        if is_epic_pass_checked_today(self.config, now=now):
            logger.info("EpicPass: already checked today, skip")
            return True

        entered = self._is_on_epic_pass()
        if not entered:
            enter_state = self._enter_epic_pass_from_lobby()
            if enter_state == "missing":
                return True
            if enter_state != "entered":
                return False
            entered = True

        try:
            # 1) Switch to Missions tab and claim free mission EXP first.
            if not self._safe_click_area(MISSION_TAB_AREA, "EpicPassMissionTab", surrounding_text="任务"):
                return False
            self.device.screenshot()
            ok, mission_claimed = self._claim_visible_in_area(MISSION_CLAIM_AREA, "Mission")
            if not ok:
                return False

            # 2) Switch back to Rewards tab and claim free tier rewards only.
            if not self._safe_click_area(REWARD_TAB_AREA, "EpicPassRewardTab", surrounding_text="奖励"):
                return False
            self.device.screenshot()
            ok, reward_claimed = self._claim_visible_in_area(FREE_ROW_AREA, "FreeReward")
            if not ok:
                return False

            mark_epic_pass_checked_today(self.config, now=now)
            logger.info(
                f"EpicPass: finished (mission_claimed={mission_claimed}, reward_claimed={reward_claimed})"
            )
            return True
        finally:
            if entered:
                self._return_to_lobby()

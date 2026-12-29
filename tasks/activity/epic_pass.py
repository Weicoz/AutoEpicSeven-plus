"""Fail-closed Epic Pass (史诗通行券) free reward and mission experience claimer.

Strictly zero-spend:
- Never clicks ``购买赛季Rank``, ``升级史诗通行券``, or the ``超值奖励`` row.
- Scans target button and live multi-line OCR of its expanded neighborhood before every click.
- Cancels any ``POPUP_CANCEL`` popup fail-closed with bounded disappearance verification and aborts.
- Never calls ``ui_goto`` or ``handle_popup_confirm`` on unregistered pages.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from module.base.button import ClickButton
from module.base.timer import Timer
from module.config import server
from module.config.utils import get_server_last_update
from module.logger import logger
from module.ocr.language import resolve_ocr_lang
from module.ocr.ocr import OcrWhiteLetterOnComplexBackground
from tasks.base.assets.assets_base_page import BACK
from tasks.base.assets.assets_base_popup import POPUP_CANCEL, TOUCH_TO_CLOSE
from tasks.base.ui import UI

EPIC_PASS_TITLE = "史诗通行券"
FORBIDDEN_SPEND_PATTERN = re.compile(r"天空石|购买|升级|超值|解锁|900|1800|付费")

# Calibrated against 1280x720 global_cn PR-0 captures (01_lobby.png / 02_epic_pass.png).
LOBBY_ENTRY_SEARCH_AREA = (0, 240, 140, 560)
LOBBY_ENTRY_CLICK_Y_OFFSET = 16
TITLE_AREA = (40, 10, 240, 62)
REWARD_TAB_AREA = (290, 96, 365, 140)
MISSION_TAB_AREA = (485, 96, 560, 140)
FREE_ROW_AREA = (320, 290, 960, 420)
MISSION_CLAIM_AREA = (260, 200, 1220, 660)
POPUP_TEXT_AREA = (300, 120, 980, 580)
BACK_FALLBACK_BUTTON = ClickButton((23, 19, 66, 54), name="EpicPassBackFallback")

# Hard forbidden click rectangles (x1, y1, x2, y2) with safety padding.
GLOBAL_HARD_FORBIDDEN_BOXES: tuple[tuple[str, tuple[int, int, int, int]], ...] = (
    ("buy_season_rank", (760, 150, 930, 215)),
    ("upgrade_epic_pass", (960, 540, 1240, 625)),
)
REWARD_TAB_FORBIDDEN_BOXES: tuple[tuple[str, tuple[int, int, int, int]], ...] = (
    ("premium_reward_row", (250, 470, 980, 660)),
)
HARD_FORBIDDEN_BOXES: tuple[tuple[str, tuple[int, int, int, int]], ...] = (
    GLOBAL_HARD_FORBIDDEN_BOXES + REWARD_TAB_FORBIDDEN_BOXES
)

CLAIMABLE_KEYWORDS = ("领取", "全部领取", "一键领取", "可领取")
MISSION_TAB_MARKER_KEYWORDS = ("前往", "【每周】")
CHECKED_PATH_PREFIX = "SpecialActivity.ActivityRuntime.CheckedEvents.epic_pass.LastChecked"


def _normalize_text(text: str | None) -> str:
    return "".join(str(text or "").split())


def _point_in_box(x: float, y: float, box: tuple[int, int, int, int]) -> bool:
    x1, y1, x2, y2 = box
    return x1 <= x <= x2 and y1 <= y <= y2


def _boxes_overlap(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    return not (a[2] <= b[0] or a[0] >= b[2] or a[3] <= b[1] or a[1] >= b[3])


def is_forbidden_area(
    area: tuple[int, int, int, int],
    *,
    tab: str = "reward",
) -> str | None:
    """Return the forbidden zone name if ``area`` touches any hard-blocked zone.

    ``buy_season_rank`` and ``upgrade_epic_pass`` apply across all tabs;
    ``premium_reward_row`` applies on the Rewards tab (default fail-closed) and
    is exempt on the Missions tab so valid mission claim buttons at
    ``x=800..860, y=500..650`` remain clickable under the live OCR spend guard.
    """
    cx = (area[0] + area[2]) / 2
    cy = (area[1] + area[3]) / 2
    boxes = (
        GLOBAL_HARD_FORBIDDEN_BOXES
        if tab == "mission"
        else HARD_FORBIDDEN_BOXES
    )
    for name, box in boxes:
        if _point_in_box(cx, cy, box) or _boxes_overlap(area, box):
            return name
    return None


def contains_forbidden_spend_text(text: str | None) -> bool:
    return bool(FORBIDDEN_SPEND_PATTERN.search(_normalize_text(text)))


def is_epic_pass_language_supported(config) -> bool:
    """Only Simplified Chinese (global_cn / cn OCR on oversea server) is supported."""
    if resolve_ocr_lang(config) != "cn":
        return False
    if server.lang == "global_cn":
        return True
    if server.lang != "cn":
        return False
    package = getattr(config, "Emulator_PackageName", "")
    return bool(package) and server.is_oversea_server(package)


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


def _lobby_entry_click_area(
    box: tuple[int, int, int, int],
    *,
    y_offset: int = LOBBY_ENTRY_CLICK_Y_OFFSET,
    width: int = 1280,
    height: int = 720,
) -> tuple[int, int, int, int]:
    """Shift OCR label bbox upward onto the left-sidebar icon+label safe click center."""
    x1 = max(0, min(width - 1, box[0]))
    x2 = max(x1 + 1, min(width, box[2]))
    y1 = max(0, min(height - 1, box[1] - y_offset))
    y2 = max(y1 + 1, min(height, box[3] - y_offset))
    return (x1, y1, x2, y2)


def _checked_storage_path(config) -> str:
    family = server.server_family(config.Emulator_PackageName)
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
    LOBBY_ENTRY_TIMEOUT_SECONDS = 18
    LOBBY_ENTRY_RETRY_INTERVAL_SECONDS = 2.5
    LOBBY_ENTRY_POST_CLICK_CONFIRM_SECONDS = 3
    MAX_LOBBY_ENTRY_CLICKS = 3
    REWARD_TAB_SETTLE_SECONDS = 1.0
    REWARD_TAB_TRANSITION_TIMEOUT_SECONDS = 3.0
    REWARD_TAB_POLL_INTERVAL_SECONDS = 0.25
    POPUP_CANCEL_TIMEOUT_SECONDS = 6
    MAX_POPUP_CANCEL_CLICKS = 3
    RETURN_TO_LOBBY_TIMEOUT_SECONDS = 15
    RETURN_TO_LOBBY_BACK_INTERVAL_SECONDS = 1.5
    MAX_RETURN_TO_LOBBY_STEPS = 8
    MAX_RETURN_TO_LOBBY_POLLS = 80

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

    def _ocr_joined_text(self, area: tuple[int, int, int, int], name: str) -> str:
        """Join all OCR lines detected in ``area`` for robust multi-line scanning."""
        return " ".join(text for text, _ in self._ocr_lines(area, name) if text)

    def _is_on_epic_pass(self) -> bool:
        return EPIC_PASS_TITLE in self._ocr_single_line(TITLE_AREA, "EpicPassTitle")

    def _find_lobby_entry(self) -> tuple[int, int, int, int] | None:
        """Locate the lobby left-column ``史诗通行券`` entry using expanded vertical search."""
        for text, box in self._ocr_lines(LOBBY_ENTRY_SEARCH_AREA, "EpicPassLobbyEntry"):
            if EPIC_PASS_TITLE in text:
                return box
        return None

    def _dismiss_cancel_popup_fail_closed(self, popup_text: str = "") -> bool:
        """Click ``POPUP_CANCEL`` in a bounded loop until it disappears."""
        logger.warning(
            f"EpicPass: cancelable popup detected ({popup_text or 'unreadable'}), "
            "clicking POPUP_CANCEL and aborting fail-closed"
        )
        timeout = Timer(self.POPUP_CANCEL_TIMEOUT_SECONDS, count=0).start()
        for attempt in range(self.MAX_POPUP_CANCEL_CLICKS):
            self.device.click(POPUP_CANCEL)
            self.device.screenshot()
            if self.device.image is not None and not POPUP_CANCEL.match_template_color(self.device.image):
                return True
            if timeout.reached():
                break
            logger.warning(
                f"EpicPass: POPUP_CANCEL still visible after attempt "
                f"{attempt + 1}/{self.MAX_POPUP_CANCEL_CLICKS}, retrying"
            )
        logger.warning("EpicPass: POPUP_CANCEL did not disappear within bounded retries")
        return False

    def _handle_popup_fail_closed(self) -> str:
        """Inspect active popup. Returns ``'none'``, ``'reward_closed'``, or ``'spend_blocked'``."""
        if self.device.image is None:
            self.device.screenshot()
        if POPUP_CANCEL.match_template_color(self.device.image):
            popup_text = self._ocr_joined_text(POPUP_TEXT_AREA, "EpicPassPopup")
            self._dismiss_cancel_popup_fail_closed(popup_text)
            return "spend_blocked"
        if TOUCH_TO_CLOSE.match_template_color(self.device.image):
            popup_text = self._ocr_joined_text(POPUP_TEXT_AREA, "EpicPassPopup")
            if contains_forbidden_spend_text(popup_text):
                logger.warning(f"EpicPass: forbidden spend text on overlay ({popup_text}), abort")
                return "spend_blocked"
            self.device.click(TOUCH_TO_CLOSE)
            return "reward_closed"
        return "none"

    def _safe_click_area(
        self,
        area: tuple[int, int, int, int],
        name: str,
        *,
        surrounding_text: str = "",
        tab: str = "reward",
    ) -> bool:
        """Fail-closed click guard verifying popups, hard coordinates, caller text, and live multi-line OCR."""
        popup_state = self._handle_popup_fail_closed()
        if popup_state == "spend_blocked":
            return False
        if popup_state == "reward_closed":
            self.device.screenshot()
            if self._handle_popup_fail_closed() == "spend_blocked":
                return False

        forbidden = is_forbidden_area(area, tab=tab)
        if forbidden is not None:
            logger.warning(f"EpicPass: blocked click {name} at {area} (forbidden zone: {forbidden})")
            return False

        if surrounding_text and contains_forbidden_spend_text(surrounding_text):
            logger.warning(f"EpicPass: blocked click {name} at {area} (caller spend text: {surrounding_text})")
            return False

        h, w = self.device.image.shape[:2] if self.device.image is not None else (720, 1280)
        expanded = _expand_area(area, width=w, height=h)
        live_nearby_text = self._ocr_joined_text(expanded, f"{name}Guard")
        if contains_forbidden_spend_text(live_nearby_text):
            logger.warning(
                f"EpicPass: blocked click {name} at {area} (live nearby spend text: {live_nearby_text})"
            )
            return False

        self.device.click(ClickButton(area, name=name))
        return True

    def _collect_claim_targets(
        self,
        area: tuple[int, int, int, int],
        name: str,
        *,
        allow_keywords: Sequence[str] = CLAIMABLE_KEYWORDS,
        tab: str = "reward",
    ) -> list[tuple[str, tuple[int, int, int, int]]]:
        targets = []
        for text, box in self._ocr_lines(area, name):
            if not any(kw in text for kw in allow_keywords):
                continue
            if contains_forbidden_spend_text(text):
                logger.warning(f"EpicPass: skip forbidden candidate {text!r} at {box}")
                continue
            if is_forbidden_area(box, tab=tab) is not None:
                logger.warning(f"EpicPass: skip candidate in forbidden zone {text!r} at {box}")
                continue
            targets.append((text, box))
        return targets

    def _claim_visible_in_area(
        self,
        area: tuple[int, int, int, int],
        tag: str,
        *,
        tab: str = "reward",
    ) -> tuple[bool, int]:
        """Claim safe targets in ``area``. Returns ``(ok, claimed_count)``."""
        claimed = 0
        for _ in range(self.MAX_CLAIMS_PER_TAB):
            popup_state = self._handle_popup_fail_closed()
            if popup_state == "spend_blocked":
                return False, claimed
            if popup_state == "reward_closed":
                self.device.screenshot()
                continue

            targets = self._collect_claim_targets(area, f"EpicPass{tag}", tab=tab)
            if not targets:
                return True, claimed

            text, box = targets[0]
            if not self._safe_click_area(
                box,
                f"EpicPass{tag}Claim",
                surrounding_text=text,
                tab=tab,
            ):
                return False, claimed
            claimed += 1
            self.device.screenshot()
            popup_state = self._handle_popup_fail_closed()
            if popup_state == "spend_blocked":
                return False, claimed
            if popup_state == "reward_closed":
                self.device.screenshot()
        return True, claimed

    def _sleep_if_supported(self, seconds: float) -> None:
        if seconds <= 0:
            return
        sleep_fn = getattr(self.device, "sleep", None)
        if callable(sleep_fn):
            sleep_fn(seconds)

    def _wait_for_reward_tab_ready(self) -> bool:
        """Wait briefly for the Rewards tab transition to finish before scanning FREE_ROW_AREA."""
        self._sleep_if_supported(self.REWARD_TAB_SETTLE_SECONDS)
        timeout = Timer(self.REWARD_TAB_TRANSITION_TIMEOUT_SECONDS, count=0).start()
        for _ in range(8):
            self.device.screenshot()
            popup_state = self._handle_popup_fail_closed()
            if popup_state == "spend_blocked":
                return False
            if popup_state == "reward_closed":
                continue
            page_text = self._ocr_joined_text(MISSION_CLAIM_AREA, "EpicPassRewardTabCheck")
            if not any(marker in page_text for marker in MISSION_TAB_MARKER_KEYWORDS):
                return True
            if timeout.reached():
                break
            self._sleep_if_supported(self.REWARD_TAB_POLL_INTERVAL_SECONDS)
        logger.warning(
            "EpicPass: mission tab markers still visible after switching to Rewards tab; aborting fail-closed"
        )
        return False

    def _enter_epic_pass_from_lobby(self) -> str:
        entry_box = self._find_lobby_entry()
        if entry_box is None:
            logger.info("EpicPass: lobby entry not visible, skip")
            return "missing"
        h, w = self.device.image.shape[:2] if self.device.image is not None else (720, 1280)
        click_area = _lobby_entry_click_area(entry_box, width=w, height=h)
        if not self._safe_click_area(click_area, "EpicPassEntry", surrounding_text=EPIC_PASS_TITLE):
            return "failed"
        clicks = 1
        timeout = Timer(self.LOBBY_ENTRY_TIMEOUT_SECONDS, count=0).start()
        retry_timer = Timer(self.LOBBY_ENTRY_RETRY_INTERVAL_SECONDS, count=0).start()
        confirm_timer = Timer(self.LOBBY_ENTRY_POST_CLICK_CONFIRM_SECONDS, count=0).start()
        while not timeout.reached() or not confirm_timer.reached():
            self.device.screenshot()
            if self._handle_popup_fail_closed() == "spend_blocked":
                return "failed"
            if self._is_on_epic_pass():
                return "entered"
            if (
                not timeout.reached()
                and clicks < self.MAX_LOBBY_ENTRY_CLICKS
                and retry_timer.reached()
                and self.is_in_main(interval=0)
            ):
                refreshed_box = self._find_lobby_entry()
                target_box = (
                    _lobby_entry_click_area(refreshed_box, width=w, height=h)
                    if refreshed_box is not None
                    else click_area
                )
                logger.info(
                    f"EpicPass: still in lobby after entry click, retrying "
                    f"({clicks + 1}/{self.MAX_LOBBY_ENTRY_CLICKS})"
                )
                if not self._safe_click_area(target_box, "EpicPassEntry", surrounding_text=EPIC_PASS_TITLE):
                    return "failed"
                clicks += 1
                retry_timer.reset()
                confirm_timer.reset()
        logger.warning("EpicPass: failed to confirm title anchor after clicking lobby entry")
        return "failed"

    def _return_to_lobby(self) -> bool:
        """Bounded fail-closed return to lobby. Never calls ``ui_goto`` or ``handle_popup_confirm``."""
        timeout = Timer(self.RETURN_TO_LOBBY_TIMEOUT_SECONDS, count=0).start()
        back_throttle = Timer(self.RETURN_TO_LOBBY_BACK_INTERVAL_SECONDS, count=0).clear()
        back_clicks = 0
        for _ in range(self.MAX_RETURN_TO_LOBBY_POLLS):
            if self.device.image is None:
                self.device.screenshot()

            if POPUP_CANCEL.match_template_color(self.device.image):
                popup_text = self._ocr_joined_text(POPUP_TEXT_AREA, "EpicPassReturnPopup")
                if not self._dismiss_cancel_popup_fail_closed(popup_text):
                    logger.warning("EpicPass: stop returning to lobby because POPUP_CANCEL remained visible")
                    return False
                continue

            if TOUCH_TO_CLOSE.match_template_color(self.device.image):
                popup_text = self._ocr_joined_text(POPUP_TEXT_AREA, "EpicPassReturnOverlay")
                if contains_forbidden_spend_text(popup_text):
                    logger.warning(f"EpicPass: stop returning to lobby on spend overlay ({popup_text})")
                    return False
                self.device.click(TOUCH_TO_CLOSE)
                self.device.screenshot()
                continue

            if self.is_in_main(interval=0):
                return True

            if timeout.reached() or back_clicks >= self.MAX_RETURN_TO_LOBBY_STEPS:
                break

            if back_throttle.reached():
                if BACK.match_template_color(self.device.image):
                    self.device.click(BACK)
                else:
                    self.device.click(BACK_FALLBACK_BUTTON)
                back_clicks += 1
                back_throttle.reset()
            self.device.screenshot()

        if self.device.image is not None and self.is_in_main(interval=0):
            return True
        logger.warning("EpicPass: timed out returning to lobby safely without calling POPUP_CONFIRM")
        return False

    def run_claim(self, *, now: datetime | None = None) -> bool:
        """Execute daily idempotent Epic Pass free claim flow.

        Returns:
            True if completed cleanly or safely skipped (unsupported lang / already checked / no entry).
            False on spend-guard abort or unexpected navigation failure.
        """
        if not is_epic_pass_language_supported(self.config):
            logger.info(
                f"EpicPass: unsupported language/server "
                f"(server.lang={server.lang}, ocr_lang={resolve_ocr_lang(self.config)}), skip"
            )
            return True

        if is_epic_pass_checked_today(self.config, now=now):
            logger.info("EpicPass: already checked today, skip")
            return True

        if self.device.image is None:
            self.device.screenshot()

        entered = self._is_on_epic_pass()
        if not entered:
            if not self.is_in_main(interval=0):
                logger.info("EpicPass: not on lobby or Epic Pass page, returning to lobby first")
                if not self._return_to_lobby() or not self.is_in_main(interval=0):
                    logger.warning("EpicPass: failed to reach lobby before searching Epic Pass entry")
                    return False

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
            ok, mission_claimed = self._claim_visible_in_area(
                MISSION_CLAIM_AREA, "Mission", tab="mission"
            )
            if not ok:
                return False

            # 2) Switch back to Rewards tab, wait for transition settle, and claim free tier rewards only.
            if not self._safe_click_area(REWARD_TAB_AREA, "EpicPassRewardTab", surrounding_text="奖励"):
                return False
            if not self._wait_for_reward_tab_ready():
                return False
            ok, reward_claimed = self._claim_visible_in_area(
                FREE_ROW_AREA, "FreeReward", tab="reward"
            )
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

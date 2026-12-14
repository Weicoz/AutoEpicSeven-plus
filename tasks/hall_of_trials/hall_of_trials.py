"""Run the seasonal Hall of Trials (Normal Mode, 0 stamina / 0 tickets).

Core invariants:
- Default disabled in template config (HallOfTrials.Scheduler.Enable = false).
- Normal mode only: never clicks Challenge Mode or any spending dialog.
- Idempotent per season: when SkipIfRanked is true and the current season
  already has a score/rank, skips battle and delays until the next season reset.
- Zero-cost baseline reward run: uses the existing preset team as-is (no gear
  or hero edits), ensures AUTO combat, waits for settlement, verifies score,
  and delays until the next season reset.
"""

from __future__ import annotations

import numpy as np

from module.base.button import ClickButton
from module.base.timer import Timer
from module.config import server
from module.logger import logger
from module.ocr.models import OCR_MODEL
from module.ocr.ocr import Ocr
from tasks.automaton_tower.assets.assets_automaton_tower import (
    AUTOMATON_TOWER_SPEED_1X,
    AUTOMATON_TOWER_SPEED_2X,
)
from tasks.base.assets.assets_base_page import BACK
from tasks.base.assets.assets_base_popup import POPUP_CANCEL, POPUP_CONFIRM
from tasks.base.page import page_combat_season
from tasks.base.season_countdown import (
    SeasonRemaining,
    compute_next_season_reset,
    parse_season_remaining,
)
from tasks.dungeon.assets.assets_dungeon_action import AUTO_COMBAT, COMBAT_RESULT_LEAVE
from tasks.dungeon.assets.assets_dungeon_state import (
    AUTO_COMBAT_EXIST,
    COMBAT_RESULT_CLEAR,
)
from tasks.dungeon.execute import detect_auto_combat_state
from tasks.hall_of_trials.assets.assets_hall_of_trials import (
    HALL_NO_RANK,
    HALL_NO_SCORE,
    HALL_OF_TRIALS_BATTLE_START,
    HALL_OF_TRIALS_CHECK,
    HALL_OF_TRIALS_CHOOSE_TEAM,
    HALL_OF_TRIALS_ENTRY,
    HALL_OF_TRIALS_PREPARE_CHECK,
    HALL_OF_TRIALS_RESULT_CHECK,
    HALL_OF_TRIALS_RESULT_CONFIRM,
    OCR_HALL_RANK_STATUS,
    OCR_HALL_SEASON_REMAINING,
)
from tasks.hall_of_trials.entry import HallOfTrialsEntry
from tasks.hall_of_trials.safety import (
    HALL_MODAL_OCR_AREA,
    classify_hall_rank_status,
    filter_modal_area_texts,
    inspect_hall_modal_safety,
    is_in_challenge_mode_zone,
    is_settlement_screen_text,
    pick_modal_cancel_box,
    pick_settlement_exit_box,
)


class HallOfTrials(HallOfTrialsEntry):
    """Deterministic zero-cost Hall of Trials Normal Mode automation."""

    ENTRY_TIMEOUT_SECONDS = 45
    PREPARE_TIMEOUT_SECONDS = 30
    BATTLE_TIMEOUT_SECONDS = 900
    SETTLEMENT_TIMEOUT_SECONDS = 45
    COMBAT_TOGGLE_INTERVAL_SECONDS = 2
    SEASON_CARDS_AREA = (280, 160, 1260, 680)
    SEASON_SWIPE_START = (1080, 420)
    SEASON_SWIPE_END = (420, 420)
    SEASON_MAX_SWIPES = 2
    SEASON_MISSING_STABLE_FRAMES = 3
    SEASON_MISSING_MIN_SECONDS = 1.0
    SEASON_SETTLE_MIN_SECONDS = 0.6
    SEASON_SETTLE_MAX_SECONDS = 1.5
    SEASON_SETTLE_DIFF_THRESHOLD = 3.0
    SEASON_SWIPE_DIFF_THRESHOLD = 5.0
    MODAL_OCR_AREA = HALL_MODAL_OCR_AREA
    HALL_REWARD_BLOCK_AREA = (900, 240, 1210, 365)
    RANK_READ_MAX_ATTEMPTS = 3
    START_MAX_ATTEMPTS = 5

    exit_reason: str | None = None
    season_remaining: SeasonRemaining | None = None

    def _unsupported(self) -> bool:
        if server.lang == "global_cn":
            return False
        logger.info(f"Hall of Trials: unsupported language={server.lang}, skip")
        return True

    def _skip_if_ranked(self) -> bool:
        return bool(getattr(self.config, "HallOfTrials_SkipIfRanked", True))

    def _use_auto_battle(self) -> bool:
        return bool(getattr(self.config, "HallOfTrials_UseAutoBattle", True))

    def _ensure_app_running(self) -> None:
        if self.device.app_is_running():
            return
        from tasks.login.login import Login

        Login(self.config, device=self.device).app_start()

    def _is_hall_main_page(self) -> bool:
        return (
            not self._is_hall_overlay()
            and self.appear(HALL_OF_TRIALS_CHECK, interval=0)
            and self.match_template_color(HALL_OF_TRIALS_CHOOSE_TEAM, threshold=30)
        )

    def _is_hall_prepare_page(self) -> bool:
        return (
            not self._is_hall_overlay()
            and self.match_template_color(HALL_OF_TRIALS_PREPARE_CHECK, threshold=20)
            and self.match_template_color(HALL_OF_TRIALS_BATTLE_START, threshold=30)
        )

    def _is_dimmed_hall_backdrop(self) -> bool:
        """Detect a live Hall screen dimmed behind an unrecognized modal overlay."""
        if self._is_hall_overlay():
            return False
        dimmed_prepare = self.appear(HALL_OF_TRIALS_PREPARE_CHECK, interval=0) and not self._is_hall_prepare_page()
        dimmed_main = self.appear(HALL_OF_TRIALS_CHECK, interval=0) and not self._is_hall_main_page()
        return dimmed_prepare or dimmed_main

    def _safe_click(self, button) -> bool:
        x1, y1, x2, y2 = button.button
        area = (int(x1), int(y1), int(x2), int(y2))
        if is_in_challenge_mode_zone(area):
            logger.error(f"Hall of Trials: blocked forbidden Challenge Mode click {button.name} at {area}")
            self.exit_reason = "blocked_challenge_mode"
            return False
        self.device.click(button)
        return True

    def _detect_ocr_boxes(self, area: tuple[int, int, int, int] | None = None) -> list[tuple[tuple[int, int, int, int], str]]:
        image = getattr(self.device, "image", None)
        if image is None or not hasattr(image, "shape"):
            return []
        h, w = image.shape[:2]
        ox, oy = 0, 0
        if area is not None:
            x1 = max(0, min(int(area[0]), w))
            y1 = max(0, min(int(area[1]), h))
            x2 = max(x1, min(int(area[2]), w))
            y2 = max(y1, min(int(area[3]), h))
            if x2 <= x1 or y2 <= y1:
                return []
            crop_img = image[y1:y2, x1:x2]
            ox, oy = x1, y1
        else:
            crop_img = image
        try:
            model = OCR_MODEL.get_by_lang(self._ocr_lang())
            results = model.detect_and_ocr(crop_img)
        except (RuntimeError, ValueError, OSError) as exc:
            logger.warning(f"Hall of Trials: OCR detection error: {exc}")
            return []
        boxes: list[tuple[tuple[int, int, int, int], str]] = []
        for item in results or ():
            xs = [int(p[0]) + ox for p in item.box]
            ys = [int(p[1]) + oy for p in item.box]
            boxes.append(((min(xs), min(ys), max(xs), max(ys)), str(item.ocr_text)))
        return boxes

    def _dismiss_unsafe_modal(
        self,
        boxes: list[tuple[tuple[int, int, int, int], str]],
        reason: str,
    ) -> str:
        logger.warning(f"Hall of Trials: intercepted unsafe modal ({reason}); cancelling safely")
        if self.appear(POPUP_CANCEL, interval=0):
            self.device.click(POPUP_CANCEL)
        else:
            cancel_box = pick_modal_cancel_box(boxes)
            if cancel_box is not None:
                self.device.click(ClickButton(cancel_box, name="HALL_MODAL_CANCEL"))
        self.exit_reason = f"blocked_{reason}"
        return reason

    def _check_and_dismiss_unsafe_popup(self, *, force_modal_ocr: bool = False) -> str | None:
        """Intercept any spending/unequipped modal (2-button or 3-button) and cancel safely.

        Returns the block reason (``"spending"`` / ``"unequipped"``) if an
        unsafe modal was detected, or ``None`` if no unsafe modal is visible.
        """
        has_modal_btn = self.appear(POPUP_CONFIRM, interval=0) or self.appear(POPUP_CANCEL, interval=0)
        if not has_modal_btn and not force_modal_ocr and not self._is_dimmed_hall_backdrop():
            return None
        boxes = self._detect_ocr_boxes(self.MODAL_OCR_AREA)
        reason = inspect_hall_modal_safety(filter_modal_area_texts(boxes, self.MODAL_OCR_AREA))
        if reason is None:
            return None
        return self._dismiss_unsafe_modal(boxes, reason)

    def _read_season_remaining(self) -> SeasonRemaining | None:
        image = getattr(self.device, "image", None)
        if image is None or not hasattr(image, "shape"):
            return None
        try:
            text = Ocr(
                OCR_HALL_SEASON_REMAINING,
                lang=self._ocr_lang(),
                name="HallOfTrialsSeasonRemaining",
            ).ocr_single_line(image)
        except (RuntimeError, ValueError, OSError) as exc:
            logger.warning(f"Hall of Trials: season countdown OCR error: {exc}")
            return None
        remaining = parse_season_remaining(text)
        if remaining is not None:
            self.season_remaining = remaining
            logger.info(
                f"Hall of Trials: season remaining {remaining.days}d {remaining.hours}h {remaining.minutes}m"
            )
        return remaining

    def _detect_rank_state(self) -> str:
        """Return ``'unranked'``, ``'ranked'``, or ``'unknown'`` on the main screen."""
        image = getattr(self.device, "image", None)
        if image is None or not hasattr(image, "shape"):
            return "unknown"
        no_rank_tmpl = HALL_NO_RANK.match_template_color(image, threshold=30)
        no_score_tmpl = HALL_NO_SCORE.match_template_color(image, threshold=30)
        if no_rank_tmpl or no_score_tmpl:
            return "unranked"
        rank_boxes = self._detect_ocr_boxes(OCR_HALL_RANK_STATUS.area)
        score_boxes = self._detect_ocr_boxes(self.HALL_REWARD_BLOCK_AREA)
        rank_text = " ".join(text.strip() for _, text in rank_boxes if text and text.strip())
        score_text = " ".join(text.strip() for _, text in score_boxes if text and text.strip())
        state = classify_hall_rank_status(
            rank_text,
            score_text,
            no_rank_template=no_rank_tmpl,
            no_score_template=no_score_tmpl,
        )
        logger.info(f"Hall of Trials: rank_state={state} (rank={rank_text!r}, record={score_text!r})")
        return state

    def _season_cards_strip(self):
        image = getattr(self.device, "image", None)
        if not hasattr(image, "shape") or len(image.shape) < 2:
            return None
        height, width = image.shape[:2]
        x1, y1, x2, y2 = self.SEASON_CARDS_AREA
        x1, y1 = max(0, x1), max(0, y1)
        x2, y2 = min(width, x2), min(height, y2)
        if x2 <= x1 or y2 <= y1:
            return None
        return image[y1:y2, x1:x2].copy()

    def _season_strip_diff(self, before, after) -> float | None:
        if before is None or after is None or before.shape != after.shape:
            return None
        diff = np.abs(before.astype(np.int16) - after.astype(np.int16))
        return float(np.mean(diff))

    def _season_strip_unchanged(self, before, after) -> bool:
        diff = self._season_strip_diff(before, after)
        return diff is not None and diff < self.SEASON_SWIPE_DIFF_THRESHOLD

    def _swipe_season_cards(self) -> None:
        drag = getattr(self.device, "drag", None)
        if callable(drag):
            drag(self.SEASON_SWIPE_START, self.SEASON_SWIPE_END, name="FindHallOfTrials")
            return
        self.device.swipe(
            self.SEASON_SWIPE_START,
            self.SEASON_SWIPE_END,
            duration=(0.3, 0.4),
            name="FindHallOfTrials",
        )

    def _click_hall_entry(self) -> bool:
        if not self.appear(HALL_OF_TRIALS_ENTRY, interval=2):
            return False
        x1, y1, x2, y2 = HALL_OF_TRIALS_ENTRY.button
        min_x, min_y, max_x, max_y = self.SEASON_CARDS_AREA
        image = getattr(self.device, "image", None)
        if hasattr(image, "shape") and len(image.shape) >= 2:
            height, width = image.shape[:2]
            min_x, min_y = max(0, min_x), max(0, min_y)
            max_x, max_y = min(width, max_x), min(height, max_y)
        x1 = max(min_x, min(int(x1), max_x - 1))
        y1 = max(min_y, min(int(y1), max_y - 1))
        x2 = max(x1 + 1, min(int(x2), max_x))
        y2 = max(y1 + 1, min(int(y2), max_y))
        target = ClickButton((x1, y1, x2, y2), name=HALL_OF_TRIALS_ENTRY.name)
        self.device.click(target)
        return True

    def _enter_hall(self) -> bool:
        """Navigate to Hall of Trials main page and dismiss any season-start modal."""
        logger.hr("Enter Hall of Trials", level=1)
        if self._is_hall_main_page() or self._is_hall_prepare_page():
            return True
        if not self._is_hall_overlay():
            self.ui_goto(page_combat_season, skip_first_screenshot=True)

        timeout = Timer(self.ENTRY_TIMEOUT_SECONDS, count=90).start()
        skip_first_screenshot = True
        entry_clicked = False
        season_miss_frames = 0
        season_miss_timer = Timer(self.SEASON_MISSING_MIN_SECONDS, count=0).clear()
        swipes_done = 0
        pre_swipe_strip = None
        settling_after_swipe = False
        settle_timer = Timer(self.SEASON_SETTLE_MIN_SECONDS, count=0).clear()
        settle_max_timer = Timer(self.SEASON_SETTLE_MAX_SECONDS, count=0).clear()
        settle_prev_strip = None

        while True:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.device.screenshot()

            if self._is_hall_main_page() or self._is_hall_prepare_page():
                return True

            if timeout.reached():
                logger.warning("Hall of Trials: entry timeout")
                self.exit_reason = "entry_timeout"
                return False

            if self._is_hall_overlay():
                self._handle_hall_entry()
                continue

            if self.ui_additional():
                season_miss_frames = 0
                season_miss_timer.clear()
                pre_swipe_strip = None
                settling_after_swipe = False
                continue

            if self.ui_page_appear(page_combat_season):
                if settling_after_swipe:
                    current_strip = self._season_cards_strip()
                    if current_strip is None:
                        if not settle_timer.reached():
                            continue
                    else:
                        frame_diff = self._season_strip_diff(settle_prev_strip, current_strip)
                        settle_prev_strip = current_strip
                        still = frame_diff is not None and frame_diff < self.SEASON_SETTLE_DIFF_THRESHOLD
                        if not (
                            still
                            or (frame_diff is None and settle_timer.reached())
                            or settle_max_timer.reached()
                        ):
                            continue
                    settling_after_swipe = False
                    settle_timer.clear()
                    settle_max_timer.clear()
                    settle_prev_strip = None

                if self._click_hall_entry():
                    entry_clicked = True
                    season_miss_frames = 0
                    season_miss_timer.clear()
                    pre_swipe_strip = None
                    continue

                if not entry_clicked:
                    current_strip = self._season_cards_strip()
                    if pre_swipe_strip is not None:
                        if self._season_strip_unchanged(pre_swipe_strip, current_strip):
                            self.exit_reason = "not_in_rotation"
                            logger.info("Hall of Trials: not in current season rotation")
                            return False
                        pre_swipe_strip = None
                    if not season_miss_timer.started():
                        season_miss_timer.start()
                    season_miss_frames += 1
                    if season_miss_frames >= self.SEASON_MISSING_STABLE_FRAMES and season_miss_timer.reached():
                        if swipes_done < self.SEASON_MAX_SWIPES:
                            pre_swipe_strip = current_strip
                            self._swipe_season_cards()
                            swipes_done += 1
                            season_miss_frames = 0
                            season_miss_timer.clear()
                            settling_after_swipe = True
                            settle_timer.reset()
                            settle_max_timer.reset()
                            settle_prev_strip = None
                            continue
                        self.exit_reason = "not_in_rotation"
                        logger.info("Hall of Trials: not in current season rotation")
                        return False

    def _enter_prepare(self, skip_first_screenshot: bool = True) -> bool:
        """Click Normal Mode '选择队伍' to open the preset team preparation page."""
        timeout = Timer(self.PREPARE_TIMEOUT_SECONDS, count=60).start()
        while True:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.device.screenshot()

            if self._is_hall_prepare_page():
                return True

            if timeout.reached():
                logger.warning("Hall of Trials: enter prepare timeout")
                self.exit_reason = "prepare_timeout"
                return False

            if self._is_hall_overlay():
                self._handle_hall_entry()
                continue

            if self._check_and_dismiss_unsafe_popup() is not None:
                return False

            if self._is_hall_main_page() and self.match_template_color(
                HALL_OF_TRIALS_CHOOSE_TEAM, interval=1, threshold=30
            ):
                if not self._safe_click(HALL_OF_TRIALS_CHOOSE_TEAM):
                    return False
                continue

            if self.ui_additional():
                continue

    def _run_battle(self, skip_first_screenshot: bool = True) -> str:
        """Start one zero-cost Normal Mode battle and wait for settlement.

        Uses immutable, non-resettable deadlines for both total battle time and
        post-battle settlement so unresponsive buttons can never loop forever.

        Returns:
            ``"settled"`` when combat completed and returned to Hall main page,
            ``"blocked"`` when an unsafe spending/unequipped modal was intercepted,
            ``"failed"`` on timeout or exhausted start retries.
        """
        total_deadline = Timer(self.BATTLE_TIMEOUT_SECONDS, count=0).start()
        settlement_deadline = Timer(self.SETTLEMENT_TIMEOUT_SECONDS, count=0).clear()
        start_requested = False
        start_attempts = 0
        start_retry = Timer(6, count=0).clear()
        auto_retry = Timer(self.COMBAT_TOGGLE_INTERVAL_SECONDS, count=0).clear()
        speed_retry = Timer(self.COMBAT_TOGGLE_INTERVAL_SECONDS, count=0).clear()
        settlement_retry = Timer(2, count=0).clear()
        settlement_seen = False

        while True:
            if skip_first_screenshot and getattr(self.device, "image", None) is not None:
                skip_first_screenshot = False
            else:
                skip_first_screenshot = False
                self.device.screenshot()

            if total_deadline.reached():
                logger.warning("Hall of Trials: battle timeout")
                self.exit_reason = "battle_timeout"
                return "failed"

            if settlement_deadline.started() and settlement_deadline.reached():
                logger.warning("Hall of Trials: settlement exit timeout")
                self.exit_reason = "settlement_timeout"
                return "failed"

            if self._is_hall_overlay():
                self._handle_hall_entry()
                continue

            if self._check_and_dismiss_unsafe_popup() is not None:
                return "blocked"

            if start_requested and self._is_hall_main_page():
                logger.info("Hall of Trials: returned to main screen after battle")
                return "settled"

            if self._is_hall_prepare_page():
                if not start_requested or start_retry.reached():
                    if start_attempts >= self.START_MAX_ATTEMPTS:
                        logger.warning(
                            f"Hall of Trials: battle start not accepted after {start_attempts} attempts"
                        )
                        self.exit_reason = "battle_start_failed"
                        return "failed"
                    logger.info("Hall of Trials: start Normal Mode battle with preset team")
                    if not self._safe_click(HALL_OF_TRIALS_BATTLE_START):
                        return "blocked"
                    start_requested = True
                    start_attempts += 1
                    start_retry.reset()
                continue

            if self.appear(HALL_OF_TRIALS_RESULT_CHECK, interval=0) or self.match_template_color(
                HALL_OF_TRIALS_RESULT_CONFIRM, threshold=30
            ):
                settlement_seen = True
                if not settlement_deadline.started():
                    settlement_deadline.start()
                if settlement_retry.reached():
                    if self._check_and_dismiss_unsafe_popup(force_modal_ocr=True) is not None:
                        return "blocked"
                    if self.match_template_color(HALL_OF_TRIALS_RESULT_CONFIRM, threshold=30) or self.appear(
                        HALL_OF_TRIALS_RESULT_CONFIRM, interval=0
                    ):
                        logger.info("Hall of Trials: confirm Result settlement")
                        if not self._safe_click(HALL_OF_TRIALS_RESULT_CONFIRM):
                            return "blocked"
                    settlement_retry.reset()
                continue

            if self.appear(COMBAT_RESULT_LEAVE, interval=0):
                settlement_seen = True
                if not settlement_deadline.started():
                    settlement_deadline.start()
                if settlement_retry.reached():
                    if self._check_and_dismiss_unsafe_popup(force_modal_ocr=True) is not None:
                        return "blocked"
                    logger.info("Hall of Trials: leave battle result")
                    self.device.click(COMBAT_RESULT_LEAVE)
                    settlement_retry.reset()
                continue

            if self.appear(COMBAT_RESULT_CLEAR, interval=0):
                settlement_seen = True
                if not settlement_deadline.started():
                    settlement_deadline.start()
                if settlement_retry.reached():
                    boxes = self._detect_ocr_boxes()
                    modal_block = inspect_hall_modal_safety(
                        filter_modal_area_texts(boxes, self.MODAL_OCR_AREA)
                    )
                    if modal_block is not None:
                        self._dismiss_unsafe_modal(boxes, modal_block)
                        return "blocked"
                    exit_box = pick_settlement_exit_box(boxes)
                    if exit_box is not None:
                        self.device.click(ClickButton(exit_box, name="HALL_SETTLEMENT_CONFIRM"))
                    else:
                        self.device.click(ClickButton((1060, 640, 1210, 682), name="HALL_SETTLEMENT_LEAVE"))
                    settlement_retry.reset()
                continue

            speed_2x = self.match_template_color(AUTOMATON_TOWER_SPEED_2X, threshold=30)
            speed_1x = self.match_template_color(AUTOMATON_TOWER_SPEED_1X, threshold=30)
            auto_state = detect_auto_combat_state(self.appear)
            in_battle_hud = (
                speed_1x
                or speed_2x
                or auto_state is not None
                or self.match_template_color(AUTO_COMBAT_EXIST, threshold=30)
            )
            if in_battle_hud:
                self.device.stuck_record_clear()
                if self._use_auto_battle():
                    if not speed_2x and speed_1x and speed_retry.reached():
                        logger.info("Hall of Trials: enable double speed")
                        self.device.click(AUTOMATON_TOWER_SPEED_1X)
                        speed_retry.reset()
                        continue
                    if auto_state is False and auto_retry.reached():
                        logger.info("Hall of Trials: enable automatic combat")
                        self.device.click(AUTO_COMBAT)
                        auto_retry.reset()
                        continue
                continue

            # Fallback: OCR-verified modal guard (modal region only!) + settlement exit.
            if start_requested and settlement_retry.reached():
                boxes = self._detect_ocr_boxes()
                modal_texts = filter_modal_area_texts(boxes, self.MODAL_OCR_AREA)
                modal_block = inspect_hall_modal_safety(modal_texts)
                if modal_block is not None:
                    self._dismiss_unsafe_modal(boxes, modal_block)
                    return "blocked"
                texts = [text for _, text in boxes]
                if is_settlement_screen_text(texts) or settlement_seen:
                    if not settlement_deadline.started():
                        settlement_deadline.start()
                    exit_box = pick_settlement_exit_box(boxes)
                    if exit_box is not None:
                        settlement_seen = True
                        logger.info("Hall of Trials: confirm battle settlement")
                        self.device.click(ClickButton(exit_box, name="HALL_SETTLEMENT_EXIT"))
                        settlement_retry.reset()
                        continue

            if self.ui_additional() or self.handle_network_error():
                continue

    RETURN_MAX_BACK_CLICKS = 8

    def _return_to_main(self) -> bool:
        timeout = Timer(30).start()
        back_clicks = 0
        while True:
            self.device.screenshot()
            if timeout.reached():
                return False
            if self._is_hall_overlay():
                self._handle_hall_entry()
                continue
            if self._check_and_dismiss_unsafe_popup() is not None:
                continue
            if self.is_in_main(interval=0):
                return True
            if self.ui_additional() or self.handle_network_error():
                continue
            if back_clicks < self.RETURN_MAX_BACK_CLICKS and self.match_template_color(
                BACK, interval=2, threshold=45
            ):
                self.device.click(BACK)
                back_clicks += 1

    def _schedule_next_run(self, *, season_done: bool) -> None:
        task_delay = getattr(self.config, "task_delay", None)
        if not callable(task_delay):
            return
        server_update = getattr(self.config, "Scheduler_ServerUpdate", "02:00")
        if season_done:
            next_reset = compute_next_season_reset(self.season_remaining, server_update)
            logger.info(f"Hall of Trials: season score confirmed, delay until next season reset {next_reset}")
            task_delay(target=next_reset)
            return
        if self.exit_reason == "not_in_rotation":
            logger.info("Hall of Trials: not in rotation, delay until next server update")
            task_delay(server_update=True)
            return
        if self.exit_reason and self.exit_reason.startswith("blocked_"):
            logger.warning(f"Hall of Trials: stopped safely ({self.exit_reason}), delay until next server update")
            task_delay(server_update=True)
            return
        logger.info("Hall of Trials: incomplete run, delay 60m before retry")
        task_delay(minute=60)

    def run(self) -> bool:
        """Execute one idempotent seasonal Hall of Trials run."""
        if self._unsupported():
            task_delay = getattr(self.config, "task_delay", None)
            if callable(task_delay):
                task_delay(server_update=True)
            return False

        self._ensure_app_running()
        if getattr(self.device, "image", None) is None:
            self.device.screenshot()

        self.exit_reason = None
        self.season_remaining = None
        season_done = False

        try:
            if not self._enter_hall():
                return False

            if self._is_hall_main_page():
                self._read_season_remaining()
                rank_state = "unknown"
                for attempt in range(self.RANK_READ_MAX_ATTEMPTS):
                    if attempt > 0:
                        self.device.screenshot()
                    rank_state = self._detect_rank_state()
                    if rank_state != "unknown":
                        break

                if rank_state == "ranked" and self._skip_if_ranked():
                    logger.info("Hall of Trials: season already ranked/scored; skip repeat run")
                    self.exit_reason = "already_ranked"
                    season_done = True
                    return True

                if rank_state == "unknown":
                    logger.warning("Hall of Trials: unable to confirm rank state safely; aborting")
                    self.exit_reason = "rank_unknown"
                    return False

                if not self._enter_prepare(skip_first_screenshot=True):
                    return False

            result = self._run_battle(skip_first_screenshot=True)
            if result == "settled":
                # Re-verify score state and refresh remaining countdown on main page.
                if self._is_hall_main_page():
                    if self.season_remaining is None:
                        self._read_season_remaining()
                    post_state = self._detect_rank_state()
                    if post_state == "ranked":
                        logger.info("Hall of Trials: post-battle score verified")
                    else:
                        logger.info(
                            f"Hall of Trials: battle settled (post_state={post_state}); "
                            "delaying to avoid infinite re-runs"
                        )
                season_done = True
                return True
            return False
        finally:
            if not self.is_in_main(interval=0):
                self._return_to_main()
            self._schedule_next_run(season_done=season_done)

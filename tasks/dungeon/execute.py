from module.base.button import ClickButton
from module.base.timer import Timer
from module.exception import RequestHumanTakeover
from module.logger import logger
from module.ocr.ocr import OcrWhiteLetterOnComplexBackground
from tasks.base.assets.assets_base_popup import (
    POPUP_CANCEL,
    POPUP_CONFIRM,
    TOUCH_TO_CLOSE,
)
from tasks.base.resource_scheduling import ResourceCoordinator
from tasks.dungeon.assets.assets_dungeon_action import (
    AUTO_COMBAT,
    AUTO_COMBAT_ENEMY_SELECT,
    COMBAT_RESULT_CONFIRM,
    COMBAT_RESULT_LEAVE,
    COMBAT_START,
)
from tasks.dungeon.assets.assets_dungeon_fast_combat import (
    FAST_COMBAT_LOCKED,
    FAST_COMBAT_OFF,
    FAST_COMBAT_ON,
    FAST_COMBAT_RESULT_CLOSE,
    FAST_COMBAT_WINDOW,
)
from tasks.dungeon.assets.assets_dungeon_popup import (
    LEIF_NOT_SELECTED,
    LEIF_SELECTED,
)
from tasks.dungeon.assets.assets_dungeon_state import (
    AUTO_COMBAT_EXIST,
    AUTO_COMBAT_SKILL_CLOSED,
    AUTO_COMBAT_SKILL_OPENED,
    COMBAT_RESULT_CLEAR,
    COMBAT_RESULT_FAILED,
    ENEMY_NUM_EXIST,
)
from tasks.dungeon.otherworld_core import contains_zero_spend_forbidden_keyword


def detect_auto_combat_state(appear):
    """Recognize an actionable battle HUD; missing HUD is not manual mode."""
    if any(appear(asset) for asset in (
            AUTO_COMBAT_ENEMY_SELECT, AUTO_COMBAT_SKILL_CLOSED, AUTO_COMBAT_SKILL_OPENED)):
        return True
    if appear(ENEMY_NUM_EXIST):
        return False
    return None


class CombatExecuteMixin:
    AUTO_COMBAT_ENTER_SECONDS = 2
    AUTO_COMBAT_CLICK_INTERVAL_SECONDS = 2
    AUTO_COMBAT_UNKNOWN_WARN_SECONDS = 15
    FAST_COMBAT_WAIT_TIMEOUT_SECONDS = 90
    ZERO_SPEND_POPUP_TEXT_AREA = (260, 110, 1020, 620)
    ZERO_SPEND_POPUP_CANCEL_TIMEOUT_SECONDS = 6
    ZERO_SPEND_POPUP_CANCEL_MAX_CLICKS = 3
    ZERO_SPEND_NO_HUD_OCR_SECONDS = 8
    ZERO_SPEND_NO_HUD_OCR_COUNT = 6

    def _ocr_zero_spend_popup_text(self) -> str:
        image = getattr(self.device, "image", None)
        if image is None:
            return ""
        ocr = OcrWhiteLetterOnComplexBackground(
            ClickButton(self.ZERO_SPEND_POPUP_TEXT_AREA, name="CombatZeroSpendPopup"),
            lang=self._ocr_lang(),
        )
        if hasattr(ocr, "detect_and_ocr"):
            results = ocr.detect_and_ocr(image)
            return " ".join(
                str(getattr(row, "ocr_text", "") or "").strip()
                for row in results
                if str(getattr(row, "ocr_text", "") or "").strip()
            )
        return str(ocr.ocr_single_line(image) or "").strip()

    def _detect_zero_spend_popup(self, *, check_ocr: bool = False) -> str | None:
        """Detect any resource-refill / cancelable / confirmable spend dialog fail-closed."""
        if self.appear(LEIF_SELECTED):
            return "leif_selected"
        if self.appear(LEIF_NOT_SELECTED):
            return "leif_not_selected"
        if self.appear(POPUP_CANCEL):
            return "popup_cancel"
        if self.appear(POPUP_CONFIRM):
            text = self._ocr_zero_spend_popup_text()
            if contains_zero_spend_forbidden_keyword(text):
                return f"popup_confirm_spend:{text}"
            return "popup_confirm_blocked"
        if check_ocr:
            text = self._ocr_zero_spend_popup_text()
            if contains_zero_spend_forbidden_keyword(text):
                return f"spend_keyword:{text}"
        return None

    def _has_zero_spend_popup_visible(self) -> bool:
        return (
            self.appear(POPUP_CANCEL)
            or self.appear(POPUP_CONFIRM)
            or self.appear(LEIF_SELECTED)
            or self.appear(LEIF_NOT_SELECTED)
        )

    def _dismiss_zero_spend_popup(self, reason: str) -> bool:
        """Cancel a spend/refill popup via POPUP_CANCEL only; never click POPUP_CONFIRM."""
        logger.warning(
            f"Combat: strict zero-spend guard blocked popup ({reason}); "
            "clicking POPUP_CANCEL if visible and aborting"
        )
        timeout = Timer(self.ZERO_SPEND_POPUP_CANCEL_TIMEOUT_SECONDS, count=0).start()
        for attempt in range(self.ZERO_SPEND_POPUP_CANCEL_MAX_CLICKS):
            if not self.appear(POPUP_CANCEL):
                return not self._has_zero_spend_popup_visible()
            self.device.click(POPUP_CANCEL)
            self.device.screenshot()
            if not self._has_zero_spend_popup_visible():
                return True
            if timeout.reached():
                break
            logger.warning(
                "Combat: zero-spend popup still visible after cancel attempt "
                f"{attempt + 1}/{self.ZERO_SPEND_POPUP_CANCEL_MAX_CLICKS}"
            )
        return False

    def _raise_if_zero_spend_popup_undismissed(self, reason: str, *, context: str = "Combat") -> None:
        if not self._dismiss_zero_spend_popup(reason):
            message = (
                f"{context}: strict zero-spend popup ({reason}) could not be dismissed "
                "without clicking POPUP_CONFIRM; human takeover required."
            )
            logger.critical(message)
            raise RequestHumanTakeover(message)

    def _is_fast_combat_locked(self) -> bool:
        return self.match_template_luma(FAST_COMBAT_LOCKED, similarity=self.COMBAT_CHECK_SIMILARITY)

    def _is_fast_combat_on(self) -> bool:
        return self.match_template_luma(FAST_COMBAT_ON, similarity=self.COMBAT_CHECK_SIMILARITY)

    def _is_fast_combat_off(self) -> bool:
        if self._is_fast_combat_locked():
            return True
        return self.match_template_luma(FAST_COMBAT_OFF, similarity=self.COMBAT_CHECK_SIMILARITY)

    def _is_repeat_combat_running(self) -> bool:
        if self._is_repeat_combat_running_window():
            return True
        if self._is_repeat_combat_over() or self._is_repeat_result_window():
            return False
        return self._has_repeat_combat_check()

    def _has_background_repeat_combat_check(self) -> bool:
        """
        Return whether the top-right background repeat marker is visible.

        This is a thin semantic wrapper around `_has_repeat_combat_check()`.
        The actual asset is the same, but callers that run before a new dungeon
        starts read much clearer when they talk about "background repeat
        combat" explicitly instead of the generic in-combat helper name.
        """
        return self._has_repeat_combat_check()

    def _detect_background_repeat_combat_state(self) -> str | None:
        """
        Detect whether an old background repeat-combat session still exists.

        Startup pre-check needs to care about more than just the "still
        running" marker:
        - `REPEAT_COMBAT_CHECK` means the old session is still running
        - `REPEAT_COMBAT_OVER` means the old session has already finished and
          is waiting for us to open the result
        - `SETTLEMENT_WINDOW_CHECK` identifies the shared detail/result window;
          `SETTLEMENT_INTERRUPT` distinguishes an active run from its result

        Treat all three as "there is already an old background combat state on
        screen", then let the dedicated watch/result logic finish the cleanup.
        """
        if self._is_repeat_combat_running_window():
            return "running"
        if self._is_repeat_result_window() or self._is_repeat_combat_over():
            return "result"
        if self._has_background_repeat_combat_check():
            return "running"
        return None


    def _ensure_fast_combat_state(self, enabled: bool) -> bool:
        if not self._combat_supports_fast_combat():
            return not enabled

        if self._is_fast_combat_locked():
            return not enabled

        if enabled:
            if self._is_fast_combat_on():
                return True
            if self._is_fast_combat_off() and self.interval_is_reached(
                FAST_COMBAT_OFF, interval=self.COMBAT_TOGGLE_INTERVAL_SECONDS
            ):
                logger.info("Combat: enable fast combat")
                self.device.click(FAST_COMBAT_OFF)
                self.interval_reset(FAST_COMBAT_OFF, interval=self.COMBAT_TOGGLE_INTERVAL_SECONDS)
            return False

        if self._is_fast_combat_off():
            return True
        if self._is_fast_combat_on() and self.interval_is_reached(
            FAST_COMBAT_OFF, interval=self.COMBAT_TOGGLE_INTERVAL_SECONDS
        ):
            logger.info("Combat: disable fast combat")
            self.device.click(FAST_COMBAT_OFF)
            self.interval_reset(FAST_COMBAT_OFF, interval=self.COMBAT_TOGGLE_INTERVAL_SECONDS)
        return False

    def _detect_auto_combat_state(self) -> bool | None:
        """Return the positively identified auto-combat state.

        ``True`` is deliberately based on several intermittent battle HUD
        elements instead of the auto button itself.  During skill animations
        every HUD element may disappear, so no match is an unknown state, not
        proof that auto combat is disabled.  ``False`` is only returned when
        an enemy-number target is visible during the player's actionable turn.
        """
        return detect_auto_combat_state(self.appear)

    def _run_normal_combat(
        self,
        completion_check,
        skip_first_screenshot=True,
        strict_zero_spend: bool = False,
    ) -> bool:
        """Run one foreground combat and return on a caller-owned page.

        Args:
            completion_check: Side-effect-free predicate for the page reached
                after leaving the battle result.
            strict_zero_spend: When True, never calls ``handle_popup_confirm``
                or ``_handle_dungeon_additional``; any refill/cancel/spend popup
                is dismissed via ``POPUP_CANCEL`` only and aborts fail-closed.

        Pages:
            in: combat prepare
            out: page recognized by ``completion_check``

        The only known ambiguous case is a manual battle against one elite
        enemy: it has neither an enemy-number marker nor a distinct auto-off
        asset.  The loop therefore keeps observing instead of blindly toggling
        AUTO_COMBAT, which could disable an already-running automatic battle
        during an ultimate animation.
        """
        logger.info("Combat: run normal foreground combat")
        stage = "prepare"
        start_pending = Timer(self.COMBAT_START_PENDING_SECONDS, count=0).clear()
        auto_enter = Timer(self.AUTO_COMBAT_ENTER_SECONDS, count=3).clear()
        auto_warning = Timer(
            self.AUTO_COMBAT_UNKNOWN_WARN_SECONDS,
            count=0,
        ).clear()
        no_hud_ocr_timer = Timer(
            self.ZERO_SPEND_NO_HUD_OCR_SECONDS,
            count=self.ZERO_SPEND_NO_HUD_OCR_COUNT,
        ).clear()
        battle_result_seen = False

        while 1:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.device.screenshot()

            if battle_result_seen and completion_check():
                logger.info("Combat: normal foreground combat completed")
                return True

            self._raise_if_package_full()

            if strict_zero_spend:
                popup_reason = self._detect_zero_spend_popup(check_ocr=False)
                if popup_reason is not None:
                    self._raise_if_zero_spend_popup_undismissed(popup_reason)
                    return False

            if self.appear(COMBAT_RESULT_FAILED):
                message = (
                    "Combat: foreground battle failed. "
                    "Please adjust the team before retrying."
                )
                logger.critical(message)
                raise RequestHumanTakeover(message)

            if self.appear(COMBAT_RESULT_CLEAR):
                battle_result_seen = True
                start_pending.clear()
                no_hud_ocr_timer.clear()
                if self.interval_is_reached(
                    COMBAT_RESULT_CLEAR,
                    interval=self.COMBAT_RESULT_INTERVAL_SECONDS,
                ):
                    logger.info("Combat: advance clear result")
                    self.device.click(COMBAT_RESULT_CLEAR)
                    self.interval_reset(
                        COMBAT_RESULT_CLEAR,
                        interval=self.COMBAT_RESULT_INTERVAL_SECONDS,
                    )
                continue

            if self.appear_then_click(
                COMBAT_RESULT_CONFIRM,
                interval=self.COMBAT_RESULT_INTERVAL_SECONDS,
            ):
                battle_result_seen = True
                start_pending.clear()
                no_hud_ocr_timer.clear()
                logger.info("Combat: confirm foreground battle rewards")
                continue

            if self.appear_then_click(
                COMBAT_RESULT_LEAVE,
                interval=self.COMBAT_RESULT_INTERVAL_SECONDS,
            ):
                battle_result_seen = True
                start_pending.clear()
                no_hud_ocr_timer.clear()
                logger.info("Combat: leave foreground battle")
                continue

            if stage == "prepare" and self._is_prepare_page():
                if not self._ensure_fast_combat_state(enabled=False):
                    continue
                if self.appear(
                    COMBAT_START,
                    interval=self.COMBAT_START_INTERVAL_SECONDS,
                ):
                    stamina_cost, stamina_cost_state = (
                        self._combat_stamina_cost_status()
                    )
                    if stamina_cost_state == "non_stamina":
                        normal_allowed = self._combat_stamina_click_allowed(
                            0, label="NormalCombat", non_stamina=True
                        )
                    elif stamina_cost_state == "unknown":
                        normal_allowed = self._combat_stamina_click_allowed(
                            None, label="NormalCombat", cost_unknown=True
                        )
                    else:
                        normal_allowed = self._combat_stamina_click_allowed(
                            stamina_cost, label="NormalCombat"
                        )
                    if not normal_allowed:
                        logger.info(
                            "Combat: stamina reserve floor blocks normal battle "
                            f"start (state={stamina_cost_state}), defer current round"
                        )
                        self._combat_stamina_deferred = True
                        if stamina_cost_state == "unknown":
                            self._combat_stamina_cost_unknown = True
                        return False
                    # A visible start control is the first potentially paying
                    # action. Persist invalidation before dispatch so a dropped
                    # acknowledgement or a crash cannot revive the pre-battle
                    # balance. Merely opening this loop must keep it valid.
                    invalidate_keys = (
                        ("stamina", "leif", "spectral_core")
                        if strict_zero_spend
                        else ("stamina", "leif")
                    )
                    ResourceCoordinator(self.config).invalidate(*invalidate_keys)
                    self.device.click(COMBAT_START)
                    logger.info("Combat: start normal foreground battle")
                    self._record_combat_stamina_spend(stamina_cost or 0)
                    stage = "battle"
                    start_pending.reset()
                    auto_enter.reset()
                    auto_warning.reset()
                    no_hud_ocr_timer.clear()
                    continue

            if stage == "battle":
                auto_state = self._detect_auto_combat_state()
                if auto_state is True:
                    auto_warning.reset()
                    start_pending.clear()
                    no_hud_ocr_timer.clear()
                    self.device.stuck_record_clear()
                    continue
                if auto_state is False:
                    auto_warning.reset()
                    start_pending.clear()
                    no_hud_ocr_timer.clear()
                    self.device.stuck_record_clear()
                    if auto_enter.reached() and self.interval_is_reached(
                        AUTO_COMBAT,
                        interval=self.AUTO_COMBAT_CLICK_INTERVAL_SECONDS,
                    ):
                        logger.info("Combat: enable automatic combat")
                        self.device.click_record_remove(AUTO_COMBAT)
                        self.device.click(AUTO_COMBAT)
                        self.interval_reset(
                            AUTO_COMBAT,
                            interval=self.AUTO_COMBAT_CLICK_INTERVAL_SECONDS,
                        )
                    continue

                if self.appear(AUTO_COMBAT_EXIST):
                    start_pending.clear()
                    no_hud_ocr_timer.clear()
                    self.device.stuck_record_clear()
                elif not battle_result_seen and not no_hud_ocr_timer.started():
                    no_hud_ocr_timer.start()

                if auto_warning.reached():
                    logger.warning(
                        "Combat: automatic-combat state is still ambiguous; "
                        "waiting for a positive HUD state"
                    )
                    auto_warning.reset()

                if start_pending.reached() and self._is_prepare_page():
                    logger.info("Combat: normal battle start pending timeout, retry")
                    stage = "prepare"
                    no_hud_ocr_timer.clear()
                    continue

            if strict_zero_spend:
                if self._handle_dungeon_network_error(interval=1):
                    continue
                has_popup_signal = (
                    self.appear(POPUP_CONFIRM)
                    or self.appear(POPUP_CANCEL)
                    or self.appear(TOUCH_TO_CLOSE)
                    or self.appear(LEIF_SELECTED)
                    or self.appear(LEIF_NOT_SELECTED)
                )
                in_start_pending = (
                    stage == "battle"
                    and start_pending.started()
                    and not start_pending.reached()
                )
                stuck_no_hud = (
                    stage == "battle"
                    and not battle_result_seen
                    and not self.appear(AUTO_COMBAT_EXIST)
                    and no_hud_ocr_timer.started()
                    and no_hud_ocr_timer.reached()
                )
                should_check_ocr = has_popup_signal or in_start_pending or stuck_no_hud
                popup_reason = self._detect_zero_spend_popup(check_ocr=should_check_ocr)
                if popup_reason is not None:
                    self._raise_if_zero_spend_popup_undismissed(popup_reason)
                    return False
            elif self._handle_dungeon_additional():
                continue

    def _run_fast_combat(self, skip_first_screenshot=True) -> bool:
        logger.info("Combat: run fast combat")
        planned_cost = getattr(self, "_stamina_pending_spend", None)
        wait_timeout = self.FAST_COMBAT_WAIT_TIMEOUT_SECONDS
        timeout = Timer(wait_timeout, count=240).start()
        result_wait_timeout = Timer(wait_timeout, count=0).clear()
        stage = "prepare"
        start_pending = Timer(self.COMBAT_START_PENDING_SECONDS, count=0).clear()
        prepare_confirm = Timer(0.4, count=2).clear()

        previous_stuck_timer = getattr(self.device, "stuck_timer", None)
        stuck_timer_swapped = False
        if (
            previous_stuck_timer is not None
            and getattr(previous_stuck_timer, "limit", 0) < wait_timeout + 5
        ):
            # 10x fast combat settlement can exceed the default 60s device stuck
            # guard without any click; widen stuck_timer temporarily while
            # result_wait_timeout enforces the exact 90s upper bound.
            self.device.stuck_timer = Timer(
                wait_timeout + 5, count=wait_timeout + 5
            ).start()
            stuck_timer_swapped = True

        try:
            while 1:
                if skip_first_screenshot:
                    skip_first_screenshot = False
                else:
                    self.device.screenshot()

                if timeout.reached() or (
                    result_wait_timeout.started() and result_wait_timeout.reached()
                ):
                    logger.warning("Combat: fast combat timeout")
                    return False

                self._raise_if_package_full()

                if self._handle_dungeon_additional():
                    timeout.reset()
                    continue

                if stage == "prepare":
                    if not self._ensure_fast_combat_state(enabled=True):
                        timeout.reset()
                        continue

                    if self.appear(COMBAT_START, interval=self.COMBAT_START_INTERVAL_SECONDS):
                        planned_valid = (
                            not isinstance(planned_cost, bool)
                            and planned_cost is not None
                        )
                        planned_int = 0
                        if planned_valid:
                            try:
                                planned_int = int(planned_cost)
                            except (TypeError, ValueError):
                                planned_valid = False
                            planned_valid = planned_valid and planned_int > 0
                        if planned_valid:
                            fast_allowed = self._combat_stamina_click_allowed(
                                planned_int, label="FastCombat"
                            )
                        else:
                            fast_allowed = self._combat_stamina_click_allowed(
                                None, label="FastCombat", cost_unknown=True
                            )
                        if not fast_allowed:
                            logger.info(
                                "Combat: stamina reserve floor blocks fast battle "
                                f"start (floor/current gate, "
                                f"planned_cost={planned_cost!r}), "
                                "defer current round"
                            )
                            self._combat_stamina_deferred = True
                            if not planned_valid:
                                self._combat_stamina_cost_unknown = True
                            return False
                        # Keep successful preparation reads until a start click is
                        # actually issued, including when no affordable run exists.
                        # Invalidate before the click, never after result handling.
                        ResourceCoordinator(self.config).invalidate("stamina", "leif")
                        self.device.click(COMBAT_START)
                        logger.info("Combat: start fast combat")
                        self._record_combat_stamina_spend(planned_int)
                        stage = "pending"
                        start_pending.reset()
                        result_wait_timeout.clear()
                        timeout.reset()
                        continue
                    continue

                if stage == "pending":
                    if self.appear_then_click(FAST_COMBAT_RESULT_CLOSE, interval=self.COMBAT_RESULT_INTERVAL_SECONDS):
                        stage = "result"
                        result_wait_timeout.reset()
                        timeout.reset()
                        continue

                    if self.appear(FAST_COMBAT_WINDOW) or self.appear(FAST_COMBAT_RESULT_CLOSE):
                        stage = "result"
                        result_wait_timeout.reset()
                        timeout.reset()
                        continue

                    if start_pending.reached() and self._is_prepare_page():
                        logger.info("Combat: fast combat start pending timeout, retry")
                        stage = "prepare"
                        timeout.reset()
                        continue
                    continue

                if stage == "result":
                    if self.appear_then_click(FAST_COMBAT_RESULT_CLOSE, interval=self.COMBAT_RESULT_INTERVAL_SECONDS):
                        result_wait_timeout.reset()
                        timeout.reset()
                        continue

                    if self.appear(FAST_COMBAT_WINDOW):
                        timeout.reset()
                        continue

                    if self._is_prepare_page():
                        if not prepare_confirm.started():
                            prepare_confirm.start()
                        elif prepare_confirm.reached():
                            logger.info("Combat: fast combat finished")
                            return True
                    else:
                        prepare_confirm.clear()
                    continue
        finally:
            if stuck_timer_swapped and previous_stuck_timer is not None:
                self.device.stuck_timer = previous_stuck_timer
                self.device.stuck_timer.reset()
            # Keep the prepared batch cost across prepare retries; only a
            # completed/aborted run clears it here.
            self._stamina_pending_spend = None

"""Run the monthly Automaton Tower on supported Chinese clients.

The tower is a combat-season activity, but its floor preparation and device
selection screens are separate from the normal dungeon graph.  Keep the
activity loop local so a battle result cannot be mistaken for a normal dungeon
result or start the next floor from the wrong page.
"""

from __future__ import annotations

if __name__ == "__main__":
    if not __package__:
        import sys
        from pathlib import Path as _Path

        sys.path[0] = str(_Path(__file__).resolve().parents[2])
    from dev_tools.testing.task_debug import run_step

    run_step("tasks.automaton_tower.automaton_tower", "AutomatonTower",
             "进入月塔并停在恢复的塔内画面，不开战。")
    raise SystemExit(0)

import re

import numpy as np

from module.base.button import ClickButton
from module.base.timer import Timer
from module.config import server
from module.exception import RequestHumanTakeover, SessionInterrupted
from module.execution_progress import report_task_progress
from module.logger import logger
from module.ocr.ocr import Ocr
from tasks.automaton_tower.assets.assets_automaton_tower import (
    AUTOMATON_TOWER_BATTLE_START,
    AUTOMATON_TOWER_CHECK,
    AUTOMATON_TOWER_CHOOSE_TEAM,
    AUTOMATON_TOWER_CLEAR,
    AUTOMATON_TOWER_CLEAR_RETURN,
    AUTOMATON_TOWER_DEVICE_CONFIRM,
    AUTOMATON_TOWER_ENTER,
    AUTOMATON_TOWER_ENTRY,
    AUTOMATON_TOWER_FLOOR_CHECK,
    AUTOMATON_TOWER_HERO_ADD,
    AUTOMATON_TOWER_LANDING_CHECK,
    AUTOMATON_TOWER_MANAGE_SEARCH,
    AUTOMATON_TOWER_MANAGE_TEAM,
    AUTOMATON_TOWER_NEXT_FLOOR,
    AUTOMATON_TOWER_PREPARE_CHECK,
    AUTOMATON_TOWER_SPEED_1X,
    AUTOMATON_TOWER_SPEED_2X,
    OCR_FLOOR_LIST,
    OCR_FLOOR_PREPARE,
)
from tasks.automaton_tower.assets.assets_automaton_tower_entry import (
    TOWER_CN_ACTIVE_ENTER,
    TOWER_DIFFICULTY_ENTER,
    TOWER_STAGE_CONFIRM,
)
from tasks.automaton_tower.assets.assets_automaton_tower_refill import (
    OCR_TOWER_LEAF_COST,
    OCR_TOWER_REFILL_AMOUNT,
    TOWER_FLOOR_STAMINA_ICON,
    TOWER_REFILL_STAMINA,
)
from tasks.automaton_tower.assets.assets_automaton_tower_settlement import (
    TOWER_CONQUER,
    TOWER_CONQUERED,
    TOWER_CONQUEST_NOTICE,
)
from tasks.automaton_tower.assets.assets_automaton_tower_stage import (
    OCR_TOWER_SELECTED_STAGE,
    TOWER_STAGE_1,
    TOWER_STAGE_2,
    TOWER_STAGE_3,
    TOWER_STAGE_4,
    TOWER_STAGE_5_SELECTED,
    TOWER_STAGE_5_UNSELECTED,
    TOWER_STAGE_SELECT_CHECK,
)
from tasks.automaton_tower.dead_hero_swap import (
    SWAP_MODAL_OCR_AREA,
    detect_dead_hero_slots,
    detect_swap_target_areas,
    filter_swap_modal_texts,
    inspect_swap_modal_safety,
    pick_next_dead_slot,
    pick_swap_modal_cancel_box,
    swap_slot_click_button,
)
from tasks.automaton_tower.difficulty import STAGE_ROWS, TowerDifficultyOcr
from tasks.automaton_tower.entry import AutomatonTowerEntry, AutomatonTowerFloorOcr
from tasks.automaton_tower.policy import ProfileError
from tasks.automaton_tower.profile_store import ProfileStore, StaminaSettings
from tasks.automaton_tower.stamina import (
    FLOOR_STAMINA,
    LEAF_STAMINA,
    REFILL_BUY,
    REFILL_SELECT_LEAF,
    FloorStamina,
    TowerStaminaOcr,
    read_leaf_balance,
    refill_selection,
)
from tasks.base.assets.assets_base_page import BACK
from tasks.base.assets.assets_base_popup import POPUP_CANCEL, POPUP_CONFIRM
from tasks.base.page import (
    page_combat_season,
)
from tasks.base.resource_bar import RESOURCE_BAR_LAYOUT_COMBAT
from tasks.base.season_countdown import (
    SeasonRemaining,
    compute_next_season_reset,
    compute_stamina_recovery_delay_minutes,
    parse_season_remaining,
)
from tasks.base.stamina_reserve import (
    evaluate_stamina_spend,
    local_now,
    log_stamina_decision,
    next_stamina_spendable_time,
    stamina_cost_unknown_decision,
    stamina_reserve_settings,
)
from tasks.dungeon.assets.assets_dungeon_action import AUTO_COMBAT, COMBAT_RESULT_LEAVE
from tasks.dungeon.assets.assets_dungeon_popup import LEIF_SELECTED
from tasks.dungeon.assets.assets_dungeon_state import (
    AUTO_COMBAT_EXIST,
    COMBAT_RESULT_CLEAR,
)
from tasks.dungeon.execute import detect_auto_combat_state
from tasks.knights.assets.assets_knights_world_boss_entry_resources import (
    WORLD_BOSS_NO_STAMINA as STAMINA_DIALOG,
)
from tasks.knights.assets.assets_knights_world_boss_entry_resources import (
    WORLD_BOSS_STAMINA_CANCEL as STAMINA_CANCEL,
)

STAGE_BUTTONS = {
    1: TOWER_STAGE_1,
    2: TOWER_STAGE_2,
    3: TOWER_STAGE_3,
    4: TOWER_STAGE_4,
    5: TOWER_STAGE_5_UNSELECTED,
}
STAGE_ROW_Y_RANGES = {
    1: (175, 255),
    2: (255, 335),
    3: (335, 415),
    4: (415, 495),
    5: (495, 575),
}


class AutomatonTower(AutomatonTowerEntry):
    """Complete all currently unlocked floors in the monthly tower."""

    FLOOR_TIMEOUT_SECONDS = 45
    BATTLE_TIMEOUT_SECONDS = 900
    START_MAX_ATTEMPTS = 5
    RETURN_MAX_BACK_CLICKS = 8
    DEAD_SWAP_TIMEOUT_SECONDS = 45
    DEAD_SWAP_OPEN_TIMEOUT_SECONDS = 8
    DEAD_SWAP_TARGET_WAIT_SECONDS = 2.5
    DEAD_SWAP_SETTLE_WAIT_SECONDS = 2.5
    DEAD_SWAP_MAX_SCROLLS = 12
    DEAD_SWAP_MAX_SWAPS = 8
    ROSTER_SCROLL_START = (1100, 480)
    ROSTER_SCROLL_END = (1100, 395)
    COMBAT_TOGGLE_INTERVAL_SECONDS = 2
    REFILL_TIMEOUT_SECONDS = 12
    STAMINA_CANCEL_TIMEOUT_SECONDS = 5
    DEVICE_SELECT_POINT = (270, 320)
    SEASON_CARDS_AREA = (280, 160, 1260, 680)
    SEASON_SWIPE_START = (1080, 420)
    SEASON_SWIPE_END = (420, 420)
    SEASON_MAX_SWIPES = 2
    SEASON_MISSING_STABLE_FRAMES = 3
    SEASON_MISSING_MIN_SECONDS = 1.0
    SEASON_SETTLE_MIN_SECONDS = 0.6
    _selecting_device = False
    SEASON_SETTLE_MAX_SECONDS = 1.5
    SEASON_SETTLE_DIFF_THRESHOLD = 3.0
    SEASON_SWIPE_DIFF_THRESHOLD = 5.0
    SEASON_REMAINING_AREA = ClickButton((24, 566, 210, 612), name="TOWER_SEASON_REMAINING")
    STAGE_SELECT_HEADER_RE = re.compile(r"第\s*([1-5])\s*阶[段段]?")
    STAGE_SELECT_MAX_ATTEMPTS = 5
    stamina_settings = StaminaSettings()
    difficulty = "current"
    _leaf_refill_pending = False
    exit_reason: str | None = None
    season_remaining: SeasonRemaining | None = None
    stamina_missing: int | None = None

    def _target_stage(self) -> int:
        raw = getattr(self.config, "AutomatonTower_TargetStage", 0)
        if type(raw) is bool:
            return 0
        try:
            stage = int(raw)
        except (TypeError, ValueError):
            return 0
        return stage if 1 <= stage <= 5 else 0

    def _auto_replace_dead_hero_enabled(self) -> bool:
        return bool(getattr(self.config, "AutomatonTower_AutoReplaceDeadHero", False))

    def _smart_device_preset(self) -> str:
        raw = getattr(self.config, "AutomatonTower_SmartDevicePreset", "none")
        return raw if isinstance(raw, str) and raw in ("none", "violet_front") else "none"

    def _detect_dead_hero_slots(self) -> list[int]:
        return detect_dead_hero_slots(getattr(self.device, "image", None))

    def _detect_swap_target_areas(self) -> dict[int, tuple[int, int, int, int]]:
        return detect_swap_target_areas(getattr(self.device, "image", None))

    def _detect_swap_target_slots(self) -> list[int]:
        return sorted(self._detect_swap_target_areas().keys())

    def _scroll_roster_next(self) -> None:
        drag = getattr(self.device, "drag", None)
        if callable(drag):
            drag(
                self.ROSTER_SCROLL_START,
                self.ROSTER_SCROLL_END,
                name="AutomatonTowerRosterScroll",
            )
            return
        self.device.swipe(
            self.ROSTER_SCROLL_START,
            self.ROSTER_SCROLL_END,
            duration=(0.25, 0.35),
            name="AutomatonTowerRosterScroll",
        )

    def _advance_roster_candidate(self, deadline: Timer) -> bool:
        """Scroll roster by one step and briefly wait for HERO_ADD to settle."""
        self._scroll_roster_next()
        settle = Timer(0.8).start()
        while True:
            self.device.screenshot()
            if self._check_unsafe_swap_popup() is not None:
                return False
            if (
                self.match_template_color(AUTOMATON_TOWER_HERO_ADD, threshold=30)
                or settle.reached()
                or deadline.reached()
            ):
                return True

    def _ensure_battle_start_ready(self, deadline: Timer) -> bool:
        """Collapse the Manage Team drawer if it occludes BATTLE_START after swapping."""
        if self.match_template_color(AUTOMATON_TOWER_BATTLE_START, threshold=30) or not self.match_template_color(
            AUTOMATON_TOWER_MANAGE_SEARCH, threshold=30
        ):
            return True
        close_wait = Timer(4.0).start()
        close_retry = Timer(1.5, count=0).clear()
        while not close_wait.reached() and not deadline.reached():
            if self._check_unsafe_swap_popup() is not None:
                return False
            if (
                not self.match_template_color(AUTOMATON_TOWER_MANAGE_SEARCH, threshold=30)
                and self.match_template_color(AUTOMATON_TOWER_BATTLE_START, threshold=30)
            ):
                return True
            if close_retry.reached() and self.match_template_color(AUTOMATON_TOWER_MANAGE_TEAM, threshold=30):
                logger.info("Automaton Tower: collapse Manage Team drawer to expose BATTLE_START")
                self.device.click(AUTOMATON_TOWER_MANAGE_TEAM)
                close_retry.reset()
            self.device.screenshot()
        return self.match_template_color(AUTOMATON_TOWER_BATTLE_START, threshold=30)

    def _is_dimmed_prepare_backdrop(self) -> bool:
        if self._is_stamina_dialog():
            return True
        dimmed_prepare = self.appear(AUTOMATON_TOWER_PREPARE_CHECK, interval=0) and not self.match_template_color(
            AUTOMATON_TOWER_PREPARE_CHECK, threshold=25
        )
        dimmed_start = self.appear(AUTOMATON_TOWER_BATTLE_START, interval=0) and not self.match_template_color(
            AUTOMATON_TOWER_BATTLE_START, threshold=30
        )
        dimmed_manage = self.appear(AUTOMATON_TOWER_MANAGE_TEAM, interval=0) and not self.match_template_color(
            AUTOMATON_TOWER_MANAGE_TEAM, threshold=20
        )
        return dimmed_prepare or dimmed_start or dimmed_manage

    def _detect_swap_modal_ocr_boxes(
        self, area: tuple[int, int, int, int] = SWAP_MODAL_OCR_AREA
    ) -> list[tuple[tuple[int, int, int, int], str]]:
        image = getattr(self.device, "image", None)
        if image is None or not hasattr(image, "shape"):
            return []
        h, w = image.shape[:2]
        x1 = max(0, min(int(area[0]), w))
        y1 = max(0, min(int(area[1]), h))
        x2 = max(x1, min(int(area[2]), w))
        y2 = max(y1, min(int(area[3]), h))
        if x2 <= x1 or y2 <= y1:
            return []
        target = image[y1:y2, x1:x2]
        from module.ocr.models import OCR_MODEL

        try:
            results = OCR_MODEL.get_by_lang(self._ocr_lang()).detect_and_ocr(target)
        except (RuntimeError, ValueError, OSError) as exc:
            logger.warning(f"Automaton Tower: swap modal OCR unavailable: {exc}")
            return []
        boxes: list[tuple[tuple[int, int, int, int], str]] = []
        for item in results or ():
            pts = item.box
            xs = [int(pt[0]) + x1 for pt in pts]
            ys = [int(pt[1]) + y1 for pt in pts]
            boxes.append(((min(xs), min(ys), max(xs), max(ys)), str(item.ocr_text)))
        return boxes

    def _dismiss_unsafe_swap_modal(
        self,
        boxes: list[tuple[tuple[int, int, int, int], str]],
        matched_keyword: str,
    ) -> None:
        """Close an unsafe revive/spending modal via left-side Cancel only and verify closure."""
        logger.warning(
            f"Automaton Tower: blocked unsafe revive/spending modal ({matched_keyword}); cancelling safely"
        )
        self.exit_reason = "dead_hero_swap_blocked"
        close_deadline = Timer(5.0).start()
        cancel_retry = Timer(1.5, count=0).clear()
        cur_boxes = boxes
        first_frame = True
        while not close_deadline.reached():
            if not first_frame:
                self.device.screenshot()
                popup_visible = self.appear(POPUP_CANCEL, interval=0) or self.appear(POPUP_CONFIRM, interval=0)
                if not popup_visible and not self._is_dimmed_prepare_backdrop():
                    return
                cur_boxes = self._detect_swap_modal_ocr_boxes(SWAP_MODAL_OCR_AREA)
                modal_texts = filter_swap_modal_texts(cur_boxes, SWAP_MODAL_OCR_AREA)
                if inspect_swap_modal_safety(modal_texts) is None:
                    return
            first_frame = False

            if cancel_retry.reached():
                if self.appear(POPUP_CANCEL, interval=0):
                    self.device.click(POPUP_CANCEL)
                    cancel_retry.reset()
                else:
                    cancel_box = pick_swap_modal_cancel_box(cur_boxes, SWAP_MODAL_OCR_AREA)
                    if cancel_box is not None:
                        self.device.click(ClickButton(cancel_box, name="AUTOMATON_TOWER_SWAP_MODAL_CANCEL"))
                        cancel_retry.reset()
        logger.warning("Automaton Tower: unsafe modal closure not confirmed before 5s deadline")

    def _check_unsafe_swap_popup(self) -> str | None:
        if server.lang != "global_cn":
            return None
        popup_visible = self.appear(POPUP_CANCEL, interval=0) or self.appear(POPUP_CONFIRM, interval=0)
        if not popup_visible and not self._is_dimmed_prepare_backdrop():
            return None
        boxes = self._detect_swap_modal_ocr_boxes(SWAP_MODAL_OCR_AREA)
        modal_texts = filter_swap_modal_texts(boxes, SWAP_MODAL_OCR_AREA)
        matched = inspect_swap_modal_safety(modal_texts)
        if matched is not None:
            self._dismiss_unsafe_swap_modal(boxes, matched)
            return matched
        return None

    def _replace_dead_heroes(self, skip_first_screenshot: bool = True) -> bool:
        """Replace all 0% HP fallen heroes from the right-hand roster without reviving.

        Never spends Stigma, Skystone, or Leifs; cancels and aborts on any
        revive/spending modal. Uses an immutable deadline and bounded scroll/swap caps.
        """
        if server.lang != "global_cn":
            self.exit_reason = "dead_hero_swap_failed"
            return False

        deadline = Timer(self.DEAD_SWAP_TIMEOUT_SECONDS).start()
        open_deadline = Timer(self.DEAD_SWAP_OPEN_TIMEOUT_SECONDS).start()
        open_retry = Timer(2, count=0).clear()
        scrolls = 0
        swaps = 0

        # Phase 1: open Manage Team drawer and confirm search header anchor.
        while True:
            if skip_first_screenshot and self.device.image is not None:
                skip_first_screenshot = False
            else:
                skip_first_screenshot = False
                self.device.screenshot()

            if self._check_unsafe_swap_popup() is not None:
                return False
            if self.match_template_color(AUTOMATON_TOWER_MANAGE_SEARCH, threshold=30):
                break
            if deadline.reached() or open_deadline.reached():
                logger.warning("Automaton Tower: manage team drawer did not open before deadline")
                self.exit_reason = "dead_hero_swap_failed"
                return False
            if open_retry.reached() and self.match_template_color(AUTOMATON_TOWER_MANAGE_TEAM, threshold=30):
                logger.info("Automaton Tower: open Manage Team drawer to replace fallen hero")
                self.device.click(AUTOMATON_TOWER_MANAGE_TEAM)
                open_retry.reset()

        # Phase 2: closed-loop swap per fallen slot.
        while not deadline.reached():
            if self._check_unsafe_swap_popup() is not None:
                return False

            dead_slots = self._detect_dead_hero_slots()
            if not dead_slots:
                if not self._ensure_battle_start_ready(deadline):
                    if self.exit_reason != "dead_hero_swap_blocked":
                        self.exit_reason = "dead_hero_swap_failed"
                    return False
                logger.info(f"Automaton Tower: all fallen heroes replaced (swaps={swaps}, scrolls={scrolls})")
                return True

            if swaps >= self.DEAD_SWAP_MAX_SWAPS:
                logger.warning(
                    f"Automaton Tower: dead hero swap cap reached (dead_slots={dead_slots}, swaps={swaps})"
                )
                self.exit_reason = "dead_hero_swap_failed"
                return False

            if not self.match_template_color(AUTOMATON_TOWER_MANAGE_SEARCH, threshold=30):
                if open_retry.reached() and self.match_template_color(AUTOMATON_TOWER_MANAGE_TEAM, threshold=30):
                    self.device.click(AUTOMATON_TOWER_MANAGE_TEAM)
                    open_retry.reset()
                self.device.screenshot()
                continue

            target_slot = pick_next_dead_slot(dead_slots)
            if target_slot is None:
                return True
            if not self.match_template_color(AUTOMATON_TOWER_HERO_ADD, threshold=30):
                if scrolls >= self.DEAD_SWAP_MAX_SCROLLS:
                    logger.warning(
                        f"Automaton Tower: no addable roster candidate found after {scrolls} scrolls"
                    )
                    self.exit_reason = "dead_hero_swap_failed"
                    return False
                scrolls += 1
                if not self._advance_roster_candidate(deadline):
                    return False
                continue

            logger.info(f"Automaton Tower: select roster candidate for fallen slot {target_slot}")
            self.device.click(AUTOMATON_TOWER_HERO_ADD)

            # Wait up to DEAD_SWAP_TARGET_WAIT_SECONDS for target slot swap circle.
            target_wait = Timer(self.DEAD_SWAP_TARGET_WAIT_SECONDS).start()
            matched_target_area: tuple[int, int, int, int] | None = None
            while not deadline.reached():
                self.device.screenshot()
                if self._check_unsafe_swap_popup() is not None:
                    return False
                target_areas = self._detect_swap_target_areas()
                if target_slot in target_areas:
                    matched_target_area = target_areas[target_slot]
                    break
                if target_wait.reached():
                    break

            if deadline.reached():
                break

            if matched_target_area is None:
                if scrolls >= self.DEAD_SWAP_MAX_SCROLLS:
                    logger.warning(
                        f"Automaton Tower: swap target unavailable after {scrolls} scrolls (slot={target_slot})"
                    )
                    self.exit_reason = "dead_hero_swap_failed"
                    return False
                scrolls += 1
                if not self._advance_roster_candidate(deadline):
                    return False
                continue

            logger.info(f"Automaton Tower: replace fallen hero in slot {target_slot} (swap #{swaps + 1})")
            self.device.click(swap_slot_click_button(target_slot, matched_area=matched_target_area))
            swaps += 1

            # Wait up to DEAD_SWAP_SETTLE_WAIT_SECONDS for swap targets to clear.
            settle_wait = Timer(self.DEAD_SWAP_SETTLE_WAIT_SECONDS).start()
            while not deadline.reached():
                self.device.screenshot()
                if self._check_unsafe_swap_popup() is not None:
                    return False
                if not self._detect_swap_target_slots():
                    break
                if settle_wait.reached():
                    break

            if deadline.reached():
                break

            remaining_dead = self._detect_dead_hero_slots()
            if not remaining_dead:
                if not self._ensure_battle_start_ready(deadline):
                    if self.exit_reason != "dead_hero_swap_blocked":
                        self.exit_reason = "dead_hero_swap_failed"
                    return False
                logger.info(f"Automaton Tower: all fallen heroes replaced (swaps={swaps}, scrolls={scrolls})")
                return True

            # Either another fallen slot remains (must advance roster to avoid re-picking
            # the hero just placed) or this candidate failed to clear target_slot (already
            # in team or also 0% HP). Advance one roster step before the next attempt.
            if scrolls >= self.DEAD_SWAP_MAX_SCROLLS:
                logger.warning(
                    f"Automaton Tower: roster scroll limit reached with remaining dead_slots={remaining_dead}"
                )
                self.exit_reason = "dead_hero_swap_failed"
                return False
            scrolls += 1
            if not self._advance_roster_candidate(deadline):
                return False

        logger.warning("Automaton Tower: dead hero replacement timed out")
        self.exit_reason = "dead_hero_swap_failed"
        return False

    def _is_stage_select_page(self) -> bool:
        return (
            server.lang == "global_cn"
            and not self._is_entry_overlay()
            and self.appear(TOWER_STAGE_SELECT_CHECK, interval=0)
        )

    def _detect_selected_stage(self) -> int | None:
        image = getattr(self.device, "image", None)
        if image is None or not hasattr(image, "shape"):
            return None

        stage5_selected = (
            server.lang == "global_cn"
            and TOWER_STAGE_5_SELECTED.match_template_color(image, threshold=20)
        )
        if stage5_selected:
            return 5

        stage5_unselected = (
            server.lang == "global_cn"
            and TOWER_STAGE_5_UNSELECTED.match_template_color(image, threshold=20)
        )

        # Primary: read the central stage title ("第4阶段" / "第5阶段").
        ocr_stage: int | None = None
        if server.lang == "global_cn":
            text = Ocr(
                OCR_TOWER_SELECTED_STAGE,
                lang=self._ocr_lang(),
                name="AutomatonTowerSelectedStage",
            ).ocr_single_line(image)
            match = self.STAGE_SELECT_HEADER_RE.search(text or "")
            if match is not None:
                ocr_stage = int(match.group(1))
        if ocr_stage is not None:
            if ocr_stage == 5 and stage5_unselected:
                return None
            return ocr_stage

        # Fallback: golden right-edge selection glow on rows 1..5.
        highlighted = []
        for stage, (y1, y2) in STAGE_ROW_Y_RANGES.items():
            patch = image[y1:y2, 1220:1255]
            if patch.size == 0:
                continue
            glow = ((patch[:, :, 0] > 40) & (patch[:, :, 1] > 35)).mean()
            if glow >= 0.12:
                highlighted.append(stage)
        if len(highlighted) == 1:
            if highlighted[0] == 5 and stage5_unselected:
                return None
            return highlighted[0]
        return None

    def _select_target_stage(self, target_stage: int, attempts: int) -> tuple[str, int]:
        """Ensure ``target_stage`` (1..5) is selected before clicking Enter.

        Returns:
            ``("ready", attempts)`` when selected or not applicable,
            ``("pending", attempts)`` while waiting/retrying selection,
            ``("failed", attempts)`` when bounded retries are exhausted.
        """
        if target_stage not in STAGE_BUTTONS or not self._is_stage_select_page():
            return "ready", attempts
        selected = self._detect_selected_stage()
        if selected == target_stage:
            logger.info(f"Automaton Tower: stage {target_stage} selected")
            return "ready", attempts
        button = STAGE_BUTTONS[target_stage]
        if self.interval_is_reached(button, interval=1):
            if attempts >= self.STAGE_SELECT_MAX_ATTEMPTS:
                logger.warning(
                    f"Automaton Tower: stage {target_stage} not confirmed after "
                    f"{attempts} attempts (last={selected}); stopping safely"
                )
                self.exit_reason = "stage_select_failed"
                return "failed", attempts
            logger.info(f"Automaton Tower: switch stage {selected} -> {target_stage}")
            self.device.click(button)
            self.interval_reset(button, interval=1)
            attempts += 1
        return "pending", attempts

    def _read_season_remaining(self) -> SeasonRemaining | None:
        image = getattr(self.device, "image", None)
        if image is None or not hasattr(image, "shape"):
            return None
        try:
            text = Ocr(
                self.SEASON_REMAINING_AREA,
                lang=self._ocr_lang(),
                name="AutomatonTowerSeasonRemaining",
            ).ocr_single_line(image)
        except (RuntimeError, ValueError, OSError) as exc:
            logger.warning(f"Automaton Tower: season countdown OCR error: {exc}")
            return None
        remaining = parse_season_remaining(text)
        if remaining is not None:
            self.season_remaining = remaining
            logger.info(
                f"Automaton Tower: season remaining {remaining.days}d {remaining.hours}h {remaining.minutes}m"
            )
        return remaining

    def _schedule_next_run(self, *, success: bool, stamina_stop: bool) -> None:
        task_delay = getattr(self.config, "task_delay", None)
        if not callable(task_delay):
            return
        server_update = getattr(self.config, "Scheduler_ServerUpdate", "02:00")
        if success:
            next_reset = compute_next_season_reset(self.season_remaining, server_update)
            logger.info(f"Automaton Tower: conquered, delay until next season reset {next_reset}")
            task_delay(target=next_reset)
            return
        if stamina_stop:
            deferred_target = getattr(self, "stamina_reserve_deferred_at", None)
            if deferred_target is not None:
                logger.info(
                    "Automaton Tower: stamina insufficient (0 skystone / reserve floor "
                    f"respected), delay until reserve allows spending at {deferred_target}"
                )
                task_delay(target=deferred_target)
                return
            delay_minutes = compute_stamina_recovery_delay_minutes(self.stamina_missing)
            logger.info(
                f"Automaton Tower: stamina insufficient (0 skystone / leaf reserve respected), "
                f"delay {delay_minutes}m for natural recovery"
            )
            task_delay(minute=delay_minutes)
            return
        if self.exit_reason == "not_in_rotation":
            logger.info("Automaton Tower: not in rotation, delay until next server update")
            task_delay(server_update=True)
            return
        logger.info("Automaton Tower: run incomplete, delay 60m before retry")
        task_delay(minute=60)

    def _unsupported(self) -> bool:
        if server.lang in ("cn", "global_cn"):
            return False
        logger.info(f"Automaton Tower: unsupported language={server.lang}, skip")
        return True

    def _ensure_app_running(self) -> None:
        if self.device.app_is_running():
            return
        from tasks.login.login import Login

        Login(self.config, device=self.device).app_start()

    def _is_tower_page(self) -> bool:
        return (
            not self._is_entry_overlay()
            and self.appear(AUTOMATON_TOWER_CHECK, interval=0)
            and (
                self._is_cn_active_landing()
                or self.appear(AUTOMATON_TOWER_LANDING_CHECK, interval=0)
                or self._is_difficulty_page()
            )
        )

    def _is_floor_page(self) -> bool:
        # The floor label is dynamic (for example, ``第 10 层``), so its
        # template is not a reliable page identity once the number grows to
        # two digits.  The choose-team control is fixed to the floor-list
        # page and is absent from the preparation page, which makes it a
        # stable positive fallback for every unlocked floor.
        return not self._is_entry_overlay() and (
            self.appear(AUTOMATON_TOWER_FLOOR_CHECK, interval=0)
            or self.appear(AUTOMATON_TOWER_CHOOSE_TEAM, interval=0)
        )

    def _is_stamina_dialog(self) -> bool:
        return self.match_template_color(STAMINA_DIALOG, threshold=30)

    def _is_floor_clear(self) -> bool:
        return self.appear(AUTOMATON_TOWER_CLEAR, interval=0) and (
            self.appear(AUTOMATON_TOWER_NEXT_FLOOR, interval=0)
            or self._settlement_state() == "conquer"
        )

    def _tower_stamina(self) -> int | None:
        result = self.inspect_resource_bar_status(
            RESOURCE_BAR_LAYOUT_COMBAT, "AutomatonTower", log_result=False,
        )
        stamina = (result.final or {}).get("stamina")
        return stamina.value if stamina is not None else None

    def _read_stamina_text(self, button, anchor) -> str:
        return TowerStaminaOcr(button, lang=self._ocr_lang()).read_at(self.device.image, anchor.button_offset)

    def _floor_stamina(self, current: int | None) -> FloorStamina | None:
        image = self.device.image
        # Ordinary dungeon preparation also has a stamina icon and a start
        # button. A tower floor label must bind this quote to the tower.
        if (current is None or image.shape[:2] != (720, 1280)
                or not TOWER_FLOOR_STAMINA_ICON.match_template_color(image, threshold=30)
                or not AutomatonTowerFloorOcr(OCR_FLOOR_PREPARE, lang=self._ocr_lang()).has_floor_label(image)):
            return None
        reading = FloorStamina.from_text(self._read_stamina_text(FLOOR_STAMINA, TOWER_FLOOR_STAMINA_ICON))
        return reading if reading is not None and reading.current == current else None

    def _refill_stamina(self, before: FloorStamina | None) -> bool:
        settings = self.stamina_settings
        if not settings.enabled or self._unsupported():
            logger.info("Automaton Tower: insufficient stamina; leaf refill is disabled or unsupported")
            return False
        if before is None or not 0 < before.cost - before.current <= LEAF_STAMINA:
            logger.warning("Automaton Tower: cannot verify that one leaf covers the current floor")
            return False

        deadline = Timer(self.REFILL_TIMEOUT_SECONDS).start()
        select_retry = Timer(1).clear()
        select_attempts = 0
        skip_first_screenshot = True
        while True:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.device.screenshot()
            if deadline.reached():
                break
            if self.handle_ui_recovery():
                continue
            if self._is_stamina_dialog():
                if not self._leaf_refill_pending:
                    selection = refill_selection(self.device.image)
                    if selection == "skystone" and select_attempts < 3 and select_retry.reached():
                        self.device.click(REFILL_SELECT_LEAF)
                        select_attempts += 1
                        select_retry.reset()
                    elif selection == "leaf" and self.match_template_color(LEIF_SELECTED, threshold=30):
                        balance = read_leaf_balance(
                            self.device.image, self._ocr_lang(), offset=REFILL_SELECT_LEAF.button_offset,
                        )
                        if balance is not None and balance <= settings.reserve_leaves:
                            logger.info("Automaton Tower: insufficient leaves above the configured reserve")
                            return False
                        now = local_now()
                        refill_decision = evaluate_stamina_spend(
                            before.current + LEAF_STAMINA,
                            before.cost,
                            self.config,
                            now,
                            label="AutomatonTowerRefill",
                        )
                        log_stamina_decision(refill_decision, "AutomatonTowerRefill")
                        if not refill_decision.allowed:
                            enabled, _cap = stamina_reserve_settings(self.config)
                            if enabled:
                                self.stamina_missing = max(
                                    1,
                                    refill_decision.required
                                    + before.cost
                                    - before.current,
                                )
                                target = next_stamina_spendable_time(
                                    before.current,
                                    before.cost,
                                    self.config,
                                    now=now,
                                )
                                self.stamina_reserve_deferred_at = (
                                    target if target is not None and target > now else None
                                )
                            logger.info(
                                "Automaton Tower: leaf refill would not clear the stamina "
                                f"reserve floor (floor={refill_decision.floor}), no purchase"
                            )
                            return False
                        if (
                            balance is not None
                            and self._read_stamina_text(OCR_TOWER_LEAF_COST, REFILL_SELECT_LEAF) == "1"
                            and self._read_stamina_text(OCR_TOWER_REFILL_AMOUNT, TOWER_REFILL_STAMINA)
                            == str(LEAF_STAMINA)
                        ):
                            logger.info(
                                f"Automaton Tower: request {LEAF_STAMINA} stamina for one leaf (owned={balance})"
                            )
                            self._leaf_refill_pending = True
                            self.device.click(REFILL_BUY)
                            deadline.reset()
            elif self._is_prepare_page() and self.match_template_color(
                AUTOMATON_TOWER_BATTLE_START, threshold=30,
            ):
                if not self._leaf_refill_pending:
                    return False
                after = self._floor_stamina(self._tower_stamina())
                if (
                    after is not None and after.cost == before.cost
                    and after.current >= before.current + LEAF_STAMINA
                    and after.current >= after.cost
                ):
                    logger.info(f"Automaton Tower: leaf refill verified, stamina={after.current}")
                    self._leaf_refill_pending = False
                    return True

        logger.warning("Automaton Tower: leaf refill could not be verified; no further purchase")
        return False

    def _is_in_battle_hud(self) -> bool:
        return (
            self.match_template_color(AUTOMATON_TOWER_SPEED_1X, threshold=30)
            or self.match_template_color(AUTOMATON_TOWER_SPEED_2X, threshold=30)
            or detect_auto_combat_state(self.appear) is not None
            or self.match_template_color(AUTO_COMBAT_EXIST, threshold=30)
        )

    def _is_battle_or_clear_state(self) -> bool:
        if self._is_entry_overlay() or self._is_device_dialog():
            return False
        return (
            self._is_in_battle_hud()
            or self.appear(AUTOMATON_TOWER_CLEAR, interval=0)
            or self.appear(COMBAT_RESULT_CLEAR, interval=0)
            or self.appear(AUTOMATON_TOWER_NEXT_FLOOR, interval=0)
        )

    def _ui_additional_without_device(self) -> bool:
        if "ui_additional" in getattr(self, "__dict__", ()):
            return self.ui_additional()
        return super().ui_additional()

    def ui_additional(self) -> bool:
        if not getattr(self, "_selecting_device", False) and self._is_device_dialog():
            return self._select_first_device(skip_first_screenshot=True)
        return super().ui_additional()
    def _read_floor(self, button, page_name: str) -> int | None:
        floor = AutomatonTowerFloorOcr(
            button,
            lang=self._ocr_lang(),
            name=f"AutomatonTowerFloor.{page_name}",
        ).ocr_single_line(self.device.image)
        if floor > 0:
            self.current_floor = floor
            logger.attr("AutomatonTowerFloor", floor)
            report_task_progress('AutomatonTower', floor=(floor, None))
            return floor

        self.current_floor = None
        logger.warning(f"Automaton Tower: {page_name} floor OCR unavailable")
        return None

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
            drag(
                self.SEASON_SWIPE_START,
                self.SEASON_SWIPE_END,
                name="FindAutomatonTower",
            )
            return
        self.device.swipe(
            self.SEASON_SWIPE_START,
            self.SEASON_SWIPE_END,
            duration=(0.3, 0.4),
            name="FindAutomatonTower",
        )

    def _click_tower_entry(self) -> bool:
        if not self.appear(AUTOMATON_TOWER_ENTRY, interval=2):
            return False
        x1, y1, x2, y2 = AUTOMATON_TOWER_ENTRY.button
        min_x, min_y, max_x, max_y = self.SEASON_CARDS_AREA
        image = getattr(self.device, "image", None)
        if hasattr(image, "shape") and len(image.shape) >= 2:
            height, width = image.shape[:2]
            min_x = max(0, min_x)
            min_y = max(0, min_y)
            max_x = min(width, max_x)
            max_y = min(height, max_y)
        x1 = max(min_x, min(int(x1), max_x - 1))
        y1 = max(min_y, min(int(y1), max_y - 1))
        x2 = max(x1 + 1, min(int(x2), max_x))
        y2 = max(y1 + 1, min(int(y2), max_y))
        target = ClickButton((x1, y1, x2, y2), name=AUTOMATON_TOWER_ENTRY.name)
        self.device.click(target)
        return True

    def _enter_tower(self) -> bool:
        """Enter the tower and retain whichever local state the game restores.

        Pages:
            in: main or any page reachable by ``ui_goto``
            out: tower landing, floor, preparation, clear or a pending tower modal
        """
        logger.hr("Enter Automaton Tower", level=1)
        self.exit_reason = None
        if (
            self._is_stamina_dialog() or self._is_entry_overlay() or self._is_tower_page() or self._is_floor_page()
            or self._is_prepare_page() or self._is_device_dialog()
            or self._is_battle_or_clear_state() or self._is_floor_clear()
            or self._settlement_state() is not None
        ):
            return True
        # Entering a started season may restore the floor list or its pending
        # device reward directly. Navigate to the known season container, then
        # accept those positive local destinations without sending BACK merely
        # to force the initial difficulty page to reappear. The short local
        # loop owns only this one entry edge; shared navigation stays in UI.
        self.ui_goto(page_combat_season, skip_first_screenshot=True)
        timeout = Timer(self.FLOOR_TIMEOUT_SECONDS, count=90).start()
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

            if (
                self._is_stamina_dialog() or self._is_entry_overlay() or self._is_tower_page() or self._is_floor_page()
                or self._is_prepare_page() or self._is_device_dialog()
                or self._is_battle_or_clear_state() or self._is_floor_clear()
                or self._settlement_state() is not None
            ):
                return True

            if timeout.reached():
                logger.warning("Automaton Tower: tower entry timeout")
                return False

            if self.ui_additional():
                season_miss_frames = 0
                season_miss_timer.clear()
                pre_swipe_strip = None
                settling_after_swipe = False
                settle_timer.clear()
                settle_max_timer.clear()
                settle_prev_strip = None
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
                        settled = (
                            still
                            or (frame_diff is None and settle_timer.reached())
                            or settle_max_timer.reached()
                        )
                        if not settled:
                            continue
                    settling_after_swipe = False
                    settle_timer.clear()
                    settle_max_timer.clear()
                    settle_prev_strip = None

                if self._click_tower_entry():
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
                            logger.info("Automaton Tower: not in current season rotation")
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
                        logger.info("Automaton Tower: not in current season rotation")
                        return False
            else:
                season_miss_frames = 0
                season_miss_timer.clear()
                pre_swipe_strip = None
                settling_after_swipe = False
                settle_timer.clear()
                settle_max_timer.clear()
                settle_prev_strip = None

    def _enter_floor(self, skip_first_screenshot=True) -> bool:
        """Open the current floor or resume its confirmed result.

        Pages:
            in: tower landing, floor list, clear or a pending device choice
            out: tower preparation or clear result
        """
        timeout = Timer(self.FLOOR_TIMEOUT_SECONDS, count=90).start()
        # A floor list can stay visible while the choose-team request is
        # retried.  Read it once per visible list and retry only when OCR
        # failed; a device dialog resets the gate because its return frame is
        # the next authoritative floor-list observation.
        floor_page_ocr = False
        stamina_logged = False
        stage_select_attempts = 0
        requested_stage = None
        difficulty_ocr = TowerDifficultyOcr(self._ocr_lang()) if self.difficulty != "current" else None
        while 1:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.device.screenshot()

            if self._is_stamina_dialog():
                return False

            device_dialog = self._is_device_dialog()
            if not device_dialog:
                if self._is_prepare_page():
                    self._read_floor(OCR_FLOOR_PREPARE, "prepare")
                    return True
                if (
                    self.appear(AUTOMATON_TOWER_CLEAR, interval=0)
                    or self.appear(COMBAT_RESULT_CLEAR, interval=0)
                    or self.appear(AUTOMATON_TOWER_NEXT_FLOOR, interval=0)
                    or self._settlement_state() is not None
                ):
                    logger.info("Automaton Tower: landed on post-battle clear/settlement state")
                    return True

            if timeout.reached():
                logger.warning("Automaton Tower: enter floor timeout")
                return False

            if self._is_entry_overlay():
                if difficulty_ocr is not None and self.appear(TOWER_STAGE_CONFIRM):
                    stage = difficulty_ocr.read_confirmation(self.device.image)
                    expected = int(self.difficulty) if self.difficulty != "highest" else (requested_stage or 5)
                    if stage is not None and stage != expected:
                        raise RequestHumanTakeover(f"月塔确认页是第{stage}档，预期第{expected}档，已保留现场")
                    if stage is None:
                        continue
                self._handle_tower_entry(allow_stage=True)
                continue

            # Re-entering after leaving a clear result restores the unfinished
            # device choice over the floor list. Resolve it before considering
            # any controls visible behind the overlay. The child returns only
            # on a known page; process that same frame instead of losing it.
            if device_dialog:
                if not self._select_first_device():
                    return False
                floor_page_ocr = False
                timeout.reset()
                skip_first_screenshot = True
                continue

            if self._is_floor_clear():
                return True

            floor_page = self._is_floor_page()
            tower_page = not floor_page and self._is_tower_page()
            if not stamina_logged and (floor_page or tower_page):
                current = self._tower_stamina()
                if current is not None:
                    logger.info(f"Automaton Tower: stamina before climbing={current}")
                    stamina_logged = True

            if floor_page:
                if not floor_page_ocr:
                    floor_page_ocr = self._read_floor(OCR_FLOOR_LIST, "floor_list") is not None
                if self.appear_then_click(AUTOMATON_TOWER_CHOOSE_TEAM, interval=1):
                    continue

            if tower_page:
                if self.season_remaining is None:
                    self._read_season_remaining()
                entry = TOWER_CN_ACTIVE_ENTER if self._is_cn_active_landing() else AUTOMATON_TOWER_ENTER
                if self._is_difficulty_page():
                    # A resumed run uses its locked stage. Only the fresh
                    # selector can authorize changing a stage or committing it.
                    if server.lang == "global_cn":
                        entry = TOWER_DIFFICULTY_ENTER
                    if difficulty_ocr is not None:
                        reading = difficulty_ocr.read(self.device.image, self.difficulty)
                        if reading is None:
                            continue
                        selected, target = reading
                        if not target:
                            raise RequestHumanTakeover("配置的月塔难度尚未解锁，已保留选档页")
                        if selected != target:
                            row = STAGE_ROWS[target - 1]
                            if self.interval_is_reached(row, interval=2):
                                self.device.click(row)
                                self.interval_reset(row, interval=2)
                            continue
                        requested_stage = target
                if difficulty_ocr is None:
                    target_stage = self._target_stage()
                    if target_stage > 0 and self._is_stage_select_page():
                        stage_state, stage_select_attempts = self._select_target_stage(
                            target_stage, stage_select_attempts
                        )
                        if stage_state == "failed":
                            return False
                        if stage_state == "pending":
                            continue
                if self.match_template_color(entry, interval=1, threshold=30):
                    self.device.click(entry)
                    continue

            if self.ui_additional() or self.handle_popup_confirm(interval=1):
                continue

    def _select_first_device(self, skip_first_screenshot=True) -> bool:
        """Select an offered device and wait for a confirmed destination.

        The card art is intentionally not treated as a completion signal: a
        selected card remains visible.  The green confirmation button is the
        positive evidence that the selection can be committed.

        Pages:
            in: pending or already selected device dialog
            out: floor list, battle preparation or clear result
        """
        prev_selecting = getattr(self, "_selecting_device", False)
        self._selecting_device = True
        try:
            if getattr(self, "device_policy", None) is not None:
                from tasks.automaton_tower.device_selection import DeviceSelector

                return DeviceSelector(self, self.device_policy, self.device_record).run(skip_first_screenshot)

            preset = self._smart_device_preset()
            if preset != "none" and server.lang == "global_cn":
                from tasks.automaton_tower.smart_device import SmartDeviceSelector

                return SmartDeviceSelector(self, preset).run(skip_first_screenshot)

            x, y = self.DEVICE_SELECT_POINT
            first_device = ClickButton((x, y, x + 1, y + 1), name="AUTOMATON_TOWER_FIRST_DEVICE")
            select_retry = Timer(2)
            confirm_retry = Timer(2)
            timeout = Timer(20).start()
            debug = getattr(self, "device_debug", None)
            debug_started = False
            while 1:
                if skip_first_screenshot:
                    skip_first_screenshot = False
                else:
                    self.device.screenshot()

                if self._is_entry_overlay():
                    if timeout.reached():
                        if debug is not None:
                            debug.finish("timeout")
                        return False
                    self._handle_tower_entry()
                    continue

                device_dialog = self._is_device_dialog()
                if not device_dialog:
                    destination = None
                    if self._is_floor_page():
                        destination = "floor_list"
                    elif self._is_prepare_page():
                        destination = "prepare"
                    elif (
                        self.appear(AUTOMATON_TOWER_CLEAR, interval=0)
                        or self.appear(COMBAT_RESULT_CLEAR, interval=0)
                        or self.appear(AUTOMATON_TOWER_NEXT_FLOOR, interval=0)
                        or self._settlement_state() is not None
                    ):
                        destination = "clear"
                    if destination is not None:
                        if debug is not None:
                            debug.finish(destination, confirmed=True)
                        return True

                if timeout.reached():
                    if debug is not None:
                        debug.finish("timeout")
                    logger.warning("Automaton Tower: device selection timeout")
                    return False

                if device_dialog and self.appear(AUTOMATON_TOWER_DEVICE_CONFIRM, interval=0):
                    if debug is not None and not debug_started:
                        debug.begin(self.device.image, getattr(self, "current_floor", None), "first_card")
                        debug_started = True
                    # A request is not a selection. The disabled confirmation
                    # proves the choice is still pending, so the same first card
                    # can be retried. A green button preserves an existing choice.
                    # Observe readiness without reserving the confirm interval:
                    # selection and confirmation must not delay each other's first
                    # action. Retries never extend the original deadline, and
                    # unknown transition frames cannot authorize either click.
                    if AUTOMATON_TOWER_DEVICE_CONFIRM.match_color(self.device.image, threshold=30):
                        if confirm_retry.reached():
                            if debug is not None:
                                debug.requested(self.device.image)
                            self.device.click(AUTOMATON_TOWER_DEVICE_CONFIRM)
                            confirm_retry.reset()
                    elif select_retry.reached():
                        self.device.click(first_device)
                        select_retry.reset()
                    continue

                if self._ui_additional_without_device() or self.handle_popup_confirm(interval=1):
                    continue
        finally:
            self._selecting_device = prev_selecting

    def _run_battle(self, skip_first_screenshot=True) -> str:
        """Run one tower battle, or stop on an unresolved stamina shortage.

        Pages:
            in: tower preparation, active battle or pending device choice
            out: clear result, leave result or the last observed failed state
        """
        timeout = Timer(self.BATTLE_TIMEOUT_SECONDS, count=1800).start()
        start_requested = False
        start_attempts = 0
        stamina_before = None
        refilled = False
        start_retry = Timer(6, count=0).clear()
        auto_retry = Timer(self.COMBAT_TOGGLE_INTERVAL_SECONDS, count=0).clear()
        speed_retry = Timer(self.COMBAT_TOGGLE_INTERVAL_SECONDS, count=0).clear()

        while 1:
            if skip_first_screenshot and self.device.image is not None:
                skip_first_screenshot = False
            else:
                skip_first_screenshot = False
                self.device.screenshot()

            if timeout.reached():
                logger.warning("Automaton Tower: battle timeout")
                return "failed"

            if self._is_stamina_dialog():
                if not start_requested or refilled or not self._refill_stamina(stamina_before):
                    return "stamina"
                refilled = True
                start_requested = False
                start_attempts = 0
                start_retry.clear()
                self.interval_clear(AUTOMATON_TOWER_BATTLE_START, interval=1)
                skip_first_screenshot = True
                continue

            if self._is_entry_overlay():
                self._handle_tower_entry()
                continue

            if self._is_device_dialog():
                if not self._select_first_device():
                    return "failed"
                timeout.reset()
                skip_first_screenshot = True
                continue

            if self.appear(AUTOMATON_TOWER_CLEAR, interval=0) or self.appear(
                COMBAT_RESULT_CLEAR, interval=0
            ):
                logger.info("Automaton Tower: floor clear")
                return "clear"

            if self.appear(COMBAT_RESULT_LEAVE, interval=0):
                logger.warning("Automaton Tower: battle result is not a clear")
                return "leave"

            if self._is_prepare_page() and (not start_requested or start_retry.reached()):
                dead_slots = self._detect_dead_hero_slots()
                if dead_slots:
                    if not self._auto_replace_dead_hero_enabled():
                        logger.warning(
                            f"Automaton Tower: fallen hero detected in slot(s) {dead_slots}, "
                            "AutoReplaceDeadHero is disabled; stopping safely"
                        )
                        self.exit_reason = "dead_hero_in_team"
                        return "failed"
                    if not self._replace_dead_heroes(skip_first_screenshot=True):
                        return "failed"
                    start_requested = False
                    start_attempts = 0
                    start_retry.clear()
                    self.interval_clear(AUTOMATON_TOWER_BATTLE_START, interval=1)
                    skip_first_screenshot = True
                    continue

                if self.match_template_color(AUTOMATON_TOWER_BATTLE_START, interval=1, threshold=30):
                    if start_attempts >= self.START_MAX_ATTEMPTS:
                        logger.warning(
                            f"Automaton Tower: battle start not accepted after {start_attempts} attempts; "
                            "check team/hero status"
                        )
                        self.exit_reason = "battle_start_failed"
                        return "failed"
                    current = self._tower_stamina()
                    stamina_before = self._floor_stamina(current)
                    enabled, _cap = stamina_reserve_settings(self.config)
                    now = local_now()
                    if stamina_before is not None:
                        logger.info(
                            f"Automaton Tower: stamina={current}, floor cost={stamina_before.cost}, "
                            f"rough floors at this cost={stamina_before.current // stamina_before.cost}"
                        )
                        missing = stamina_before.cost - stamina_before.current
                        if missing > 0:
                            self.stamina_missing = missing
                        decision = evaluate_stamina_spend(
                            current, stamina_before.cost, self.config, now,
                            label="AutomatonTower",
                        )
                        log_stamina_decision(decision, "AutomatonTower")
                        if enabled and not decision.allowed:
                            self.stamina_missing = max(
                                1, decision.required + stamina_before.cost - current
                            )
                            target = next_stamina_spendable_time(
                                current, stamina_before.cost, self.config, now=now,
                            )
                            self.stamina_reserve_deferred_at = (
                                target if target is not None and target > now else None
                            )
                        if missing > 0:
                            if (
                                not self.stamina_settings.enabled or self._unsupported()
                                or missing > LEAF_STAMINA or refilled
                            ):
                                logger.info("Automaton Tower: insufficient stamina; no leaf refill available")
                                return "stamina"
                            preview = evaluate_stamina_spend(
                                current + LEAF_STAMINA,
                                stamina_before.cost,
                                self.config,
                                now,
                                label="AutomatonTowerRefillPreview",
                            )
                            log_stamina_decision(preview, "AutomatonTowerRefillPreview")
                            if not preview.allowed:
                                if enabled:
                                    self.stamina_missing = max(
                                        1,
                                        preview.required
                                        + stamina_before.cost
                                        - current,
                                    )
                                    target = next_stamina_spendable_time(
                                        current,
                                        stamina_before.cost,
                                        self.config,
                                        now=now,
                                    )
                                    self.stamina_reserve_deferred_at = (
                                        target
                                        if target is not None and target > now
                                        else None
                                    )
                                logger.info(
                                    "Automaton Tower: leaf refill would not clear the "
                                    f"stamina reserve floor (floor={preview.floor}), "
                                    "no purchase or refill dialog"
                                )
                                return "stamina"
                            # Trigger the in-game refill dialog; the actual leaf
                            # purchase is re-checked in _refill_stamina and the
                            # post-refill start click passes the floor gate again.
                            self.device.click(AUTOMATON_TOWER_BATTLE_START)
                            if start_attempts == 0:
                                timeout.reset()
                            start_requested = True
                            start_attempts += 1
                            start_retry.reset()
                            continue
                        if not decision.allowed:
                            logger.info(
                                "Automaton Tower: stamina reserve floor blocks battle start "
                                f"(floor={decision.floor}, current={current}, "
                                f"cost={stamina_before.cost})"
                            )
                            return "stamina"
                    else:
                        logger.info(f"Automaton Tower: stamina={current}, floor cost or estimate unavailable")
                        if enabled:
                            decision = stamina_cost_unknown_decision(
                                current, self.config, now, label="AutomatonTower"
                            )
                            log_stamina_decision(decision, "AutomatonTower")
                            conservative_cost = LEAF_STAMINA
                            self.stamina_missing = max(
                                1,
                                decision.required
                                + conservative_cost
                                - (decision.current or 0),
                            )
                            target = next_stamina_spendable_time(
                                current,
                                conservative_cost,
                                self.config,
                                now=now,
                            )
                            self.stamina_reserve_deferred_at = (
                                target if target is not None and target > now else None
                            )
                            logger.info(
                                "Automaton Tower: stamina reserve floor blocks battle start "
                                f"(floor={decision.floor}, current={current}, "
                                "cost unknown, fail-closed)"
                            )
                            return "stamina"
                    self.device.click(AUTOMATON_TOWER_BATTLE_START)
                    if start_attempts == 0:
                        timeout.reset()
                    start_requested = True
                    start_attempts += 1
                    start_retry.reset()
                    continue

            # In-battle speed is separate from dungeon's instant fast combat.
            # A missing 2x icon is not proof of 1x: animations can hide both.
            # Require the visible 1x glyph and its usable colour before a
            # request, then wait for 2x or retry only the same 1x action.
            speed_2x = self.match_template_color(
                AUTOMATON_TOWER_SPEED_2X, threshold=30
            )
            speed_1x = self.match_template_color(
                AUTOMATON_TOWER_SPEED_1X, threshold=30
            )
            auto_state = detect_auto_combat_state(self.appear)

            # Device checks its 60-second guard BEFORE capturing a new frame.
            # Refresh it on positive battle HUD evidence throughout combat,
            # otherwise the eventual device dialog can fail before recognition.
            # The auto icon proves battle presence only; it is identical in
            # manual mode. Only dungeon's positive manual HUD permits toggling.
            # Unknown animation frames keep the existing guard and deadline.
            if (
                speed_1x or speed_2x or auto_state is not None
                or self.match_template_color(AUTO_COMBAT_EXIST, threshold=30)
            ):
                start_attempts = 0
                self.device.stuck_record_clear()

            if not speed_2x and speed_1x and speed_retry.reached():
                logger.info("Automaton Tower: enable double speed")
                self.device.click(AUTOMATON_TOWER_SPEED_1X)
                speed_retry.reset()
                continue

            # Retry intervals belong to requests, not observations. An enabled
            # HUD must not reserve the next click interval. A click itself also
            # does not latch auto on: subsequent frames still confirm the mode.
            if auto_state is False and auto_retry.reached():
                logger.info("Automaton Tower: enable automatic combat")
                self.device.click(AUTO_COMBAT)
                auto_retry.reset()
                continue

            if self.ui_additional() or self.handle_network_error():
                timeout.reset()

    def _settlement_state(self) -> str | None:
        if self._unsupported():
            return None
        if self.match_template_color(TOWER_CONQUEST_NOTICE, threshold=30):
            return "notice"
        if self.match_template_color(TOWER_CONQUER, threshold=30):
            return "conquer"
        if (
            self.match_template_color(TOWER_CONQUERED, threshold=30)
            and self.appear(AUTOMATON_TOWER_CHECK, interval=0)
            and not self._is_entry_overlay()
        ):
            return "complete"
        return None

    def _finish_tower(self, state: str) -> None:
        """Confirm the last-floor reward and the conquered tower landing."""
        deadline = Timer(self.FLOOR_TIMEOUT_SECONDS).start()
        conquer_retry = Timer(2)
        notice_retry = Timer(2)
        notice_seen = False
        while True:
            if state == "complete":
                self._read_season_remaining()
                logger.info("Automaton Tower: conquest confirmed")
                return
            if deadline.reached():
                raise RequestHumanTakeover("Automaton Tower: final settlement not confirmed")
            if state == "notice":
                notice_seen = True
                if notice_retry.reached_and_reset():
                    self.device.click(TOWER_CONQUEST_NOTICE)
            elif state == "conquer" and not notice_seen and conquer_retry.reached_and_reset():
                self.device.click(TOWER_CONQUER)
            self.device.screenshot()
            state = None if self.handle_ui_recovery() else self._settlement_state()

    def _next_floor(self) -> str:
        """Advance from a clear result and report the positively observed outcome.

        Returns:
            ``"next"`` when a new preparation page is visible,
            ``"finished"`` when the tower confirms conquest,
            ``"stamina"`` when the next preparation is blocked by a refill prompt,
            ``"failed"`` when the page never reaches any of those states.
        """
        timeout = Timer(self.FLOOR_TIMEOUT_SECONDS, count=90).start()
        # The result page may return to a floor list before opening the next
        # preparation page.  Avoid logging the same OCR value on every retry,
        # while still allowing a failed read to be retried on the next frame.
        floor_page_ocr = False
        skip_first_screenshot = False
        while 1:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.device.screenshot()

            settlement = self._settlement_state()
            if settlement is not None:
                self._finish_tower(settlement)
                return "finished"

            if self._is_entry_overlay():
                if timeout.reached():
                    return "failed"
                self._handle_tower_entry()
                continue

            # A refill prompt can cover the new floor before preparation is
            # recognized. A next-floor click does not authorize a purchase.
            if self._is_stamina_dialog():
                return "stamina"

            # The reward modal can appear after battle reports clear. Its dimmed
            # background still matches NEXT_FLOOR, so only resume background
            # actions on the fresh destination frame confirmed by the selector.
            if self._is_device_dialog():
                if not self._select_first_device():
                    return "failed"
                timeout.reset()
                skip_first_screenshot = True
                continue

            if self._is_prepare_page():
                self._read_floor(OCR_FLOOR_PREPARE, "prepare")
                return "next"

            if (
                self.appear(AUTOMATON_TOWER_CLEAR, interval=0)
                or self.appear(COMBAT_RESULT_CLEAR, interval=0)
            ) and self.match_template_color(AUTOMATON_TOWER_NEXT_FLOOR, interval=2, threshold=30):
                self.device.click(AUTOMATON_TOWER_NEXT_FLOOR)
                timeout.reset()
                continue

            # Some versions return to the floor list before the next floor is
            # opened.  Reuse the same positive floor identity and choose-team
            # action instead of clicking a stale result coordinate.
            if self._is_floor_page():
                if not floor_page_ocr:
                    floor_page_ocr = self._read_floor(OCR_FLOOR_LIST, "floor_list") is not None
                if self.appear_then_click(AUTOMATON_TOWER_CHOOSE_TEAM, interval=1):
                    timeout.reset()
                    continue

            if timeout.reached():
                logger.warning("Automaton Tower: next floor timeout")
                return "failed"

            if self.ui_additional() or self.handle_popup_confirm(interval=1):
                timeout.reset()

    def _cancel_stamina_dialog(self) -> None:
        """Dismiss a visible refill prompt safely by clicking ONLY the left Cancel button."""
        if not self._is_stamina_dialog():
            return

        deadline = Timer(self.STAMINA_CANCEL_TIMEOUT_SECONDS).start()
        cancel_retry = Timer(3)
        while not deadline.reached():
            if self.handle_ui_recovery():
                self.device.screenshot()
                continue
            if self._is_stamina_dialog():
                # Safety guard: match current frame FIRST so STAMINA_CANCEL.button reflects
                # the live matched offset, then verify it stays strictly on the left Cancel button.
                if (
                    cancel_retry.reached()
                    and self.match_template_color(STAMINA_CANCEL, threshold=30)
                    and STAMINA_CANCEL.button[2] < 640
                ):
                    self.device.click(STAMINA_CANCEL)
                    cancel_retry.reset()
            elif (
                self._is_prepare_page()
                or self._is_floor_page()
                or self._is_tower_page()
                or self.appear(AUTOMATON_TOWER_CLEAR, interval=0)
                or self.appear(COMBAT_RESULT_CLEAR, interval=0)
            ):
                return
            self.device.screenshot()

        logger.warning("Automaton Tower: could not confirm that the stamina dialog closed; stopping")

    _close_stamina_dialog = _cancel_stamina_dialog

    def _return_to_main(self) -> bool:
        """Leave tower-local pages and confirm the main page."""
        timeout = Timer(30).start()
        back_clicks = 0
        while 1:
            self.device.screenshot()
            if timeout.reached():
                return False
            if self.appear(TOWER_STAGE_CONFIRM):
                logger.warning("Automaton Tower: preserve unconfirmed stage while leaving")
                return False
            if self._is_stamina_dialog():
                self._cancel_stamina_dialog()
                continue
            if self._check_unsafe_swap_popup() is not None:
                continue
            if self._is_entry_overlay():
                self._handle_tower_entry()
                continue
            if self.is_in_main(interval=0):
                return True
            if (
                server.lang == "global_cn"
                and back_clicks < self.RETURN_MAX_BACK_CLICKS
                and self.match_template_color(AUTOMATON_TOWER_CLEAR_RETURN, interval=2, threshold=30)
            ):
                self.device.click(AUTOMATON_TOWER_CLEAR_RETURN)
                back_clicks += 1
                continue
            allow_confirm = self.exit_reason != "dead_hero_swap_blocked"
            if (
                self._ui_additional_without_device()
                or (allow_confirm and self.handle_popup_confirm(interval=1))
                or self.handle_network_error()
            ):
                continue
            if back_clicks < self.RETURN_MAX_BACK_CLICKS and self.match_template_color(
                BACK, interval=2, threshold=45
            ):
                self.device.click(BACK)
                back_clicks += 1

    def run(self) -> bool:
        """Run all unlocked tower floors in this manual session."""
        self._leaf_refill_pending = False
        try:
            return self._run()
        except SessionInterrupted as error:
            if self._leaf_refill_pending:
                logger.warning("Automaton Tower: leaf refill unconfirmed after disconnect")
                error.retry_task = False
            elif error.retry_task is None:
                # Rebuild the run from the floor or reward the server restores.
                # The current battle and pending clicks are discarded on login.
                error.retry_task = True
            raise

    def _run(self) -> bool:
        if self._unsupported():
            task_delay = getattr(self.config, "task_delay", None)
            if callable(task_delay):
                task_delay(server_update=True)
            return False

        from tasks.automaton_tower.device_debug import DeviceDebug
        from tasks.automaton_tower.device_record import DeviceRecord

        try:
            store = ProfileStore()
            self.difficulty = store.difficulty(self.config.config_name)
            self.stamina_settings = store.stamina(self.config.config_name)
            self.device_policy = store.active(self.config.config_name)
            self.device_debug = (
                DeviceDebug(self.config.config_name, server.lang)
                if store.debug_enabled(self.config.config_name)
                else None
            )
        except ProfileError as exc:
            logger.critical(f"Automaton Tower: invalid settings: {exc}")
            raise RequestHumanTakeover(str(exc)) from exc
        if self.device_policy is not None:
            self.device_record = DeviceRecord(self.config.config_name, server.lang, self.device_policy.name)
            logger.info(f"Automaton Tower: device profile={self.device_policy.name}")
        if self.device_debug is not None:
            logger.info(f"Automaton Tower: debug captures={self.device_debug.path}")

        self._ensure_app_running()
        if getattr(self.device, "image", None) is None:
            self.device.screenshot()
        self.current_floor = None
        self.exit_reason = None
        self.season_remaining = None
        self.stamina_missing = None
        self.stamina_reserve_deferred_at = None
        success = False
        skip_return = False
        stamina_stop = False
        try:
            entered = self._enter_tower()
            settlement = self._settlement_state() if entered else None
            if settlement is not None:
                self._finish_tower(settlement)
                success = True
            elif entered and (self._is_battle_or_clear_state() or self._enter_floor()):
                while True:
                    if (settlement := self._settlement_state()) is not None:
                        self._finish_tower(settlement)
                        success = True
                        break
                    if not self._is_device_dialog() and (
                        self.appear(AUTOMATON_TOWER_CLEAR, interval=0)
                        or self.appear(COMBAT_RESULT_CLEAR, interval=0)
                        or self.appear(AUTOMATON_TOWER_NEXT_FLOOR, interval=0)
                    ):
                        result = "clear"
                    else:
                        floor = self.current_floor if self.current_floor is not None else "unknown"
                        logger.info(f"Automaton Tower: run floor {floor}")
                        result = self._run_battle()
                    stamina_stop = result == "stamina"
                    if result != "clear":
                        break
                    next_floor = self._next_floor()
                    stamina_stop = next_floor == "stamina"
                    if stamina_stop or next_floor == "failed":
                        break
                    if next_floor == "finished":
                        success = True
                        break
            elif self._is_stamina_dialog():
                stamina_stop = True
        except (RequestHumanTakeover, SessionInterrupted):
            # Leave the offer visible for manual inspection, or leave the
            # disconnected screen to the login flow without pressing BACK.
            skip_return = True
            raise
        finally:
            if not skip_return:
                if stamina_stop:
                    self._cancel_stamina_dialog()
                if not self.is_in_main(interval=0) and not self._return_to_main():
                    success = False
                self._schedule_next_run(success=success, stamina_stop=stamina_stop)

        return success


def debug_step(config, device):
    task = AutomatonTower(config, device=device)
    if task._unsupported():
        raise SystemExit("月塔仅支持中文客户端")
    if not task._enter_tower():
        raise SystemExit("未能进入月塔")

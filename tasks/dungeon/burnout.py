from datetime import datetime

from module.logger import logger
from tasks.base.resource_bar import RESOURCE_BAR_LAYOUT_MAIN
from tasks.base.resource_scheduling import (
    RESOURCE_REFRESH_RETRY_MINUTES,
    ResourceCoordinator,
)
from tasks.base.stamina_reserve import (
    evaluate_stamina_spend,
    local_now,
    log_stamina_decision,
    next_stamina_spendable_time,
    stamina_cost_unknown_decision,
    stamina_reserve_floor,
    stamina_reserve_settings,
)
from tasks.dungeon.episode_materials import EPISODE_STAMINA_COST
from tasks.knights.world_boss_resources import world_boss_stamina_reserve

SERVER_REPEAT_LEIF_STAMINA = 80

# Stamina cost of one combat run from in-game data.
# Dimensional hunt is intentionally absent: it consumes its own resource and
# is out of burnout-mode scope for now.
EPISODE4_STAMINA_COST = EPISODE_STAMINA_COST[4]
SAINT37_STAMINA_COST = 8
URGENT_TASKS_STAMINA_COST = {
    "Normal": 15,
    "Superior": 30,
}
HUNT_STAMINA_COST = {
    "Mid": 16,
    "High": 18,
    "Hell": 20,
}
ALTAR_STAMINA_COST = {
    "Pri": 9,
    "Mid": 10,
    "High": 11,
    "Hell": 12,
}


class CombatBurnoutMixin:
    """
    Burnout mode for the daily Combat task.

    Instead of waiting for the next server day after a settled run, burnout
    mode predicts when natural stamina regeneration (1 point every 5 minutes)
    will cover the stamina cost of the next combat batch, and schedules the
    next run at that moment. Combined with the normal combat flow this burns
    stamina as soon as it becomes sufficient, all day long.

    Scope guards:
    - CombatFarm keeps its own 1-minute background loop and never uses this.
    - Dimensional hunt consumes leaves, not stamina, so it falls back to the
      daily server-update scheduling.
    - Unknown, expired, or consumed stamina requests a fresh read and a
      bounded retry instead of scheduling from an old dashboard amount.
    """

    COMBAT_BURNOUT_RECHECK_MINUTES = 1

    def _combat_stamina_reserve(self):
        return world_boss_stamina_reserve(self.config)

    def _combat_stamina_floor(self, now=None):
        return stamina_reserve_floor(
            self.config, local_now() if now is None else now
        )

    def _combat_stamina_required_reserve(self, now=None):
        wb_reserve = self._combat_stamina_reserve()
        floor = self._combat_stamina_floor(now)
        return max(wb_reserve, floor), floor, wb_reserve

    def _record_combat_stamina_observation(self, raw_stamina):
        try:
            self._combat_stamina_raw = (
                None if raw_stamina is None else max(0, int(raw_stamina))
            )
        except (TypeError, ValueError):
            self._combat_stamina_raw = None

    def _record_combat_stamina_spend(self, amount):
        raw = getattr(self, "_combat_stamina_raw", None)
        if raw is None:
            return
        try:
            cost = max(0, int(amount or 0))
        except (TypeError, ValueError):
            return
        self._combat_stamina_raw = max(0, raw - cost)

    def _combat_available_stamina(self, stamina, now=None):
        if stamina is None:
            self._record_combat_stamina_observation(None)
            return None
        self._record_combat_stamina_observation(stamina)
        required, floor, wb_reserve = self._combat_stamina_required_reserve(now)
        logger.attr('WorldBossReservedStamina', wb_reserve)
        logger.attr('StaminaReserveFloor', floor)
        logger.attr('StaminaReserveCurrent', int(stamina))
        available = max(0, int(stamina) - required)
        logger.attr('StaminaReserveAvailable', available)
        return available

    def _combat_non_stamina_target(self) -> bool:
        """Return whether the target explicitly consumes a non-Energy resource."""
        return (
            self._dungeon_domain() == "Hunt"
            and self._combat_grade() == "Dimensional"
        )

    def _combat_stamina_cost_status(self) -> tuple[int | None, str]:
        """Return ``(cost, state)`` where state is known/non_stamina/unknown."""
        if self._combat_non_stamina_target():
            return 0, "non_stamina"
        cost = self._combat_stage_stamina_cost()
        if cost is None or isinstance(cost, bool):
            return None, "unknown"
        try:
            value = int(cost)
        except (TypeError, ValueError):
            return None, "unknown"
        if value <= 0:
            return None, "unknown"
        return value, "known"

    def _combat_server_repeat_should_defer(
        self, current_stamina, fast_combat_selected
    ) -> bool:
        """Whether zero/insufficient owned stamina blocks further repeat work."""
        if current_stamina is None:
            return True
        try:
            available = max(0, int(current_stamina))
        except (TypeError, ValueError):
            return True
        if available <= 0:
            return True
        return not fast_combat_selected and available < SERVER_REPEAT_LEIF_STAMINA

    def _combat_fixed_repeat_completed_by_fast(self, fast_completed_count) -> bool:
        """A fixed repeat quota finished by fast combat is not a stamina defer."""
        if self._combat_is_farm_task() or self._combat_burnout_enabled():
            return False
        try:
            completed = int(fast_completed_count)
            required = int(self._combat_repeat_count())
        except (TypeError, ValueError):
            return False
        return completed >= required

    def _combat_stamina_click_allowed(
        self,
        cost,
        *,
        label="CombatStart",
        non_stamina=False,
        cost_unknown=False,
    ):
        """Re-check the reserve floor immediately before a consuming click."""
        enabled, _cap = stamina_reserve_settings(self.config)
        now = local_now()
        raw = getattr(self, "_combat_stamina_raw", None)
        if non_stamina:
            floor = stamina_reserve_floor(self.config, now)
            current_text = "unknown" if raw is None else raw
            logger.info(
                f"StaminaReserve[{label}]: floor={floor} "
                f"current={current_text} cost=0 allowed=True "
                "reason=non_stamina_resource"
            )
            logger.attr("StaminaReserveFloor", floor)
            logger.attr("StaminaCurrent", current_text)
            logger.attr("StaminaReserveAllowed", True)
            return True
        if not enabled and not cost_unknown:
            # Legacy mode without the 03:00 rule keeps its historical behavior;
            # callers already verified the world-boss reserve / affordability.
            return True
        if raw is None:
            observed = ResourceCoordinator(self.config).observation(
                "stamina", now=now
            )
            if observed is not None:
                raw = observed.get("value")
        wb_reserve = self._combat_stamina_reserve()
        if cost_unknown:
            decision = stamina_cost_unknown_decision(
                raw, self.config, now,
                extra_reserve=wb_reserve, label=label,
            )
            log_stamina_decision(decision, label)
            self._last_combat_stamina_decision = decision
            return False
        decision = evaluate_stamina_spend(
            raw, cost, self.config, now,
            extra_reserve=wb_reserve, label=label,
        )
        log_stamina_decision(decision, label)
        self._last_combat_stamina_decision = decision
        return decision.allowed

    def _combat_delay_for_stamina_reserve(self) -> bool:
        """Defer to the earliest reserve-allowed moment without spinning."""
        if getattr(self, "_combat_stamina_cost_unknown", False):
            self._combat_stamina_cost_unknown = False
            self.config.task_delay(minute=RESOURCE_REFRESH_RETRY_MINUTES)
            return True
        enabled, _cap = stamina_reserve_settings(self.config)
        if not enabled:
            return False
        need = self._combat_burnout_batch_need()
        if need is None:
            need = self._combat_stage_stamina_cost()
        if need is None:
            need = 1
        now = local_now().replace(microsecond=0)
        raw = getattr(self, "_combat_stamina_raw", None)
        coordinator = ResourceCoordinator(self.config)
        if raw is None:
            coordinator.request("Combat", keys=("stamina",))
            self.config.task_delay(minute=RESOURCE_REFRESH_RETRY_MINUTES)
            coordinator.wait("Combat", "stamina", need)
            return True
        target = next_stamina_spendable_time(
            raw,
            need,
            self.config,
            now=now,
            extra_reserve=self._combat_stamina_reserve(),
        )
        if target is None:
            logger.info(
                "Combat: stamina reserve has no spendable moment in horizon, "
                "delay until next server update"
            )
            self.config.task_delay(server_update=True)
            coordinator.wait("Combat", "stamina", need)
            return True
        if target <= now:
            self.config.task_delay(minute=self.COMBAT_BURNOUT_RECHECK_MINUTES)
            coordinator.wait("Combat", "stamina", need)
            return True
        logger.info(
            f"Combat: stamina reserve blocks spending (current={raw}, need>={need}), "
            f"wait until {target}"
        )
        self.config.task_delay(target=target)
        coordinator.wait("Combat", "stamina", need)
        return True

    def _combat_stamina_reserve_target(self, need, now=None):
        """Return the next reserve-allowed timestamp for ``need`` Energy."""
        enabled, _cap = stamina_reserve_settings(self.config)
        if not enabled:
            return None
        raw = getattr(self, "_combat_stamina_raw", None)
        if raw is None:
            return None
        moment = local_now().replace(microsecond=0) if now is None else now
        return next_stamina_spendable_time(
            raw,
            need,
            self.config,
            now=moment,
            extra_reserve=self._combat_stamina_reserve(),
        )

    def _combat_burnout_enabled(self) -> bool:
        if self._combat_is_farm_task():
            return False
        if self._dungeon_domain() == "UrgentTasks":
            return False
        mode = getattr(self.config, "Combat_BurnoutMode", "Daily")
        return mode is True or mode == "Burnout"

    def _combat_stage_stamina_cost(self) -> int | None:
        """
        Returns:
            int | None: Stamina cost of one run for the configured target,
                None when the target does not consume stamina.
        """
        domain = self._dungeon_domain()
        if domain == "Episode4":
            episode = getattr(self.config, "Combat_EpisodeNumber", 4)
            return EPISODE_STAMINA_COST.get(int(episode))
        if domain == "Saint37":
            return SAINT37_STAMINA_COST
        if domain == "UrgentTasks":
            return URGENT_TASKS_STAMINA_COST.get(self._combat_grade())
        if domain == "Hunt":
            return HUNT_STAMINA_COST.get(self._combat_grade())
        if domain == "SpiritAltar":
            return ALTAR_STAMINA_COST.get(self._combat_grade())
        return None

    def _combat_burnout_stage_cost(self) -> int | None:
        """Compatibility entry for burnout scheduling and existing tests."""
        return self._combat_stage_stamina_cost()

    def _combat_burnout_batch_need(self) -> int | None:
        """
        Stamina needed to start the next burnout run.

        Burnout combat uses the maximum currently affordable count on the
        prepare page, so fixed-count settings must not affect wake-up time.
        The legacy flow wakes for one stage. The global server-managed flow
        waits for one complete 80-stamina unit so fast combat cannot consume
        the partial remainder before a repeat batch can be formed.
        """
        cost = self._combat_burnout_stage_cost()
        if cost is None:
            return None
        if self._uses_server_repeat_combat():
            # The new server-repeat selector consumes 80-stamina Leif units.
            # Waiting for a whole unit prevents the fast-combat remainder from
            # repeatedly spending stamina before a server batch can be formed.
            return SERVER_REPEAT_LEIF_STAMINA
        return cost

    def _combat_burnout_refresh_status(self) -> bool:
        """
        Refresh stored stamina from the main-page resource bar.

        Burnout scheduling runs at the settle points of Combat.run(), which
        are both on the main page, and the main resource bar carries the
        post-burn stamina (plus arena flags as a free bonus for the arena
        burnout mode). A failed OCR may still leave a fresh, unconsumed
        prepare-page observation available to scheduling.

        Pages:
            in: page_main
            out: page_main
        """
        parsed = self.ocr_resource_bar_status(
            layout=RESOURCE_BAR_LAYOUT_MAIN,
            layout_name="Main",
            skip_first_screenshot=False,
            timeout_seconds=self.COMBAT_RESOURCE_BAR_TIMEOUT_SECONDS,
            timeout_count=self.COMBAT_RESOURCE_BAR_TIMEOUT_COUNT,
        )
        self.write_resource_bar_status(parsed)
        if not parsed or "stamina" not in parsed:
            logger.warning("Combat burnout: main stamina unreadable, check fresh resource observation")
            return False
        return True

    def _combat_burnout_schedule(self) -> bool:
        """
        Schedule the next Combat run by stamina regeneration.

        Returns:
            bool: True when burnout mode has scheduled the next run, False
                when the caller should fall back to daily scheduling.
        """
        if not self._combat_burnout_enabled():
            return False

        base_need = self._combat_burnout_batch_need()
        if base_need is None:
            logger.info(
                "Combat burnout: current target consumes leaves instead of stamina, "
                "fallback to daily scheduling"
            )
            return False

        self._combat_burnout_refresh_status()
        coordinator = ResourceCoordinator(self.config)
        now = local_now().replace(microsecond=0)
        observed = coordinator.observation("stamina", now=now)
        wb_reserve = self._combat_stamina_reserve()
        floor = stamina_reserve_floor(self.config, now)
        required = max(wb_reserve, floor)
        need = base_need + required
        # Dashboard values are for display and can predate an entire combat
        # session. Only a fresh, unconsumed observation can authorize a short
        # rerun or anchor recovery. In particular, a missing home flag must
        # never resurrect the old 415/360 after the menu just reported 8.
        if observed is None or (
            observed["value"] < base_need + required
            and observed.get("capacity", observed["total"]) <= 0
        ):
            logger.warning("Combat burnout: stamina or recovery cap unknown, request refresh and retry later")
            coordinator.request("Combat", keys=("stamina",))
            self.config.task_delay(minute=RESOURCE_REFRESH_RETRY_MINUTES)
            coordinator.wait("Combat", "stamina", base_need)
            return True

        value = observed["value"]
        capacity = observed.get("capacity", observed["total"])
        logger.attr("BurnoutStamina", f"{value}/{capacity}")
        logger.attr("BurnoutStaminaNeed", need)
        logger.attr("StaminaReserveFloor", floor)
        logger.attr("StaminaReserveCurrent", value)
        logger.attr("WorldBossReservedStamina", wb_reserve)
        decision = evaluate_stamina_spend(
            value, base_need, self.config, now,
            extra_reserve=wb_reserve, label="CombatBurnout",
        )
        log_stamina_decision(decision, "CombatBurnout")
        if decision.allowed:
            # Stockpiled stamina can afford the batch even above a small or
            # unknown natural cap. Check the fresh amount before cap limits.
            logger.info("Combat burnout: stamina already sufficient, run again shortly")
            self.config.task_delay(minute=self.COMBAT_BURNOUT_RECHECK_MINUTES)
            return True

        if base_need > capacity:
            # A low-level natural cap cannot form a server-repeat unit. Keep
            # the real 80-point gate for external gifts instead of waking on
            # a full but still unaffordable bar over and over.
            self.config.task_delay(server_update=True)
            coordinator.wait("Combat", "stamina", base_need)
            return True

        observed_at = datetime.fromisoformat(observed["at"])
        target = next_stamina_spendable_time(
            value,
            base_need,
            self.config,
            now=now,
            extra_reserve=wb_reserve,
            observed_at=observed_at,
            capacity=capacity,
        )
        if target is None:
            logger.warning(
                "Combat burnout: no spendable moment within horizon, "
                "fallback to server update"
            )
            self.config.task_delay(server_update=True)
            coordinator.wait("Combat", "stamina", base_need)
            return True
        if target <= now:
            logger.info("Combat burnout: stamina already sufficient, run again shortly")
            self.config.task_delay(minute=self.COMBAT_BURNOUT_RECHECK_MINUTES)
            return True

        logger.info(
            f"Combat burnout: stamina {value} -> {need} "
            f"(floor={floor}, wb={wb_reserve}), wait until {target}"
        )
        self.config.task_delay(target=target)
        coordinator.wait("Combat", "stamina", base_need)
        return True

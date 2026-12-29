from module.config.config import TaskDeferred, TaskEnd
from module.exception import SessionInterrupted, SessionRecoveryFailed
from module.logger import logger
from tasks.activity.scheduling import schedule_activity_after_battle
from tasks.arena.burnout import ArenaBurnoutMixin
from tasks.arena.dashboard import ArenaDashboardMixin
from tasks.arena.entry import ArenaEntryMixin, arena_settlement_window
from tasks.arena.npc_combat import ArenaNpcCombatMixin, OcrFastBattleTimes
from tasks.arena.player_combat import ArenaPlayerCombatMixin
from tasks.arena.rewards import ArenaRewardsMixin, next_battle_pass_recheck
from tasks.base.resource_scheduling import ResourceCoordinator
from tasks.base.ui import UI
from tasks.mission_reward.scheduling import should_schedule_mission_reward

__all__ = ["Arena", "OcrFastBattleTimes", "next_battle_pass_recheck"]


class Arena(
    ArenaPlayerCombatMixin,
    ArenaNpcCombatMixin,
    ArenaRewardsMixin,
    ArenaBurnoutMixin,
    ArenaEntryMixin,
    ArenaDashboardMixin,
    UI,
):
    """Run arena entry, dashboard, rewards, NPC combat, and scheduling."""

    @staticmethod
    def _should_schedule_mission_reward_after_npc(rounds_completed: int) -> bool:
        return rounds_completed > 0

    def _should_skip_player_combat_for_npc_daily_budget(self) -> bool:
        budget = getattr(self, "_arena_daily_budget", None)
        reason = getattr(self, "_arena_npc_stop_reason", None)
        if reason in {"review", "wait", "uncertain"}:
            return True
        return bool(budget is not None and budget.active and budget.has_remaining)

    def run(self) -> bool:
        logger.hr("Arena", level=1)
        ResourceCoordinator(self.config).begin("Arena")

        if not self.device.app_is_running():
            from tasks.login.login import Login

            Login(self.config, device=self.device).app_start()

        if not hasattr(self.device, "image") or self.device.image is None:
            self.device.screenshot()

        status = None

        # Fast-path: if task starts inside arena/NPC context, do not force return to main page.
        # This keeps manual "already in arena" starts seamless while preserving
        # the settlement capability flag used to suppress unavailable rewards.
        if (
            getattr(self.config, "Arena_NPCCombat", False)
            and self._is_npc_combat_context()
        ):
            logger.info("Arena: detected NPC combat context, skip goto main")
            status = (
                "settling_npc" if self._is_arena_settling_active() else "entered"
            )

        if status is None:
            status = self.arena_goto(skip_first_screenshot=True)

        if status == "settling_unavailable":
            self._defer_settling_unavailable()

        if status in {"entered", "settling_npc"}:
            self._update_arena_dashboard_snapshot(skip_first_screenshot=True)
            self._arena_entry_status = status
            self._arena_player_completed_rounds = 0
            self._arena_player_exited_cleanly = True
            npc_enabled = bool(getattr(self.config, "Arena_NPCCombat", False))
            player_enabled = self._arena_player_combat_enabled()

            if npc_enabled:
                try:
                    success = self._run_npc_combat(skip_first_screenshot=True)
                except (SessionInterrupted, SessionRecoveryFailed) as error:
                    # Login ends maintenance handling after it has scheduled
                    # every affected task, including rewards and activities.
                    if not isinstance(error.__cause__, TaskEnd):
                        self._schedule_after_npc(False)
                    raise
                if not success and self._arena_entry_status == "settling_unavailable":
                    self._defer_settling_unavailable()
                player_ok = True
                if (
                    success
                    and player_enabled
                    and self._arena_entry_status == "entered"
                ):
                    if self._should_skip_player_combat_for_npc_daily_budget():
                        logger.info(
                            "Arena: skip regular player combat while NPC daily "
                            "budget has remaining quota or pending review/wait"
                        )
                    else:
                        flags = self._stored_arena_flag_status()
                        if flags is None or flags[0] > 0:
                            self._run_player_combat(skip_first_screenshot=True)
                            player_ok = getattr(
                                self, "_arena_player_exited_cleanly", True
                            )
                # Record combat progress and the next run before reward popups
                # can interrupt the session after the last consuming action.
                run_success = success and player_ok
                self._schedule_after_npc(run_success)
                if run_success and self._arena_entry_status == "entered":
                    self._claim_weekly_battle_rewards(skip_first_screenshot=True)
                    self._claim_battle_pass_rewards(skip_first_screenshot=True)
                return run_success

            if player_enabled:
                if self._arena_entry_status == "entered":
                    player_completed = self._run_player_combat(skip_first_screenshot=True)
                    player_ok = getattr(self, "_arena_player_exited_cleanly", True)
                    if player_completed > 0:
                        if should_schedule_mission_reward(self.config):
                            self.config.task_call("MissionReward", force_call=False)
                        schedule_activity_after_battle(self.config, arena=True)
                    if not player_ok:
                        self.config.task_delay(success=False)
                        return False
                    ResourceCoordinator(self.config).request("Arena", keys=("arena_flag",))
                    self._arena_delay_after_run()
                    self._claim_weekly_battle_rewards(skip_first_screenshot=True)
                    self._claim_battle_pass_rewards(skip_first_screenshot=True)
                    return True
                logger.info(
                    "Arena: skip regular player combat during settlement window"
                )

            ResourceCoordinator(self.config).request("Arena", keys=("arena_flag",))
            self._arena_delay_after_run()
            return True

        self.config.task_delay(success=False)
        return False

    def _defer_settling_unavailable(self) -> None:
        start, end = arena_settlement_window(now=None, server_update=self._arena_server_update())
        logger.warning(
            "Arena: settlement window active (%s ~ %s) but arena entry is "
            "unavailable; deferring to next server update without counting a failure",
            start.isoformat(timespec="seconds"),
            end.isoformat(timespec="seconds"),
        )
        self.config.task_delay(server_update=True)
        raise TaskDeferred("Arena unavailable during weekly settlement window")

    def _schedule_after_npc(self, success: bool) -> None:
        budget = getattr(self, "_arena_daily_budget", None)
        reason = getattr(self, "_arena_npc_stop_reason", None)
        total_completed = getattr(self, "_arena_npc_completed_rounds", 0) + getattr(
            self, "_arena_player_completed_rounds", 0
        )
        if self._should_schedule_mission_reward_after_npc(total_completed):
            if budget is not None and budget.needs_daily:
                budget.request_review()
            if should_schedule_mission_reward(self.config):
                self.config.task_call("MissionReward", force_call=False)
            schedule_activity_after_battle(self.config, arena=True)
        if budget is not None and budget.active:
            if reason == "review":
                self.config.task_call("MissionReward", force_call=False)
            if budget.pending is not None:
                logger.warning("Arena: unresolved daily round; do not repeat consumption")
            if budget.needs_daily or budget.has_remaining or budget.pending is not None:
                ResourceCoordinator(self.config).request("Arena", keys=("arena_flag",))
                self.config.task_delay(minute=budget.retry_minutes)
                flags = self._stored_arena_flag_status()
                if (reason == "wait" and flags is not None and flags[0] == 0
                        and budget.pending is None and success):
                    ResourceCoordinator(self.config).wait("Arena", "arena_flag", 1)
                return
        if not success:
            if reason == "interrupted":
                self.config.task_delay(server_update=True)
            else:
                self.config.task_delay(success=False)
            return
        ResourceCoordinator(self.config).request("Arena", keys=("arena_flag",))
        self._arena_delay_after_run()

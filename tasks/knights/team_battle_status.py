from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import ClassVar

from module.logger import logger
from module.notify import handle_notify

GVG_WINDOW_STATE_SCHEMA_VERSION = 1
GVG_WINDOW_STATE_SOURCE = "AutoEpicSeven.KnightsTeamBattle"
GVG_WINDOW_STATE_PATH = Path(__file__).resolve().parents[2] / "log" / "gvg_window_state.json"
GVG_CST = timezone(timedelta(hours=8))


def _to_cst(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=GVG_CST)
    return dt.astimezone(GVG_CST)


def _write_json_atomic(path: Path, payload: dict) -> None:
    tmp_path = path.with_suffix(f"{path.suffix}.tmp")
    path.parent.mkdir(parents=True, exist_ok=True)
    with tmp_path.open("w", encoding="utf-8", newline="\n") as fp:
        json.dump(payload, fp, ensure_ascii=False, indent=2)
        fp.write("\n")
    os.replace(tmp_path, path)


@dataclass(frozen=True)
class TeamBattleCrestStatus:
    TOTAL_ATTACKS: ClassVar[int] = 3

    current: int
    remain: int
    total: int

    def is_valid(self) -> bool:
        # Epic Seven Guild War always grants exactly three attacks. Keeping
        # this as a hard semantic check prevents OCR spill from a neighbouring
        # digit (for example, reading 3/3 as 3/34) from reaching the dashboard
        # or reminder scheduler as an otherwise well-formed counter.
        return (
            self.total == self.TOTAL_ATTACKS
            and 0 <= self.current <= self.total
            and 0 <= self.remain <= self.total
        )

    def to_counter(self) -> str:
        return f"{self.current}/{self.total}"

    def has_unused_attack(self) -> bool:
        return self.remain > 0


class KnightsTeamBattleStatusMixin:
    TEAM_BATTLE_DASHBOARD_LOCKED_TEXT = "未开放"
    TEAM_BATTLE_DASHBOARD_INVALID_TEXT = "识别失败"
    TEAM_BATTLE_DASHBOARD_NOT_ENOUGH_PEOPLE_TEXT = "人数不足"
    TEAM_BATTLE_SCHEDULE_HOUR = 11
    TEAM_BATTLE_START_WEEKDAY_END_WEEKDAY = (
        (0, 1),  # Mon 11:00 -> Tue 11:00
        (2, 3),  # Wed 11:00 -> Thu 11:00
        (4, 5),  # Fri 11:00 -> Sat 11:00
    )

    @classmethod
    def _get_active_team_battle_end(cls, now: datetime | None = None) -> datetime | None:
        now = (now or datetime.now()).replace(microsecond=0)
        week_start = (now - timedelta(days=now.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0
        )

        for start_weekday, end_weekday in cls.TEAM_BATTLE_START_WEEKDAY_END_WEEKDAY:
            start = week_start + timedelta(days=start_weekday)
            start = start.replace(hour=cls.TEAM_BATTLE_SCHEDULE_HOUR)
            end = week_start + timedelta(days=end_weekday)
            end = end.replace(hour=cls.TEAM_BATTLE_SCHEDULE_HOUR)
            if start <= now < end:
                return end

        return None

    # team battle reminder
    def _reset_team_battle_status_runtime(self) -> None:
        self._team_battle_next_delay_target = None

    def _set_team_battle_dashboard_value(self, value: str) -> None:
        self.config.stored.TeamBattle.value = value

    def _gvg_window_state_target_path(self) -> Path:
        override = getattr(self, "_gvg_window_state_path", None)
        return Path(override) if override is not None else GVG_WINDOW_STATE_PATH

    def _export_gvg_window_state(
        self,
        *,
        active_war: bool,
        war_end: datetime | None,
        crests_remain: int,
        crests_total: int,
        now: datetime | None = None,
    ) -> bool:
        now_cst = _to_cst(now or datetime.now(tz=GVG_CST)).replace(microsecond=0)
        if active_war and war_end is not None:
            war_end_cst = _to_cst(war_end).replace(microsecond=0)
            remaining_minutes: float | None = round(
                max((war_end_cst - now_cst).total_seconds() / 60.0, 0.0), 2
            )
            war_end_at: str | None = war_end_cst.isoformat()
            within_last_4h = bool(0 < remaining_minutes <= 240)
        else:
            active_war = False
            remaining_minutes = None
            war_end_at = None
            within_last_4h = False

        payload = {
            "schema_version": GVG_WINDOW_STATE_SCHEMA_VERSION,
            "updated_at": now_cst.isoformat(),
            "active_war": active_war,
            "war_end_at": war_end_at,
            "remaining_minutes": remaining_minutes,
            "crests_remain": int(crests_remain),
            "crests_total": int(crests_total),
            "within_last_4h": within_last_4h,
            "source": GVG_WINDOW_STATE_SOURCE,
        }
        target = self._gvg_window_state_target_path()
        try:
            _write_json_atomic(target, payload)
            return True
        except (OSError, TypeError, ValueError) as exc:
            logger.warning(f"Failed to export gvg_window_state.json to {target}: {exc}")
            return False

    def _export_inactive_gvg_window_state(self, *, now: datetime | None = None) -> bool:
        return self._export_gvg_window_state(
            active_war=False,
            war_end=None,
            crests_remain=0,
            crests_total=TeamBattleCrestStatus.TOTAL_ATTACKS,
            now=now,
        )

    def _update_team_battle_dashboard_locked(self) -> None:
        logger.attr("TeamBattleStatus", self.TEAM_BATTLE_DASHBOARD_LOCKED_TEXT)
        self._set_team_battle_dashboard_value(self.TEAM_BATTLE_DASHBOARD_LOCKED_TEXT)
        self._team_battle_next_delay_target = None
        self._export_inactive_gvg_window_state()

    def _update_team_battle_dashboard_invalid(self) -> None:
        logger.attr("TeamBattleStatus", self.TEAM_BATTLE_DASHBOARD_INVALID_TEXT)
        self._set_team_battle_dashboard_value(self.TEAM_BATTLE_DASHBOARD_INVALID_TEXT)
        self._team_battle_next_delay_target = None
        logger.info("Skip exporting gvg_window_state.json on invalid OCR status")

    def _update_team_battle_dashboard_not_enough_people(self) -> None:
        logger.attr("TeamBattleStatus", self.TEAM_BATTLE_DASHBOARD_NOT_ENOUGH_PEOPLE_TEXT)
        self._set_team_battle_dashboard_value(self.TEAM_BATTLE_DASHBOARD_NOT_ENOUGH_PEOPLE_TEXT)
        self._team_battle_next_delay_target = None
        self._export_inactive_gvg_window_state()

    def _update_team_battle_dashboard_counter(self, status: TeamBattleCrestStatus) -> None:
        logger.attr("TeamBattleStatus", status.to_counter())
        self._set_team_battle_dashboard_value(status.to_counter())
        if not status.is_valid():
            logger.info(f"Skip exporting gvg_window_state.json on invalid counter {status.to_counter()}")
            return
        now = datetime.now(tz=GVG_CST).replace(microsecond=0)
        war_end = self._get_active_team_battle_end(now)
        if war_end is None:
            self._export_inactive_gvg_window_state(now=now)
            return
        self._export_gvg_window_state(
            active_war=True,
            war_end=war_end,
            crests_remain=status.remain,
            crests_total=status.total,
            now=now,
        )

    def _get_team_battle_reminder_lead_minutes(self) -> int:
        value = self.config.KnightsTeamBattle_ReminderLeadMinutes
        try:
            return max(int(value), 0)
        except (TypeError, ValueError):
            logger.warning(f"Invalid TeamBattleReminderLeadMinutes: {value}, fallback to 60")
            return 60

    def _send_or_schedule_team_battle_reminder(self, status: TeamBattleCrestStatus) -> None:
        self._team_battle_next_delay_target = None

        if not self.config.KnightsTeamBattle_Reminder:
            return
        if not status.is_valid():
            return
        if not status.has_unused_attack():
            logger.info("Team battle reminder skipped, no unused attacks left")
            return

        now = datetime.now().replace(microsecond=0)
        end_time = self._get_active_team_battle_end(now)
        if end_time is None:
            logger.info("Team battle reminder skipped, current time is outside active war schedule")
            return

        # Guild war OCR x/y is remaining_attacks / total_attacks.
        lead = timedelta(minutes=self._get_team_battle_reminder_lead_minutes())
        reminder_time = end_time - lead
        end_text = end_time.strftime("%Y-%m-%d %H:%M:%S")
        last_end = self.config.KnightsTeamBattle_ReminderLastEnd or ""

        if last_end == end_text:
            logger.info(f"Team battle reminder already sent for war ending at {end_text}")
            return

        if now < reminder_time:
            logger.info(f"Team battle reminder scheduled at {reminder_time}")
            self._team_battle_next_delay_target = reminder_time
            return

        config_name = getattr(self.config, "config_name", "alas")
        title = f"AES <{config_name}> 团战提醒"
        content = (
            f"当前团战刀数 {status.to_counter()}，仍有 {status.remain} 刀未出。\n"
            f"本轮团战将在 {end_text} 结束，请尽快处理。"
        )
        if handle_notify(
            self.config.Error_OnePushConfig,
            system_notification=getattr(self.config, 'Error_SystemNotification', None),
            title=title,
            content=content,
        ):
            logger.info("Team battle reminder sent")
            self.config.KnightsTeamBattle_ReminderLastEnd = end_text
        else:
            logger.warning("Team battle reminder notify failed")

    def _get_team_battle_next_delay_target(self) -> datetime | None:
        return getattr(self, "_team_battle_next_delay_target", None)

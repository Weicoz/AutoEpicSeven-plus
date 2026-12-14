from datetime import datetime, timedelta

from module.config import server
from module.config.utils import (
    get_server_last_update,
    server_time_offset,
)
from module.config.utils import (
    get_server_next_update as _utils_get_server_next_update,
)
from module.logger import logger
from module.ocr.language import resolve_ocr_lang

get_server_next_update = _utils_get_server_next_update

DAILY_PLAN_PATH = "MissionReward.MissionReward.DailyPlan"
STAMINA_MISSIONS = frozenset(("stamina_50", "stamina_100", "stamina_150"))
CORE_MISSIONS = frozenset(("core_1", "core_2", "core_3"))
ARENA_MISSIONS = frozenset(("arena_5", "arena_10"))
ALL_DAILY_MISSION_KEYS = (
    STAMINA_MISSIONS
    | CORE_MISSIONS
    | ARENA_MISSIONS
    | frozenset(("login", "gacha", "flower", "hero", "equipment"))
)
DAILY_COALESCE_MINUTES = 4
DAILY_COALESCE_MIN_RESET_BUFFER_MINUTES = 10
DAILY_COALESCE_HOARDING_EXTRA_MINUTES = 5
_COALESCE_CHAIN = (
    "Gacha",
    "SanctuaryDaily",
    "Mail",
    "Store",
    "PetsGift",
    "DataUpdate",
    "Arena",
    "Combat",
)
_CHEAP_DAILY_CONTRIBUTORS = {
    "Gacha": "gacha",
    "SanctuaryDaily": "flower",
}


def daily_priority_enabled(config) -> bool:
    """Read supported daily-priority switches without task-bound defaults."""
    package = getattr(config, "Emulator_PackageName", None)
    supported = package and (
        server.is_cn_server(package)
        or (server.is_oversea_server(package) and resolve_ocr_lang(config) == "cn")
    )
    if not supported:
        return False
    return all(
        config.cross_get(path, default=default)
        for path, default in (
            ("MissionReward.Scheduler.Enable", False),
            ("MissionReward.MissionReward.ClaimDailyRewards", True),
            ("MissionReward.MissionReward.DailyPriority", True),
        )
    )


def daily_snapshot_context(config) -> dict[str, str]:
    """Identify the server and recognition language that produced a snapshot."""
    package = getattr(config, "Emulator_PackageName", "")
    return {
        "server": server.normalize_server(package),
        "language": resolve_ocr_lang(config),
    }


def _current_daily_plan(config) -> dict | None:
    """Return a valid snapshot from the current server day, never a cached one."""
    plan = config.cross_get(DAILY_PLAN_PATH, default=None)
    if not isinstance(plan, dict):
        return None
    # The server day alone does not identify the mission list: two packages can
    # share a configured reset time, and a language change invalidates OCR
    # evidence. Legacy snapshots lack this context and must be scanned again.
    if any(plan.get(key) != value for key, value in daily_snapshot_context(config).items()):
        return None
    day = plan.get("day")
    if not isinstance(day, str):
        return None
    try:
        day = datetime.fromisoformat(day)
    except ValueError:
        return None
    update = config.cross_get(
        "MissionReward.Scheduler.ServerUpdate", default=config.Scheduler_ServerUpdate
    )
    if day != get_server_last_update(update):
        return None
    points = plan.get("points")
    if type(points) is not int or points < 0:
        return None
    if type(plan.get("rewards_claimed")) is not bool:
        return None
    missions = plan.get("missions")
    if not isinstance(missions, list):
        return None
    for mission in missions:
        if not isinstance(mission, dict) or not isinstance(mission.get("key"), str):
            return None
        current, total, reward = (
            mission.get("current"), mission.get("total"), mission.get("points")
        )
        if any(type(value) is not int for value in (current, total, reward)):
            return None
        if total <= 0 or not 0 <= current <= total or reward < 0:
            return None
    return plan


def should_schedule_mission_reward(config) -> bool:
    """
    Return whether another task should pull MissionReward forward.

    A full counter only blocks calls when it was observed during the current
    server day. This prevents yesterday's 100-point snapshot from suppressing
    the first reward check after the daily reset.
    """
    if daily_priority_enabled(config):
        plan = _current_daily_plan(config)
        if plan is not None and plan["points"] >= 100 and plan["rewards_claimed"]:
            logger.info("MissionReward: current daily target and all rewards confirmed")
            return False
        return True

    daily = config.stored.DailyActivity
    last_update = get_server_last_update(config.Scheduler_ServerUpdate)
    if daily.time < last_update:
        return True
    if daily.value >= daily.total:
        logger.info(
            f"MissionReward: daily activity already full ({daily.value}/{daily.total}), "
            "skip task call"
        )
        return False
    return True


def _parse_schedule_time(value) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return None
    return None


def _has_due_later_daily_task(config, source: str, now: datetime) -> bool:
    if source not in _COALESCE_CHAIN:
        return False
    start = _COALESCE_CHAIN.index(source) + 1
    for task in _COALESCE_CHAIN[start:]:
        if not config.cross_get(f"{task}.Scheduler.Enable", default=False):
            continue
        next_run = _parse_schedule_time(
            config.cross_get(f"{task}.Scheduler.NextRun", default=None)
        )
        if next_run is not None and next_run <= now:
            return True
    return False


def _next_server_update_at(daily_trigger, reference_now: datetime | None) -> datetime:
    """Resolve the next server reset using ``reference_now`` when supplied.

    If a caller or test patches ``get_server_next_update`` on this module,
    honor that patch; otherwise compute the reset directly from
    ``reference_now`` so the coalescing window and reset guard share one clock.
    """
    if reference_now is None or get_server_next_update is not _utils_get_server_next_update:
        return get_server_next_update(daily_trigger)
    triggers = (
        daily_trigger.replace(" ", "").split(",")
        if isinstance(daily_trigger, str)
        else daily_trigger
    )
    diff = server_time_offset()
    candidates = []
    for item in triggers:
        hour, minute = (int(part) for part in item.split(":"))
        future = reference_now.replace(hour=hour, minute=minute, second=0, microsecond=0) + diff
        seconds = (future - reference_now).total_seconds() % 86400
        if seconds == 0:
            seconds = 86400
        candidates.append(reference_now + timedelta(seconds=seconds))
    return min(candidates)


def _coalesce_reset_buffer(config) -> timedelta:
    raw_hoarding = config.cross_get("Alas.Optimization.TaskHoardingDuration", default=0)
    if isinstance(raw_hoarding, bool):
        hoarding_minutes = 0
    else:
        try:
            hoarding_minutes = max(0, int(raw_hoarding))
        except (TypeError, ValueError):
            hoarding_minutes = 0
    minutes = max(
        DAILY_COALESCE_MIN_RESET_BUFFER_MINUTES,
        hoarding_minutes + DAILY_COALESCE_HOARDING_EXTRA_MINUTES,
    )
    return timedelta(minutes=minutes)


def _complete_daily_plan(config) -> dict | None:
    plan = _current_daily_plan(config)
    if plan is None or not plan["rewards_claimed"]:
        return None
    keys = [mission["key"] for mission in plan["missions"]]
    if len(keys) != len(ALL_DAILY_MISSION_KEYS) or set(keys) != ALL_DAILY_MISSION_KEYS:
        return None
    return plan


def schedule_mission_reward_review(
    config,
    *,
    source: str | None = None,
    now: datetime | None = None,
) -> str:
    """Schedule MissionReward now, or coalesce short cheap-contributor reviews.

    Cheap single-action contributors (Gacha, SanctuaryDaily) only add 15 points
    each. When a complete current-day DailyPlan already exists, all remaining
    cheap contributors combined still stay below 100 points, and at least one
    later daily-chain task is already due now, defer MissionReward by a short
    bounded coalescing window (strictly before server reset) instead of cutting
    into the middle of the daily queue. Arena/Combat will pull MissionReward
    immediately after finishing their batch, and even if all later tasks skip
    or fail, the bounded coalescing timer still triggers MissionReward so no
    reward chest is ever missed.

    Returns:
        str: ``"skipped"``, ``"deferred"``, or ``"called"``.
    """
    if not should_schedule_mission_reward(config):
        return "skipped"

    if (
        source in _CHEAP_DAILY_CONTRIBUTORS
        and daily_priority_enabled(config)
        and callable(getattr(config, "cross_set", None))
    ):
        plan = _complete_daily_plan(config)
        if plan is not None:
            cheap_remaining_points = sum(
                mission["points"]
                for mission in plan["missions"]
                if mission["key"] in _CHEAP_DAILY_CONTRIBUTORS.values()
                and mission["current"] < mission["total"]
            )
            max_possible_points = plan["points"] + cheap_remaining_points
            current_now = (now or datetime.now()).replace(microsecond=0)
            update = config.cross_get(
                "MissionReward.Scheduler.ServerUpdate",
                default=config.Scheduler_ServerUpdate,
            )
            next_update = _next_server_update_at(update, current_now)
            target = (current_now + timedelta(minutes=DAILY_COALESCE_MINUTES)).replace(
                microsecond=0
            )
            reset_buffer = _coalesce_reset_buffer(config)
            current_next = _parse_schedule_time(
                config.cross_get("MissionReward.Scheduler.NextRun", default=None)
            )
            if (
                max_possible_points < 100
                and target + reset_buffer < next_update
                and current_next is not None
                and current_next > current_now
                and _has_due_later_daily_task(config, source, current_now)
            ):
                chosen = min(current_next, target)
                from tasks.mission_reward.planning import mark_deferred_daily_review

                mark_deferred_daily_review(config)
                config.cross_set("MissionReward.Scheduler.NextRun", chosen)
                logger.info(
                    f"MissionReward: coalesce review after {source} "
                    f"(points={plan['points']}, max_pending={max_possible_points}/100, "
                    f"next_run={chosen})"
                )
                return "deferred"

    config.task_call("MissionReward", force_call=False)
    return "called"

"""Next-03:00 natural stamina reserve gate for every automated Energy consumer.

Owner rule (2026-12-21):
    floor(now) = clamp(cap - ceil(minutes_until_next_0300 / regen_min), 0, cap)
    Asia/Shanghai, next 03:00.
    Consume only when current Energy > floor and the single spend keeps
    ``current - cost >= floor``. Never buy stamina with Skystone or any
    other currency.

Parameters: cap=360 (configurable override), regen_min=5 minutes per point.
The rule is enabled by default through ``Combat.Combat.StaminaReserveNext0300``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from module.logger import logger

SHANGHAI_TZ = timezone(timedelta(hours=8))
STAMINA_RESET_HOUR = 3
STAMINA_REGEN_MINUTES = 5
STAMINA_REGEN_SECONDS = STAMINA_REGEN_MINUTES * 60
DEFAULT_STAMINA_CAP = 360

STAMINA_RESERVE_ENABLE_PATH = "Combat.Combat.StaminaReserveNext0300"
STAMINA_CAP_PATH = "Combat.Combat.StaminaCap"


def local_now() -> datetime:
    """Return the current Asia/Shanghai wall clock as a naive timestamp."""
    return datetime.now(SHANGHAI_TZ).replace(tzinfo=None)


def _to_shanghai(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(SHANGHAI_TZ)
    if not isinstance(now, datetime):
        raise TypeError(f"now must be datetime, got {type(now).__name__}")
    if now.tzinfo is None:
        # Scheduler timestamps are naive local wall-clock values; the owner's
        # rule pins the account timezone to Asia/Shanghai.
        return now.replace(tzinfo=SHANGHAI_TZ)
    return now.astimezone(SHANGHAI_TZ)


def next_stamina_reset(now: datetime | None = None) -> datetime:
    """Return the next Asia/Shanghai 03:00 boundary strictly after ``now``."""
    current = _to_shanghai(now)
    reset = current.replace(
        hour=STAMINA_RESET_HOUR, minute=0, second=0, microsecond=0
    )
    if reset <= current:
        reset += timedelta(days=1)
    return reset


def seconds_until_next_reset(now: datetime | None = None) -> float:
    current = _to_shanghai(now)
    return max(0.0, (next_stamina_reset(current) - current).total_seconds())


def _normalize_cap(cap) -> int:
    try:
        value = int(cap)
    except (TypeError, ValueError):
        logger.warning(f"Stamina reserve: invalid cap={cap!r}, fallback to {DEFAULT_STAMINA_CAP}")
        return DEFAULT_STAMINA_CAP
    if value <= 0:
        logger.warning(f"Stamina reserve: cap={value} <= 0, fallback to {DEFAULT_STAMINA_CAP}")
        return DEFAULT_STAMINA_CAP
    return value


def compute_stamina_reserve_floor(
    now: datetime | None = None,
    *,
    cap: int = DEFAULT_STAMINA_CAP,
    regen_minutes: int = STAMINA_REGEN_MINUTES,
    enabled: bool = True,
) -> int:
    """Compute ``clamp(cap - ceil(minutes_until_0300 / regen_min), 0, cap)``."""
    if not enabled:
        return 0
    cap = _normalize_cap(cap)
    try:
        regen = int(regen_minutes)
    except (TypeError, ValueError):
        regen = STAMINA_REGEN_MINUTES
    regen = max(1, regen)
    seconds = seconds_until_next_reset(now)
    missing_points = math.ceil(seconds / (regen * 60))
    return max(0, min(cap, cap - missing_points))


def _config_value(config, path: str, attr: str, default):
    if config is None:
        return default
    missing = object()
    try:
        from tasks.base.resource_scheduling import config_value

        value = config_value(config, path, missing)
    except Exception:  # noqa: BLE001 - config stubs in offline callers
        value = missing
    if value is not missing and value is not None:
        return value
    modified = getattr(config, "modified", None)
    if isinstance(modified, dict) and path in modified:
        return modified[path]
    value = getattr(config, attr, missing)
    if value is not missing and value is not None:
        return value
    return default


def stamina_reserve_settings(config) -> tuple[bool, int]:
    """Return ``(enabled, cap)`` from configuration with safe defaults."""
    enabled_raw = _config_value(
        config, STAMINA_RESERVE_ENABLE_PATH, "Combat_StaminaReserveNext0300", True
    )
    enabled = bool(enabled_raw)
    cap_raw = _config_value(
        config, STAMINA_CAP_PATH, "Combat_StaminaCap", DEFAULT_STAMINA_CAP
    )
    return enabled, _normalize_cap(cap_raw)


def stamina_reserve_floor(config, now: datetime | None = None) -> int:
    """Return the configured next-03:00 reserve floor for ``now``."""
    enabled, cap = stamina_reserve_settings(config)
    return compute_stamina_reserve_floor(now, cap=cap, enabled=enabled)


def stamina_reserve_required(
    config, now: datetime | None = None, *, extra_reserve: int = 0
) -> tuple[int, int]:
    """Combine the 03:00 floor with an existing protected reserve.

    Returns ``(required, floor)`` where ``required`` is the stricter lower
    bound.
    """
    floor = stamina_reserve_floor(config, now)
    try:
        extra = max(0, int(extra_reserve or 0))
    except (TypeError, ValueError):
        extra = 0
    return max(floor, extra), floor


@dataclass(frozen=True)
class StaminaSpendDecision:
    allowed: bool
    current: int | None
    cost: int
    floor: int
    required: int
    spendable: int
    remaining: int | None
    reason: str
    enabled: bool = True


def evaluate_stamina_spend(
    current: int | None,
    cost: int = 0,
    config=None,
    now: datetime | None = None,
    *,
    extra_reserve: int = 0,
    label: str = "stamina",
) -> StaminaSpendDecision:
    """Decide whether spending ``cost`` Energy is allowed right now.

    ``current`` is the owned Energy balance before the spend. ``extra_reserve``
    is an independent protected balance (for example the world-boss reserve);
    the stricter of the two lower bounds wins.
    """
    enabled, cap = stamina_reserve_settings(config)
    floor = compute_stamina_reserve_floor(now, cap=cap, enabled=enabled)
    try:
        cost_value = max(0, int(cost or 0))
    except (TypeError, ValueError):
        cost_value = 0
    try:
        extra = max(0, int(extra_reserve or 0))
    except (TypeError, ValueError):
        extra = 0
    required = max(floor, extra)
    if current is None:
        return StaminaSpendDecision(
            allowed=False,
            current=None,
            cost=cost_value,
            floor=floor,
            required=required,
            spendable=0,
            remaining=None,
            reason="stamina_unknown",
            enabled=enabled,
        )
    try:
        current_value = int(current)
    except (TypeError, ValueError):
        return StaminaSpendDecision(
            allowed=False,
            current=None,
            cost=cost_value,
            floor=floor,
            required=required,
            spendable=0,
            remaining=None,
            reason="stamina_invalid",
            enabled=enabled,
        )
    spendable = max(0, current_value - required)
    if current_value <= required:
        return StaminaSpendDecision(
            allowed=False,
            current=current_value,
            cost=cost_value,
            floor=floor,
            required=required,
            spendable=0,
            remaining=current_value,
            reason="floor_not_exceeded",
            enabled=enabled,
        )
    if current_value - cost_value < required:
        return StaminaSpendDecision(
            allowed=False,
            current=current_value,
            cost=cost_value,
            floor=floor,
            required=required,
            spendable=spendable,
            remaining=current_value - cost_value,
            reason="spend_would_breach_floor",
            enabled=enabled,
        )
    return StaminaSpendDecision(
        allowed=True,
        current=current_value,
        cost=cost_value,
        floor=floor,
        required=required,
        spendable=spendable,
        remaining=current_value - cost_value,
        reason="allowed",
        enabled=enabled,
    )


def log_stamina_decision(decision: StaminaSpendDecision, label: str = "stamina") -> None:
    """Write a desensitized audit line with floor and current Energy."""
    current_text = "unknown" if decision.current is None else decision.current
    logger.info(
        f"StaminaReserve[{label}]: floor={decision.floor} current={current_text} "
        f"cost={decision.cost} required={decision.required} "
        f"spendable={decision.spendable} allowed={decision.allowed} "
        f"reason={decision.reason}"
    )
    logger.attr("StaminaReserveFloor", decision.floor)
    logger.attr("StaminaCurrent", current_text)
    logger.attr("StaminaReserveRequired", decision.required)
    logger.attr("StaminaReserveAllowed", decision.allowed)


def stamina_spendable(
    current: int | None,
    config=None,
    now: datetime | None = None,
    *,
    extra_reserve: int = 0,
) -> int | None:
    """Return Energy spendable above the active reserve floor."""
    if current is None:
        return None
    decision = evaluate_stamina_spend(
        current, 0, config, now, extra_reserve=extra_reserve
    )
    return decision.spendable


def _predict_stamina(
    current: int,
    cap: int,
    regen_minutes: int,
    elapsed_seconds: float,
) -> int:
    if current >= cap:
        return current
    ticks = int(max(0.0, elapsed_seconds) // (regen_minutes * 60))
    return min(cap, current + ticks)


def next_stamina_spendable_time(
    current: int | None,
    cost: int,
    config=None,
    now: datetime | None = None,
    *,
    extra_reserve: int = 0,
    observed_at: datetime | None = None,
    capacity: int | None = None,
    horizon_hours: int = 48,
) -> datetime | None:
    """Earliest time when ``current`` reaches a spendable balance.

    Models natural recovery as whole 5-minute ticks from ``observed_at`` (or
    ``now``) capped at ``capacity``, and evaluates the reserve floor at every
    recovery tick and every 03:00 boundary. Returns ``None`` if no allowed
    moment exists within the horizon. Naive inputs produce naive outputs in
    Asia/Shanghai wall time.
    """
    if current is None:
        return None
    try:
        current_value = int(current)
    except (TypeError, ValueError):
        return None
    try:
        cost_value = max(0, int(cost or 0))
    except (TypeError, ValueError):
        cost_value = 0
    base_now = _to_shanghai(now)
    anchor = _to_shanghai(observed_at) if observed_at is not None else base_now
    _, config_cap = stamina_reserve_settings(config)
    predict_cap = _normalize_cap(capacity if capacity and int(capacity) > 0 else config_cap)
    try:
        regen_minutes = max(1, STAMINA_REGEN_MINUTES)
    except (TypeError, ValueError):
        regen_minutes = STAMINA_REGEN_MINUTES
    regen_seconds = regen_minutes * 60
    horizon = base_now + timedelta(hours=max(1, int(horizon_hours)))

    def decision_at(moment: datetime) -> StaminaSpendDecision:
        elapsed = max(0.0, (moment - anchor).total_seconds())
        predicted = _predict_stamina(current_value, predict_cap, regen_minutes, elapsed)
        return evaluate_stamina_spend(
            predicted, cost_value, config, moment,
            extra_reserve=extra_reserve,
        )

    candidates: list[datetime] = [base_now]
    reset = next_stamina_reset(base_now)
    while reset <= horizon:
        if reset >= base_now:
            candidates.append(reset)
        reset += timedelta(days=1)
    # Natural recovery ticks are anchored at the observation stamp so partial
    # progress toward the next point is not lost across repeated scheduling.
    elapsed_to_now = max(0.0, (base_now - anchor).total_seconds())
    first_tick = int(elapsed_to_now // regen_seconds) + 1
    max_ticks = int((horizon - anchor).total_seconds() // regen_seconds)
    for tick in range(first_tick, max_ticks + 1):
        moment = anchor + timedelta(seconds=tick * regen_seconds)
        if moment >= base_now:
            candidates.append(moment)
    for moment in sorted(set(candidates)):
        if decision_at(moment).allowed:
            if now is not None and now.tzinfo is None:
                return moment.replace(tzinfo=None)
            if now is None and observed_at is None:
                return moment.replace(tzinfo=None)
            return moment
    return None

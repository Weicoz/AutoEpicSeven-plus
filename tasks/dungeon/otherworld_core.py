"""Fail-closed Otherworld Ogre spectral-core burn planner, zero-spend guard, and Shadow Commission overflow warning."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any

from module.logger import logger
from tasks.base.resource_scheduling import ResourceCoordinator

DEFAULT_SHADOW_COMMISSION_TOTAL = 30
DEFAULT_SHADOW_COMMISSION_WARN_THRESHOLD = 25

_MISSING = object()


def _strict_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def plan_otherworld_core_burn(
    *,
    enabled: Any,
    spectral_core: Any,
    threshold: Any,
    max_runs: Any,
    min_reserve: Any,
    core_cost_per_run: Any = 1,
) -> dict[str, Any]:
    """Pure Fail-Closed decision for automatic Otherworld Ogre spectral-core burning."""
    if enabled is not True:
        return {
            "should_burn": False,
            "planned_runs": 0,
            "reason": "disabled",
            "spectral_core": spectral_core,
            "spendable": 0,
        }

    core_val = _strict_int(spectral_core)
    if core_val is None or core_val < 0:
        return {
            "should_burn": False,
            "planned_runs": 0,
            "reason": "invalid_spectral_core",
            "spectral_core": spectral_core,
            "spendable": 0,
        }

    threshold_val = _strict_int(threshold)
    if threshold_val is None or threshold_val < 1:
        return {
            "should_burn": False,
            "planned_runs": 0,
            "reason": "invalid_threshold",
            "spectral_core": core_val,
            "spendable": 0,
        }

    max_runs_val = _strict_int(max_runs)
    if max_runs_val is None or max_runs_val < 1:
        return {
            "should_burn": False,
            "planned_runs": 0,
            "reason": "invalid_max_runs",
            "spectral_core": core_val,
            "spendable": 0,
        }

    min_reserve_val = _strict_int(min_reserve)
    if min_reserve_val is None or min_reserve_val < 0:
        return {
            "should_burn": False,
            "planned_runs": 0,
            "reason": "invalid_min_reserve",
            "spectral_core": core_val,
            "spendable": 0,
        }

    cost_val = _strict_int(core_cost_per_run)
    if cost_val is None or cost_val < 1:
        return {
            "should_burn": False,
            "planned_runs": 0,
            "reason": "invalid_core_cost",
            "spectral_core": core_val,
            "spendable": 0,
        }

    spendable = max(0, core_val - min_reserve_val)
    if core_val < threshold_val:
        return {
            "should_burn": False,
            "planned_runs": 0,
            "reason": "below_threshold",
            "spectral_core": core_val,
            "spendable": spendable,
        }

    if spendable < cost_val:
        return {
            "should_burn": False,
            "planned_runs": 0,
            "reason": "reserve_protected",
            "spectral_core": core_val,
            "spendable": spendable,
        }

    planned_runs = min(max_runs_val, spendable // cost_val)
    if planned_runs <= 0:
        return {
            "should_burn": False,
            "planned_runs": 0,
            "reason": "zero_runs",
            "spectral_core": core_val,
            "spendable": spendable,
        }

    return {
        "should_burn": True,
        "planned_runs": planned_runs,
        "reason": "ready",
        "spectral_core": core_val,
        "spendable": spendable,
    }


@contextmanager
def temporary_otherworld_core_burn_config(config: Any, *, planned_runs: int | None = None):
    """Temporarily override Combat config in memory only for zero-leif/zero-skystone Ogre burn.

    Uses ``object.__setattr__`` so ``AzurLaneConfig.__setattr__`` is bypassed and
    neither ``config.modified`` nor ``config.save()`` is ever touched.
    """
    overrides: dict[str, Any] = {
        "Combat_Domain": "Hunt",
        "Combat_HuntBoss": "Ogre",
        "Combat_RepeatCombatLeifCount": 0,
        "Combat_RepeatCombatPrioritizeStamina": False,
    }
    previous: dict[str, Any] = {}
    config_dict = getattr(config, "__dict__", None)
    for key, value in overrides.items():
        if isinstance(config_dict, dict):
            previous[key] = config_dict.get(key, _MISSING)
        else:
            previous[key] = getattr(config, key, _MISSING)
        object.__setattr__(config, key, value)
    try:
        yield {
            "planned_runs": planned_runs,
            "overrides": dict(overrides),
        }
    finally:
        for key, old_value in previous.items():
            if old_value is _MISSING:
                if isinstance(config_dict, dict) and key in config_dict:
                    object.__delattr__(config, key)
            else:
                object.__setattr__(config, key, old_value)


def read_observed_spectral_core(config: Any, *, now=None) -> int | None:
    """Return a valid, non-stale spectral_core observation from ResourceCoordinator, or None."""
    try:
        obs = ResourceCoordinator(config).observation("spectral_core", now=now)
    except (TypeError, ValueError, AttributeError):
        return None
    if not isinstance(obs, dict):
        return None
    value = _strict_int(obs.get("value"))
    if value is None or value < 0:
        return None
    return value


def check_shadow_commission_overflow(
    config: Any,
    *,
    urgent_tasks_enabled: bool,
    urgent_tasks_checked: bool,
) -> dict[str, Any]:
    """Emit a warning when Dashboard.ShadowCommission reaches or exceeds the configured threshold."""
    raw_threshold = getattr(
        config,
        "UrgentTasks_ShadowCommissionWarnThreshold",
        DEFAULT_SHADOW_COMMISSION_WARN_THRESHOLD,
    )
    threshold = _strict_int(raw_threshold)
    if threshold is None or threshold < 1:
        threshold = DEFAULT_SHADOW_COMMISSION_WARN_THRESHOLD

    stored = getattr(config, "stored", None)
    shadow = getattr(stored, "ShadowCommission", None)
    if shadow is None:
        return {
            "warned": False,
            "value": None,
            "total": DEFAULT_SHADOW_COMMISSION_TOTAL,
            "threshold": threshold,
            "status": "unavailable",
        }

    value = _strict_int(getattr(shadow, "value", None))
    raw_total = _strict_int(getattr(shadow, "total", None))
    total = raw_total if raw_total is not None and raw_total > 0 else DEFAULT_SHADOW_COMMISSION_TOTAL
    if value is None or value < 0:
        return {
            "warned": False,
            "value": None,
            "total": total,
            "threshold": threshold,
            "status": "unavailable",
        }

    if value < threshold:
        return {
            "warned": False,
            "value": value,
            "total": total,
            "threshold": threshold,
            "status": "ok",
        }

    if not urgent_tasks_enabled:
        status = "urgent_tasks_disabled"
        note = "UrgentTasks is disabled"
    elif urgent_tasks_checked:
        status = "urgent_tasks_checked_today"
        note = "UrgentTasks already checked today"
    else:
        status = "urgent_tasks_prioritized"
        note = "UrgentTasks enabled and will be prioritized now"

    logger.warning(
        f"ShadowCommission overflow warning: {value}/{total} >= threshold {threshold} ({note})"
    )
    return {
        "warned": True,
        "value": value,
        "total": total,
        "threshold": threshold,
        "status": status,
    }

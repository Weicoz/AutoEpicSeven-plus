"""Fail-closed Otherworld Ogre spectral-core burn planner, zero-spend guard, and Shadow Commission overflow warning."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
from typing import Any

from module.config import server
from module.logger import logger
from tasks.base.resource_scheduling import ResourceCoordinator, local_now

DEFAULT_SHADOW_COMMISSION_TOTAL = 30
DEFAULT_SHADOW_COMMISSION_WARN_THRESHOLD = 25
DEFAULT_SPECTRAL_CORE_PROBE_COOLDOWN_SECONDS = 6 * 3600

VALID_OTHERWORLD_HUNT_BOSSES: tuple[str, ...] = (
    "Wyvern",
    "Golem",
    "Banshee",
    "Azimanak",
    "Caides",
    "Ogre",
)

ZERO_SPEND_FORBIDDEN_KEYWORDS_CN: tuple[str, ...] = (
    "天空石",
    "生命之叶",
    "生命之葉",
    "购买",
    "購買",
    "补充",
    "補充",
    "充能",
    "消耗",
    "花费",
    "花費",
    "商店",
    "商城",
    "钻石",
    "鑽石",
    "充值",
    "儲值",
    "礼包",
    "禮包",
    "行动力不足",
    "行動力不足",
    "光谱核心不足",
    "光譜核心不足",
)
ZERO_SPEND_FORBIDDEN_KEYWORDS_EN: tuple[str, ...] = (
    "skystone",
    "leif",
    "purchase",
    "buy",
    "refill",
    "recharge",
    "shop",
    "store",
    "spend",
    "diamond",
    "ruby",
    "rubies",
    "pack",
)

_MISSING = object()
_SPECTRAL_CORE_PROBE_AT: dict[tuple[str, str], datetime] = {}
_SHADOW_COMMISSION_WARNED: dict[tuple[str, str], tuple[str, int]] = {}


def clear_otherworld_core_runtime_caches() -> None:
    """Clear process-level probe cooldown and warning dedup caches (for tests)."""
    _SPECTRAL_CORE_PROBE_AT.clear()
    _SHADOW_COMMISSION_WARNED.clear()


def _runtime_named_key(config: Any) -> tuple[str, str] | None:
    name = getattr(config, "config_name", None)
    if isinstance(name, str) and name:
        srv = server.normalize_server(getattr(config, "Emulator_PackageName", ""))
        return (name, srv)
    return None


def contains_zero_spend_forbidden_keyword(text: str | None) -> bool:
    """Return True if popup text contains any resource-spend/refill keyword."""
    raw = str(text or "")
    if not raw.strip():
        return False
    compact = "".join(raw.split())
    if any(kw in compact for kw in ZERO_SPEND_FORBIDDEN_KEYWORDS_CN):
        return True
    lower = raw.lower()
    return any(kw in lower for kw in ZERO_SPEND_FORBIDDEN_KEYWORDS_EN)


def should_probe_spectral_core(
    config: Any,
    *,
    now: datetime | None = None,
    cooldown_seconds: int = DEFAULT_SPECTRAL_CORE_PROBE_COOLDOWN_SECONDS,
) -> bool:
    """Return whether a low-frequency read-only Ogre prepare-page probe is due."""
    current = now or local_now()
    named_key = _runtime_named_key(config)
    if named_key is not None:
        last_at = _SPECTRAL_CORE_PROBE_AT.get(named_key)
    else:
        last_at = getattr(config, "_spectral_core_probe_at", None)
    if not isinstance(last_at, datetime):
        return True
    try:
        elapsed = (current - last_at).total_seconds()
    except TypeError:
        return True
    return elapsed < 0 or elapsed >= cooldown_seconds


def record_spectral_core_probe(config: Any, *, now: datetime | None = None) -> None:
    """Record the timestamp of a read-only Ogre prepare-page spectral_core probe."""
    current = now or local_now()
    named_key = _runtime_named_key(config)
    if named_key is not None:
        _SPECTRAL_CORE_PROBE_AT[named_key] = current
    else:
        object.__setattr__(config, "_spectral_core_probe_at", current)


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


def resolve_otherworld_core_burn_target_boss(config: Any) -> str:
    """Resolve which Dimensional Hunt boss to enter for spectral-core burn.

    Follows the user's configured ``Combat_HuntBoss`` when ``Combat_Domain == "Hunt"``
    and the boss is a valid Hunt target (so cleared bosses like ``Wyvern`` can open
    their Dimensional repeat resource panel). Falls back to ``"Ogre"`` when
    ``Combat_Domain != "Hunt"`` or ``Combat_HuntBoss`` is invalid.
    """
    domain = getattr(config, "Combat_Domain", None)
    boss = getattr(config, "Combat_HuntBoss", None)
    if (
        domain == "Hunt"
        and isinstance(boss, str)
        and boss in VALID_OTHERWORLD_HUNT_BOSSES
    ):
        return boss
    return "Ogre"


@contextmanager
def temporary_otherworld_core_burn_config(
    config: Any,
    *,
    planned_runs: int | None = None,
    target_boss: str | None = None,
):
    """Temporarily override Combat config in memory only for zero-leif/zero-skystone Dimensional burn.

    Updates both ``config.overridden`` (so ``config.update() -> bind()`` under
    ``auto_update=True`` preserves the overrides in memory) and instance
    attributes via ``object.__setattr__`` (bypassing ``AzurLaneConfig.__setattr__``
    so neither ``config.modified`` nor ``config.save()`` ever persists these keys).
    """
    resolved_boss = (
        target_boss
        if isinstance(target_boss, str) and target_boss in VALID_OTHERWORLD_HUNT_BOSSES
        else resolve_otherworld_core_burn_target_boss(config)
    )
    overrides: dict[str, Any] = {
        "Combat_Domain": "Hunt",
        "Combat_HuntBoss": resolved_boss,
        "Combat_HuntGrade": "Dimensional",
        "Combat_RepeatCombatLeifCount": 0,
        "Combat_RepeatCombatPrioritizeStamina": False,
    }
    previous: dict[str, Any] = {}
    previous_overridden: dict[str, Any] = {}
    config_dict = getattr(config, "__dict__", None)
    overridden = getattr(config, "overridden", None)
    has_overridden_dict = isinstance(overridden, dict)

    for key, value in overrides.items():
        if isinstance(config_dict, dict):
            previous[key] = config_dict.get(key, _MISSING)
        else:
            previous[key] = getattr(config, key, _MISSING)
        if has_overridden_dict:
            previous_overridden[key] = overridden.get(key, _MISSING)
            overridden[key] = value
        object.__setattr__(config, key, value)
    try:
        yield {
            "planned_runs": planned_runs,
            "target_boss": resolved_boss,
            "overrides": dict(overrides),
        }
    finally:
        if has_overridden_dict:
            for key, old_ovr in previous_overridden.items():
                if old_ovr is _MISSING:
                    overridden.pop(key, None)
                else:
                    overridden[key] = old_ovr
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
    now: datetime | None = None,
) -> dict[str, Any]:
    """Emit a warning when Dashboard.ShadowCommission reaches or exceeds the configured threshold.

    Deduplicates warnings by same calendar day and same level value so a maxed
    season pass does not spam every subsequent Combat run.
    """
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
            "deduplicated": False,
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
            "deduplicated": False,
            "value": None,
            "total": total,
            "threshold": threshold,
            "status": "unavailable",
        }

    if value < threshold:
        return {
            "warned": False,
            "deduplicated": False,
            "value": value,
            "total": total,
            "threshold": threshold,
            "status": "ok",
        }

    if not urgent_tasks_enabled:
        status = "urgent_tasks_disabled"
        note = "紧急任务未开启"
    elif urgent_tasks_checked:
        status = "urgent_tasks_checked_today"
        note = "今日已检查紧急任务"
    else:
        status = "urgent_tasks_prioritized"
        note = "将优先执行紧急任务"

    day_key = (now or local_now()).date().isoformat()
    state_key = (day_key, value)
    named_key = _runtime_named_key(config)
    if named_key is not None:
        last_warned = _SHADOW_COMMISSION_WARNED.get(named_key)
    else:
        last_warned = getattr(config, "_shadow_commission_warn_state", None)

    if last_warned == state_key:
        return {
            "warned": False,
            "deduplicated": True,
            "value": value,
            "total": total,
            "threshold": threshold,
            "status": status,
        }

    if named_key is not None:
        _SHADOW_COMMISSION_WARNED[named_key] = state_key
    else:
        object.__setattr__(config, "_shadow_commission_warn_state", state_key)

    logger.warning(
        f"暗影情报委托赛季等级（{value}/{total}）接近或达到上限（阈值 {threshold}，{note}）"
    )
    return {
        "warned": True,
        "deduplicated": False,
        "value": value,
        "total": total,
        "threshold": threshold,
        "status": status,
    }

"""Season countdown OCR parsing and deterministic scheduling helpers.

Shared by biweekly/seasonal combat tasks (Automaton Tower, Hall of Trials).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta

MAX_SEASON_REMAINING_DAYS = 60
DEFAULT_SERVER_UPDATE = "02:00"

_DAY_RE = re.compile(r"(?<![\d.])(\d{1,3})\s*(?:天|日|d\b)", re.IGNORECASE)
_HOUR_RE = re.compile(r"(?<![\d.])(\d{1,3})\s*(?:小[时時]|[时時]|h(?:ours?)?\b)", re.IGNORECASE)
_MIN_RE = re.compile(r"(?<![\d.])(\d{1,3})\s*(?:分[钟鐘]?|m(?:in(?:utes?)?)?\b)", re.IGNORECASE)
_NEGATIVE_NUMBER_RE = re.compile(r"[-−﹣－]\s*\d")
_DATE_LIKE_RE = re.compile(
    r"\d{4}\s*年|\d{1,2}\s*月\s*\d{1,2}\s*[日号]|\d{4}[-/]\d{1,2}[-/]\d{1,2}"
)
_SERVER_UPDATE_PART_RE = re.compile(r"[0-9]{1,2}:[0-9]{2}")


@dataclass(frozen=True)
class SeasonRemaining:
    days: int = 0
    hours: int = 0
    minutes: int = 0

    @property
    def delta(self) -> timedelta:
        return timedelta(days=self.days, hours=self.hours, minutes=self.minutes)

    @property
    def is_day_only(self) -> bool:
        return self.days > 0 and self.hours == 0 and self.minutes == 0

    @property
    def is_hour_only(self) -> bool:
        return self.days == 0 and self.hours > 0 and self.minutes == 0


def parse_season_remaining(text: str | None) -> SeasonRemaining | None:
    """Parse season countdown strings such as ``剩余16天`` or ``剩余10小时``.

    Rejects zero, negative, or implausibly large (>60 days) OCR readings so a
    garbled frame can never delay a seasonal task for months.
    """
    if not text or not isinstance(text, str):
        return None
    cleaned = text.strip()
    if not cleaned:
        return None
    if _NEGATIVE_NUMBER_RE.search(cleaned) or _DATE_LIKE_RE.search(cleaned):
        return None

    day_m = _DAY_RE.search(cleaned)
    hour_m = _HOUR_RE.search(cleaned)
    min_m = _MIN_RE.search(cleaned)
    if day_m is None and hour_m is None and min_m is None:
        return None

    days = int(day_m.group(1)) if day_m else 0
    hours = int(hour_m.group(1)) if hour_m else 0
    minutes = int(min_m.group(1)) if min_m else 0

    total = timedelta(days=days, hours=hours, minutes=minutes)
    if total <= timedelta(0) or total > timedelta(days=MAX_SEASON_REMAINING_DAYS):
        return None
    return SeasonRemaining(days=days, hours=hours, minutes=minutes)


def _next_server_boundary_after(probe: datetime, server_update: str) -> datetime:
    """Return the first daily ``server_update`` timestamp strictly after ``probe``."""
    raw = server_update.strip() if isinstance(server_update, str) else ""
    if not raw:
        raw = DEFAULT_SERVER_UPDATE
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    candidates: list[datetime] = []
    for part in parts:
        if not _SERVER_UPDATE_PART_RE.fullmatch(part):
            continue
        hour_s, minute_s = part.split(":", 1)
        hour, minute = int(hour_s, 10), int(minute_s, 10)
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            continue
        dt = probe.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if dt <= probe:
            dt += timedelta(days=1)
        candidates.append(dt)
    if not candidates:
        fallback_hour, fallback_minute = (
            int(part) for part in DEFAULT_SERVER_UPDATE.split(":", 1)
        )
        fallback = probe.replace(
            hour=fallback_hour, minute=fallback_minute, second=0, microsecond=0
        )
        while fallback <= probe:
            fallback += timedelta(days=1)
        return fallback
    return min(candidates)


def compute_next_season_reset(
    remaining: SeasonRemaining | None,
    server_update: str = "02:00",
    *,
    now: datetime | None = None,
    buffer_minutes: int = 10,
    fallback_hours: int = 12,
) -> datetime:
    """Compute a safe next-season wake-up timestamp from observed remaining time.

    Epic Seven truncates multi-day countdowns to whole days (e.g. 16d 8h shows
    ``剩余16天``). Aligning ``now + remaining.days`` forward to the next daily
    ``server_update`` boundary lands right on the true season reset regardless
    of whether ``now`` is before or after today's reset hour.
    """
    current = (now or datetime.now()).replace(microsecond=0)
    buffer = timedelta(minutes=max(0, int(buffer_minutes)))
    if remaining is None:
        return (current + timedelta(hours=max(1, int(fallback_hours)))).replace(microsecond=0)
    max_target = current + timedelta(days=MAX_SEASON_REMAINING_DAYS + 1)
    if remaining.is_day_only:
        boundary = _next_server_boundary_after(current + timedelta(days=remaining.days), server_update)
        return min(boundary + buffer, max_target).replace(microsecond=0)
    if remaining.is_hour_only:
        # Whole-hour countdowns (e.g. "剩余10小时") truncate minutes (10h00m..10h59m).
        # Align to the server reset boundary if it falls inside that 1-hour window;
        # otherwise use the +1h upper-bound ceiling so we never wake up early.
        probe = current + timedelta(hours=remaining.hours)
        ceiling = probe + timedelta(hours=1)
        boundary = _next_server_boundary_after(probe, server_update)
        anchor = min(boundary, ceiling)
        return min(anchor + buffer, max_target).replace(microsecond=0)
    return min(current + remaining.delta + buffer, max_target).replace(microsecond=0)


def compute_stamina_recovery_delay_minutes(
    missing_stamina: int | None,
    *,
    minutes_per_stamina: int = 5,
    min_minutes: int = 30,
    max_minutes: int = 240,
    default_minutes: int = 60,
) -> int:
    """Estimate natural stamina recovery wait in minutes without spending resources."""
    if missing_stamina is None or missing_stamina <= 0:
        return default_minutes
    estimated = int(missing_stamina) * int(minutes_per_stamina)
    return max(min_minutes, min(estimated, max_minutes))

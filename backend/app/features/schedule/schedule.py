"""When the next daily briefing runs (spec 001)."""

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def next_run_at(now: datetime, tz: str, at: time = time(6, 0)) -> datetime:
    """Return the first Mon-Fri run at local time `at` in `tz` strictly after `now`.

    The result is an aware datetime whose tzinfo is ZoneInfo(tz). Raises ValueError
    for a naive `now` or an unknown `tz`.
    """
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    try:
        zone = ZoneInfo(tz)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"unknown timezone: {tz}") from exc
    local_now = now.astimezone(zone)
    for offset in range(8):
        day = local_now.date() + timedelta(days=offset)
        if day.weekday() >= 5:
            continue
        candidate = datetime.combine(day, at, tzinfo=zone)
        if candidate > now:
            return candidate
    raise RuntimeError("unreachable: a weekday run always falls within 8 days")

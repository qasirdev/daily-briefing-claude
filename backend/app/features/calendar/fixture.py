"""Fixture-backed calendar source for dev, demo and CI."""

from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

from backend.app.features.calendar.source import CalendarEvent


def _dt(value: Any, event_id: str, field: str) -> datetime:
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    except ValueError:
        raise ValueError(f"fixture event {event_id!r}: {field} is not an ISO 8601 time") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"fixture event {event_id!r}: {field} needs a UTC offset")
    return parsed


class FixtureCalendarSource:
    def __init__(self, events: list[CalendarEvent]) -> None:
        self._events = list(events)

    @property
    def events(self) -> list[CalendarEvent]:
        """Every event in the fixture, whatever its day (the demo seed re-dates them)."""
        return list(self._events)

    async def events_for_day(self, day: date, tz: ZoneInfo) -> list[CalendarEvent]:
        day_start = datetime.combine(day, time.min, tz)
        day_end = datetime.combine(day + timedelta(days=1), time.min, tz)
        hits = [e for e in self._events if e.start < day_end and e.end > day_start]
        return sorted(hits, key=lambda e: e.start)


def load_fixture(path: str | Path) -> FixtureCalendarSource:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    events = [
        CalendarEvent(
            id=str(item["id"]),
            title=str(item.get("title") or ""),
            start=_dt(item["start"], str(item["id"]), "start"),
            end=_dt(item["end"], str(item["id"]), "end"),
            all_day=bool(item.get("all_day", False)),
            location=item.get("location"),
            description=item.get("description"),
        )
        for item in raw
    ]
    return FixtureCalendarSource(events)

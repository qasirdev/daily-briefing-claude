"""Calendar event model and source protocol."""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class CalendarEvent:
    id: str
    title: str
    start: datetime
    end: datetime
    all_day: bool
    location: str | None
    description: str | None


class CalendarError(Exception):
    """A calendar source failed. Messages never carry secrets or response bodies."""


class CalendarScopeError(CalendarError):
    """The granted OAuth scope is not exactly the read-only events scope."""


class CalendarSource(Protocol):
    async def events_for_day(self, day: date, tz: ZoneInfo) -> list[CalendarEvent]: ...

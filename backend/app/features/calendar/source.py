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


class CalendarAuthError(CalendarError):
    """A permanent HTTP 4xx (not 429), e.g. a revoked refresh token. Carries the status only."""

    def __init__(self, status: int) -> None:
        super().__init__(f"Google Calendar request failed: HTTP {status}")
        self.status = status


class CalendarSource(Protocol):
    async def events_for_day(self, day: date, tz: ZoneInfo) -> list[CalendarEvent]: ...

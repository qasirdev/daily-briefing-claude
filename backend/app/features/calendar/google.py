"""Read-only Google Calendar source. Least privilege: one scope, checked on every token."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import date, datetime, time, timedelta
from types import TracebackType
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx
from pydantic import SecretStr

from backend.app.features.calendar.source import (
    CalendarAuthError,
    CalendarError,
    CalendarEvent,
    CalendarScopeError,
)

logger = logging.getLogger(__name__)

READONLY_SCOPE = "https://www.googleapis.com/auth/calendar.events.readonly"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105
EVENTS_URL = "https://www.googleapis.com/calendar/v3/calendars/{calendar_id}/events"
MAX_PAGES = 5
PAGE_SIZE = 100
_BACKOFF_S = (0.5, 1.0)


class GoogleCalendarSource:
    """One instance per run: the access token is fetched once and kept private."""

    def __init__(
        self,
        client_id: str,
        client_secret: SecretStr,
        refresh_token: SecretStr,
        calendar_id: str,
        *,
        http: httpx.AsyncClient | None = None,
        timeout_s: float = 10.0,
        max_retries: int = 2,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._refresh_token = refresh_token
        self._calendar_id = calendar_id
        self._owns_http = http is None
        self._http = http or httpx.AsyncClient()
        self._timeout_s = timeout_s
        self._max_retries = max_retries
        self._sleep = sleep
        self._access_token: str | None = None

    async def aclose(self) -> None:
        """Close the HTTP client only if this source created it."""
        if self._owns_http:
            await self._http.aclose()

    async def __aenter__(self) -> "GoogleCalendarSource":
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def _send(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        """Send with timeout and bounded retries; errors carry the status only.

        429, 5xx, timeouts and transport errors are retried. Any other 4xx is permanent
        (e.g. a revoked refresh token) and raises `CalendarAuthError` at once.
        """
        for attempt in range(self._max_retries + 1):
            reason: str
            try:
                resp = await self._http.request(method, url, timeout=self._timeout_s, **kwargs)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                reason = f"transport error ({type(exc).__name__})"
            else:
                if resp.status_code < 400:
                    return resp
                reason = f"HTTP {resp.status_code}"
                if resp.status_code != 429 and resp.status_code < 500:
                    raise CalendarAuthError(resp.status_code)
            if attempt >= self._max_retries:
                raise CalendarError(
                    f"Google Calendar request failed after {attempt + 1} attempts: {reason}"
                )
            await self._sleep(_BACKOFF_S[min(attempt, len(_BACKOFF_S) - 1)])
        raise AssertionError("unreachable")  # pragma: no cover

    async def _ensure_token(self) -> str:
        if self._access_token is not None:
            return self._access_token
        resp = await self._send(
            "POST",
            TOKEN_URL,
            data={
                "client_id": self._client_id,
                "client_secret": self._client_secret.get_secret_value(),
                "refresh_token": self._refresh_token.get_secret_value(),
                "grant_type": "refresh_token",
            },
        )
        try:
            body = resp.json()
            token = body["access_token"]
            scope = body.get("scope")
        except (ValueError, KeyError, TypeError, AttributeError):
            raise CalendarError("Google token response was malformed") from None
        if not isinstance(token, str) or not isinstance(scope, str):
            raise CalendarScopeError("Google token response has no usable scope")
        if set(scope.split()) != {READONLY_SCOPE}:
            raise CalendarScopeError("Google granted a scope other than the read-only scope")
        self._access_token = token
        return token

    async def events_for_day(self, day: date, tz: ZoneInfo) -> list[CalendarEvent]:
        token = await self._ensure_token()
        params: dict[str, str] = {
            "singleEvents": "true",
            "orderBy": "startTime",
            "timeMin": datetime.combine(day, time.min, tz).isoformat(),
            "timeMax": datetime.combine(day + timedelta(days=1), time.min, tz).isoformat(),
            "maxResults": str(PAGE_SIZE),
        }
        url = EVENTS_URL.format(calendar_id=quote(self._calendar_id, safe=""))
        events: list[CalendarEvent] = []
        for page in range(MAX_PAGES):
            resp = await self._send(
                "GET", url, params=params, headers={"Authorization": f"Bearer {token}"}
            )
            try:
                body = resp.json()
                events.extend(_map_events(body.get("items", []), tz))
            except (ValueError, KeyError, TypeError, AttributeError):
                raise CalendarError("Google events response was malformed") from None
            next_page = body.get("nextPageToken")
            if not next_page:
                break
            if page == MAX_PAGES - 1:
                logger.warning(
                    "calendar page cap reached: fetched %d pages, %d events; more pages ignored",
                    MAX_PAGES,
                    len(events),
                )
                break
            params["pageToken"] = str(next_page)
        return sorted(events, key=lambda e: e.start)


def _map_events(items: list[dict[str, Any]], tz: ZoneInfo) -> list[CalendarEvent]:
    return [_map_event(item, tz) for item in items if item.get("status") != "cancelled"]


def _map_event(item: dict[str, Any], tz: ZoneInfo) -> CalendarEvent:
    start, end = item["start"], item["end"]
    all_day = "date" in start
    if all_day:
        start_dt = datetime.combine(date.fromisoformat(start["date"]), time.min, tz)
        end_dt = datetime.combine(date.fromisoformat(end["date"]), time.min, tz)
    else:
        start_dt = datetime.fromisoformat(start["dateTime"]).astimezone(tz)
        end_dt = datetime.fromisoformat(end["dateTime"]).astimezone(tz)
    return CalendarEvent(
        id=str(item["id"]),
        title=item.get("summary") or "",
        start=start_dt,
        end=end_dt,
        all_day=all_day,
        location=item.get("location"),
        description=item.get("description"),
    )

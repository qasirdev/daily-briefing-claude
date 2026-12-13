"""Acceptance checks for spec 006 (Google read-only calendar source)."""

import functools
import logging
from collections.abc import Callable
from datetime import date
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from pydantic import SecretStr

from backend.app.features.calendar.google import READONLY_SCOPE, GoogleCalendarSource
from backend.app.features.calendar.source import (
    CalendarAuthError,
    CalendarError,
    CalendarScopeError,
)

LONDON = ZoneInfo("Europe/London")
DAY = date(2027, 3, 1)
Handler = Callable[[httpx.Request], httpx.Response]


def _token(scope: str | None = READONLY_SCOPE) -> httpx.Response:
    body: dict[str, Any] = {"access_token": "ya29.secret", "expires_in": 3600}
    if scope is not None:
        body["scope"] = scope
    return httpx.Response(200, json=body)


def _timed(event_id: str, start: str, end: str, summary: str | None = "Meet") -> dict[str, Any]:
    item: dict[str, Any] = {
        "id": event_id,
        "start": {"dateTime": start},
        "end": {"dateTime": end},
        "location": "Room",
        "description": "Notes",
        "attendees": [{"email": "x@example.com"}],
    }
    if summary is not None:
        item["summary"] = summary
    return item


class Harness:
    def __init__(self, events_handler: Handler, token: Callable[[], httpx.Response] = _token):
        self.token_calls = 0
        self.event_requests: list[httpx.Request] = []
        self.sleeps: list[float] = []
        self._events_handler = events_handler
        self._token = token

    def _handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "oauth2.googleapis.com":
            self.token_calls += 1
            return self._token()
        self.event_requests.append(request)
        return self._events_handler(request)

    async def _sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)

    def source(self) -> GoogleCalendarSource:
        return GoogleCalendarSource(
            "cid",
            SecretStr("csecret"),
            SecretStr("rtoken"),
            "primary",
            http=httpx.AsyncClient(transport=httpx.MockTransport(self._handle)),
            sleep=self._sleep,
        )


def _ok(items: list[dict[str, Any]], next_token: str | None = None) -> httpx.Response:
    body: dict[str, Any] = {"items": items}
    if next_token:
        body["nextPageToken"] = next_token
    return httpx.Response(200, json=body)


async def test_refreshes_token_once_per_instance_and_lists_events() -> None:
    h = Harness(
        lambda r: _ok(
            [
                _timed("b", "2027-03-01T14:00:00Z", "2027-03-01T15:00:00Z"),
                _timed("a", "2027-03-01T09:00:00+00:00", "2027-03-01T09:30:00+00:00"),
            ]
        )
    )
    src = h.source()
    events = await src.events_for_day(DAY, LONDON)
    await src.events_for_day(DAY, LONDON)
    assert h.token_calls == 1
    assert [e.id for e in events] == ["a", "b"]
    assert events[0].title == "Meet" and events[0].location == "Room"
    assert events[0].start.utcoffset() is not None and not events[0].all_day
    first = h.event_requests[0]
    assert first.headers["authorization"] == "Bearer ya29.secret"
    assert first.url.params["singleEvents"] == "true"
    assert first.url.params["orderBy"] == "startTime"
    assert first.url.params["maxResults"] == "100"


async def test_wider_scope_aborts() -> None:
    for scope in (
        "https://www.googleapis.com/auth/calendar",
        f"{READONLY_SCOPE} https://www.googleapis.com/auth/calendar",
        None,
    ):
        h = Harness(lambda r: _ok([]), token=functools.partial(_token, scope))
        with pytest.raises(CalendarScopeError):
            await h.source().events_for_day(DAY, LONDON)
        assert h.event_requests == []


async def test_all_day_event_mapped() -> None:
    item = {"id": "d", "start": {"date": "2027-03-01"}, "end": {"date": "2027-03-02"}}
    events = await Harness(lambda r: _ok([item])).source().events_for_day(DAY, LONDON)
    (event,) = events
    assert event.all_day and event.title == ""
    assert event.start.isoformat() == "2027-03-01T00:00:00+00:00"
    assert event.start.tzinfo == LONDON
    assert event.end.isoformat() == "2027-03-02T00:00:00+00:00"
    assert event.location is None and event.description is None


async def test_cancelled_events_skipped() -> None:
    gone = _timed("x", "2027-03-01T09:00:00Z", "2027-03-01T10:00:00Z") | {"status": "cancelled"}
    keep = _timed("y", "2027-03-01T11:00:00Z", "2027-03-01T12:00:00Z")
    events = await Harness(lambda r: _ok([gone, keep])).source().events_for_day(DAY, LONDON)
    assert [e.id for e in events] == ["y"]


async def test_pagination_followed_and_capped() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        n = int(request.url.params.get("pageToken", "0"))
        item = _timed(f"e{n}", "2027-03-01T09:00:00Z", "2027-03-01T10:00:00Z")
        return _ok([item], next_token=str(n + 1))  # always offers another page

    h = Harness(handler)
    events = await h.source().events_for_day(DAY, LONDON)
    assert len(h.event_requests) == 5
    assert len(events) == 5


async def test_retries_then_succeeds_on_503() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(503) if calls == 1 else _ok([])

    h = Harness(handler)
    assert await h.source().events_for_day(DAY, LONDON) == []
    assert calls == 2
    assert h.sleeps == [0.5]


async def test_gives_up_after_two_retries() -> None:
    h = Harness(lambda r: httpx.Response(503, text="body-detail"))
    with pytest.raises(CalendarError) as err:
        await h.source().events_for_day(DAY, LONDON)
    assert len(h.event_requests) == 3
    assert h.sleeps == [0.5, 1.0]
    assert "503" in str(err.value) and "body-detail" not in str(err.value)


async def test_token_never_in_exception_text() -> None:
    h = Harness(lambda r: httpx.Response(401, text="bad ya29.secret"))
    with pytest.raises(CalendarError) as err:
        await h.source().events_for_day(DAY, LONDON)
    text = str(err.value)
    assert "ya29.secret" not in text
    assert "rtoken" not in text and "csecret" not in text
    assert "401" in text
    assert len(h.event_requests) == 1


async def test_permanent_4xx_raises_calendar_auth_error() -> None:
    revoked = Harness(
        lambda r: _ok([]), token=lambda: httpx.Response(400, text="invalid_grant rtoken")
    )
    with pytest.raises(CalendarAuthError) as err:
        await revoked.source().events_for_day(DAY, LONDON)
    assert (revoked.token_calls, revoked.event_requests, revoked.sleeps) == (1, [], [])
    assert err.value.status == 400
    assert str(err.value) == "Google Calendar request failed: HTTP 400"

    forbidden = Harness(lambda r: httpx.Response(403, text="forbidden ya29.secret"))
    with pytest.raises(CalendarAuthError) as err:
        await forbidden.source().events_for_day(DAY, LONDON)
    assert (forbidden.token_calls, len(forbidden.event_requests), forbidden.sleeps) == (1, 1, [])
    assert err.value.status == 403
    assert "ya29.secret" not in str(err.value) and "forbidden" not in str(err.value)

    # 429 stays transient: retried twice, then a plain CalendarError.
    limited = Harness(lambda r: httpx.Response(429))
    with pytest.raises(CalendarError) as transient:
        await limited.source().events_for_day(DAY, LONDON)
    assert not isinstance(transient.value, CalendarAuthError)
    assert len(limited.event_requests) == 3


async def test_time_window_is_local_day() -> None:
    h = Harness(lambda r: _ok([]))
    await h.source().events_for_day(date(2027, 3, 28), LONDON)
    params = h.event_requests[0].url.params
    assert params["timeMin"] == "2027-03-28T00:00:00+00:00"
    assert params["timeMax"] == "2027-03-29T00:00:00+01:00"


async def test_owned_client_closed_supplied_client_not() -> None:
    async with GoogleCalendarSource("cid", SecretStr("s"), SecretStr("r"), "primary") as owned:
        client = owned._http
        assert not client.is_closed
    assert client.is_closed

    supplied = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: _ok([])))
    src = GoogleCalendarSource("cid", SecretStr("s"), SecretStr("r"), "primary", http=supplied)
    await src.aclose()
    assert not supplied.is_closed
    await supplied.aclose()


async def test_timeout_applied() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(dict(request.extensions["timeout"]))
        return _ok([]) if request.url.host != "oauth2.googleapis.com" else _token()

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    src = GoogleCalendarSource(
        "cid", SecretStr("s"), SecretStr("r"), "primary", http=http, timeout_s=3.5
    )
    await src.events_for_day(DAY, LONDON)
    assert len(seen) == 2  # token call and events call
    assert all(t == {"connect": 3.5, "read": 3.5, "write": 3.5, "pool": 3.5} for t in seen)


async def test_page_cap_logs_counts_only(caplog: pytest.LogCaptureFixture) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        n = int(request.url.params.get("pageToken", "0"))
        item = _timed(f"e{n}", "2027-03-01T09:00:00Z", "2027-03-01T10:00:00Z", "Secret title")
        return _ok([item], next_token=str(n + 1))

    with caplog.at_level(logging.WARNING, logger="backend.app.features.calendar.google"):
        await Harness(handler).source().events_for_day(DAY, LONDON)
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    msg = warnings[0].getMessage()
    assert "5" in msg and "Secret title" not in msg and "Notes" not in msg

# calendar

## Purpose
Reads the owner's calendar events for one local day (Google read-only, or a YAML fixture) for the briefing agent.
Spec: `specs/006-calendar.md`.

## Owns
- `source.py`: `CalendarEvent`, `CalendarSource`, `CalendarError`, `CalendarScopeError`.
- `google.py`: `GoogleCalendarSource`, `READONLY_SCOPE`. `fixture.py`: `FixtureCalendarSource`, `load_fixture`.
- `auth_cli.py`: `run_google_auth` (one-off consent flow). `fixtures/demo.yaml`: invented demo events.
- No tables, no endpoints.

## Contracts
- `CalendarSource.events_for_day(day, tz) -> list[CalendarEvent]`, sorted by start.
- `GoogleCalendarSource(client_id, client_secret, refresh_token, calendar_id, *, http, timeout_s, max_retries, sleep)`:
  one instance per run; token fetched once; raises `CalendarError` / `CalendarScopeError`.
- `load_fixture(path) -> FixtureCalendarSource`.

## Never
- Request any scope other than `READONLY_SCOPE`, or accept a token response with a different scope set.
- Put the access token, refresh token, client secret or response bodies in state, logs, spans or exceptions.
- Log event titles, locations or descriptions; log ids and counts only.
- Write the refresh token to disk, or run the real OAuth flow in tests or agent sessions.
- Use real names, emails or places in fixtures.

## Test command
`uv run pytest backend/app/features/calendar`

## Learnings

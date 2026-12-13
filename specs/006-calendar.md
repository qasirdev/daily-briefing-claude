# Calendar

## What
The briefing agent reads the owner's calendar events for one local day, as its second input. Events come from Google Calendar through a read-only connection, or from a bundled fixture file in dev, demo and CI.

## Constraints
- Standing rule 12 (least privilege): the only Google scope ever requested is `https://www.googleapis.com/auth/calendar.events.readonly`. The token response must list exactly that scope; anything else (wider, extra, missing) aborts with `CalendarScopeError`.
- The access token is held in a private attribute of one source instance. It never appears in logs, exceptions, state, prompts or checkpoints. Neither do the refresh token, the client secret or response bodies.
- Standing rule 2: never log event text (titles, locations, descriptions); log ids and counts only.
- Standing rule 7: every Google call has a timeout (default 10 s) and at most 2 retries (0.5 s, then 1 s backoff) on 429, 5xx and timeouts or transport errors. Any other 4xx, from the token or the events endpoint (e.g. a revoked refresh token), fails at once with `CalendarAuthError(CalendarError)`, which carries the HTTP status only (`status`, message `Google Calendar request failed: HTTP <status>`). The briefing degrades on a plain `CalendarError` and fails the run (`calendar_auth`) on `CalendarAuthError` (spec 010).
- The query window is the requested local day, midnight to next midnight, as RFC 3339 with the local offset (DST-correct).
- At most 5 pages of 100 events are read. Cancelled events are skipped. Results are sorted by start.
- All-day events become local-midnight datetimes with `all_day=True` (end exclusive).
- The auth helper writes nothing to disk; it prints the refresh token once with the keychain command to store it.
- Event text is untrusted input; the fixture includes an injection-like description for later screening tests.

## Acceptance checks
1. `test_refreshes_token_once_per_instance_and_lists_events`: two events are mapped and the token endpoint is called once across two listings.
2. `test_wider_scope_aborts`: a token response with scope `.../auth/calendar` raises `CalendarScopeError`.
3. `test_all_day_event_mapped`: a `start.date` event becomes local midnight with `all_day=True`.
4. `test_cancelled_events_skipped`: events with `status == "cancelled"` are dropped.
5. `test_pagination_followed_and_capped`: six pages offered, five fetched.
6. `test_retries_then_succeeds_on_503`: a 503 then a 200 returns events, with backoff 0.5 s.
7. `test_gives_up_after_two_retries`: three consecutive 503s raise `CalendarError`.
8. `test_token_never_in_exception_text`: on a 401 the token `ya29.secret` is absent from `str(err)`.
9. `test_time_window_is_local_day`: on 2027-03-28 Europe/London, `timeMin=2027-03-28T00:00:00+00:00` and `timeMax=2027-03-29T00:00:00+01:00`.
10. `test_load_demo_fixture`: the demo fixture loads four events, including an all-day one.
11. `test_fixture_filters_by_day`: only events overlapping the requested local day are returned, sorted by start.
12. `test_auth_cli_requests_only_readonly_scope`: the auth flow is built with `[READONLY_SCOPE]` only, and nothing is written to disk.
13. `test_owned_client_closed_supplied_client_not`: `aclose()` / `async with` closes an HTTP client the source created, never one passed in.
14. `test_timeout_applied`: the configured `timeout_s` reaches the token and events calls.
15. `test_page_cap_logs_counts_only`: hitting the 5-page cap logs one warning with counts and no event text.
16. `test_fixture_requires_offsets`: a fixture time without a UTC offset raises `ValueError` naming the event id.
17. `test_auth_cli_fails_without_refresh_token`: no refresh token prints an error to stderr and exits non-zero.
18. `test_permanent_4xx_raises_calendar_auth_error`: a 400 from the token URL and a 403 from events each raise `CalendarAuthError` after one request, with no retry and no body text; a 429 is still retried and raises a plain `CalendarError`.

(Check 12 also asserts `prompt="consent"` and `access_type="offline"`.)

## Out of scope
- Writing, creating or deleting events; multiple calendars; incremental sync; screening of event text (a later task).

## Assumptions
- A single owner and one calendar (`CALENDAR_ID`, default `primary`).
- The refresh token is stored in the keychain and resolved by the config feature.

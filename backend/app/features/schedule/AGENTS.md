# schedule

## Purpose
Works out when the next daily briefing runs: the earliest Monday–Friday moment at a local time
(default 06:00) in the user's timezone, strictly after a given `now`. Spec:
`specs/001-briefing-schedule.md`.

## Owns
- `schedule.py`: the `next_run_at` function. No tables, no endpoints.

## Contracts
- `next_run_at(now: datetime, tz: str, at: time = time(6, 0)) -> datetime`
  - Returns an aware datetime with `tzinfo == ZoneInfo(tz)`, strictly after `now`, on Mon–Fri.
  - Raises `ValueError` for a naive `now` or an unknown `tz`.
- The Phase 1 scheduler is the consumer; keep the signature stable.

## Never
- Read the clock (`datetime.now()`, `time.time()`): `now` is always passed in.
- Do I/O, keep global state, or add a third-party date library; stdlib `zoneinfo` only.
- Compare in UTC or in `now`'s own timezone: convert `now` to `tz` first.
- Return a run equal to `now`; the result is strictly after it.
- Let `ZoneInfoNotFoundError` escape; wrap it in `ValueError`.
- Add scheduling, storage or holiday logic here (out of scope in spec 001).

## Test command
`uv run pytest backend/app/features/schedule`

## Learnings
- Comparing aware datetimes compares instants, so a missing `now.astimezone(tz)` hides from
  most tests (spec checks 5 and 6 pass without it). Only a `now` whose own date is ahead of the
  local date catches it: see the Kiritimati (UTC+14) test with `at=23:00`.
- `ZoneInfoNotFoundError` is a `KeyError` subclass, not a `ValueError`; `pytest.raises(ValueError)`
  is enough to prove the wrap.
- No `tzdata` package is installed: `zoneinfo` uses the OS tz database. On an image without
  `/usr/share/zoneinfo`, every `tz` would raise "unknown timezone".

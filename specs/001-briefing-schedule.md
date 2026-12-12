# Briefing schedule

## What
A pure function, `next_run_at(now: datetime, tz: str, at: time = time(6, 0)) -> datetime`, in
`backend/app/features/schedule/schedule.py`. It returns the earliest Monday–Friday moment at local
time `at` in timezone `tz` that is strictly after `now`, as an aware datetime in `tz`.

It is for me, the single user of the briefing app: the briefing should be ready at 06:00 on
weekdays in my own timezone, including across clock changes. The Phase 1 scheduler calls this
function to decide when to run next; this feature runs nothing itself.

## Constraints
- Python standard library only: `zoneinfo` for timezones, no third-party date libraries.
- Pure: no I/O, no clock reads (`now` is always passed in), no global state.
- Weekdays are Monday to Friday; Saturday and Sunday are always skipped.
- `at` defaults to 06:00 local time.
- The result is strictly after `now`: a `now` exactly at a run time gives the next run.
- The result is an aware datetime whose `tzinfo` is `ZoneInfo(tz)`.
- `now` may be in any timezone; it is converted to `tz` before comparing.
- A naive `now` raises `ValueError`. An unknown `tz` raises `ValueError` (not
  `ZoneInfoNotFoundError`).
- Standing rules in `specs/000-standing-rules.md` apply; no event or task text passes through here.

## Acceptance checks
Timezone is `Europe/London` and `at` is the default 06:00 unless stated.

1. `now` = Mon 2027-03-01 05:59 Europe/London → Mon 2027-03-01 06:00 Europe/London.
2. `now` = Mon 2027-03-01 06:00 Europe/London → Tue 2027-03-02 06:00 Europe/London (strictly after).
3. `now` = Fri 2027-03-05 06:01 Europe/London → Mon 2027-03-08 06:00 Europe/London.
4. `now` = Sat 2027-03-06 12:00 Europe/London → Mon 2027-03-08 06:00 Europe/London.
5. A `now` given in UTC is compared in local time (BST, UTC+1):
   - Mon 2027-06-07 04:59 UTC (05:59 BST) → Mon 2027-06-07 06:00 Europe/London.
   - Mon 2027-06-07 05:30 UTC (06:30 BST) → Tue 2027-06-08 06:00 Europe/London.
6. Clock change: `now` = Fri 2027-03-26 07:00 UTC → Mon 2027-03-29 06:00 Europe/London, which
   equals Mon 2027-03-29 05:00 UTC (clocks go forward Sun 2027-03-28).
7. A naive `now` (no `tzinfo`), e.g. `datetime(2027, 3, 1, 5, 59)`, raises `ValueError`.
8. `tz` = `"Mars/Base"` raises `ValueError`.

## Out of scope
- Running or triggering the briefing: no cron, job runner or background worker. The Phase 1
  scheduler consumes `next_run_at`.
- Storing user settings: no database, API endpoint, or saved per-user time or timezone.

## Assumptions
- Bank and public holidays are not skipped: every Monday–Friday is a run day.
- The weekday set is fixed (Mon–Fri) and not configurable in this version.
- If `at` falls in a clock-change gap or overlap in `tz`, the result is whatever
  `datetime.combine(date, at, tzinfo=ZoneInfo(tz))` gives (Python's default, `fold=0`). This is
  not tested in v1; 06:00 Europe/London never hits a gap or overlap.
- A custom `at` works through the same code path; no separate acceptance check covers it.

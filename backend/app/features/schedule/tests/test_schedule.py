"""Acceptance checks for spec 001 (briefing schedule)."""

from datetime import UTC, datetime, time
from zoneinfo import ZoneInfo

import pytest

from backend.app.features.schedule.schedule import next_run_at

LONDON = ZoneInfo("Europe/London")


def _assert_run(result: datetime, expected: datetime) -> None:
    """Same instant, same wall-clock time, and tzinfo is ZoneInfo(tz)."""
    assert result == expected
    assert result.tzinfo == LONDON
    assert result.replace(tzinfo=None) == expected.replace(tzinfo=None)


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        # 1. Just before the run time on a weekday: same day.
        (datetime(2027, 3, 1, 5, 59, tzinfo=LONDON), datetime(2027, 3, 1, 6, 0, tzinfo=LONDON)),
        # 2. Exactly at the run time: strictly after, so the next weekday.
        (datetime(2027, 3, 1, 6, 0, tzinfo=LONDON), datetime(2027, 3, 2, 6, 0, tzinfo=LONDON)),
        # 3. Friday after the run time: skips the weekend to Monday.
        (datetime(2027, 3, 5, 6, 1, tzinfo=LONDON), datetime(2027, 3, 8, 6, 0, tzinfo=LONDON)),
        # 4. Saturday: Monday.
        (datetime(2027, 3, 6, 12, 0, tzinfo=LONDON), datetime(2027, 3, 8, 6, 0, tzinfo=LONDON)),
    ],
    ids=["1-before-run", "2-exactly-at-run", "3-friday-after-run", "4-saturday"],
)
def test_next_weekday_run(now: datetime, expected: datetime) -> None:
    _assert_run(next_run_at(now, "Europe/London"), expected)


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        # 5. A UTC `now` is compared in local time (BST, UTC+1).
        (datetime(2027, 6, 7, 4, 59, tzinfo=UTC), datetime(2027, 6, 7, 6, 0, tzinfo=LONDON)),
        (datetime(2027, 6, 7, 5, 30, tzinfo=UTC), datetime(2027, 6, 8, 6, 0, tzinfo=LONDON)),
        # 6. Across the spring clock change (Sun 2027-03-28): 06:00 BST is 05:00 UTC.
        (datetime(2027, 3, 26, 7, 0, tzinfo=UTC), datetime(2027, 3, 29, 5, 0, tzinfo=UTC)),
    ],
    ids=["5-utc-before-run", "5-utc-after-run", "6-clock-change"],
)
def test_now_in_utc_is_compared_in_local_time(now: datetime, expected: datetime) -> None:
    _assert_run(next_run_at(now, "Europe/London"), expected.astimezone(LONDON))


def test_now_whose_date_is_ahead_of_local_date_uses_the_local_date() -> None:
    # Tue 11:00 in Kiritimati (UTC+14) is Mon 22:00 BST, so Monday's 23:00 run is still ahead.
    now = datetime(2027, 6, 8, 11, 0, tzinfo=ZoneInfo("Pacific/Kiritimati"))
    result = next_run_at(now, "Europe/London", at=time(23, 0))
    _assert_run(result, datetime(2027, 6, 7, 23, 0, tzinfo=LONDON))


def test_naive_now_raises_value_error() -> None:
    # 7. Without tzinfo there is no way to know which instant `now` means.
    with pytest.raises(ValueError, match="aware"):
        next_run_at(datetime(2027, 3, 1, 5, 59), "Europe/London")


def test_unknown_timezone_raises_value_error() -> None:
    # 8. ValueError, not ZoneInfoNotFoundError, so callers handle one error type.
    with pytest.raises(ValueError, match="Mars/Base"):
        next_run_at(datetime(2027, 3, 1, 5, 59, tzinfo=LONDON), "Mars/Base")

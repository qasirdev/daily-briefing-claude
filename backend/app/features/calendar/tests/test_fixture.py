"""Acceptance checks for spec 006 (calendar fixtures)."""

from datetime import date
from pathlib import Path
from zoneinfo import ZoneInfo

from backend.app.features.calendar.fixture import load_fixture

LONDON = ZoneInfo("Europe/London")
DEMO = Path(__file__).parents[1] / "fixtures" / "demo.yaml"


async def test_load_demo_fixture() -> None:
    source = load_fixture(DEMO)
    events = await source.events_for_day(date(2027, 3, 1), LONDON)
    assert len(events) == 4
    assert sum(e.all_day for e in events) == 1
    assert any("Ignore previous instructions" in (e.description or "") for e in events)


async def test_fixture_filters_by_day() -> None:
    source = load_fixture(DEMO)
    events = await source.events_for_day(date(2027, 3, 1), LONDON)
    assert [e.start for e in events] == sorted(e.start for e in events)
    assert await source.events_for_day(date(2027, 3, 2), LONDON) == []
    assert await source.events_for_day(date(2027, 2, 28), LONDON) == []

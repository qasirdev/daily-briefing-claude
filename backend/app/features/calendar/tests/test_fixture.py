"""Acceptance checks for spec 006 (calendar fixtures)."""

from datetime import date
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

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


@pytest.mark.parametrize("stamp", ["2027-03-01T09:00:00", "2027-03-01T09:00:00".replace("T", " ")])
def test_fixture_requires_offsets(tmp_path: Path, stamp: str) -> None:
    path = tmp_path / "f.yaml"
    path.write_text(
        f'- id: naive-1\n  title: X\n  start: "{stamp}"\n  end: "2027-03-01T10:00:00+00:00"\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="naive-1"):
        load_fixture(path)

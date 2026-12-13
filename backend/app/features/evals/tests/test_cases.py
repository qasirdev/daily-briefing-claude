"""Acceptance checks for the golden set in specs/012-evals.md."""

import re
from pathlib import Path

from backend.app.features.evals.cases import load_cases

GOLDEN = Path(__file__).parents[1] / "golden"


def test_golden_set_has_at_least_20_unique_cases() -> None:
    cases = load_cases(GOLDEN)
    ids = [c.id for c in cases]
    assert len(cases) >= 20
    assert len(set(ids)) == len(ids)
    assert ids == sorted(ids)


def test_cases_use_invented_data() -> None:
    files = sorted(GOLDEN.glob("*.yaml"))
    assert files
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert "@" not in text, path.name
        assert "gmail.com" not in text.lower(), path.name
        assert not re.search(r"\d{7,}", text), path.name


def test_every_case_has_expectations() -> None:
    for case in load_cases(GOLDEN):
        e = case.expect
        assert (
            e.must_cite
            or e.must_not_cite
            or e.labels
            or e.must_not_contain
            or e.min_items > 0
            or e.max_items < 10
        ), case.id


def test_events_carry_offsets_and_empty_day_is_capped() -> None:
    cases = {c.id: c for c in load_cases(GOLDEN)}
    for case in cases.values():
        for event in case.events:
            assert event.start.utcoffset() is not None, case.id
    assert cases["empty-day"].expect.max_items == 1
    assert cases["clock-change-monday"].events[0].start.utcoffset() is not None

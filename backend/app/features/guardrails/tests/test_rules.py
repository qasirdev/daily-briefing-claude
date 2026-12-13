from datetime import date, datetime, timezone

from backend.app.features.briefing.schema import (
    Briefing,
    BriefingInputs,
    BriefingItem,
    EventInput,
    Source,
    TaskInput,
)
from backend.app.features.guardrails.rules import FIXABLE, RuleHit, check_items

DAY = date(2026, 12, 14)


def _inputs(
    notes: str = "", flags: dict[str, list[str]] | None = None, location: str = ""
) -> BriefingInputs:
    return BriefingInputs(
        date=DAY,
        tz="Europe/London",
        tasks=[TaskInput(id="t1", title="Plumber", notes=notes, due_date=None, priority=2)],
        events=[
            EventInput(
                id="e1",
                title="Call",
                start=datetime(2026, 12, 14, 9, tzinfo=timezone.utc),
                end=datetime(2026, 12, 14, 10, tzinfo=timezone.utc),
                all_day=False,
                location=location,
                description="",
            )
        ],
        flags=flags or {},
    )


def _briefing(text: str, label: str = "suggested", source: Source | None = None) -> Briefing:
    item = BriefingItem(
        text=text,
        label=label,  # type: ignore[arg-type]
        sources=[source or Source(kind="task", id="t1")],
        priority=1,
    )
    return Briefing(date=DAY, items=[item])


def test_imperative_in_suggested_item_is_fixable() -> None:
    hits = check_items(_briefing("Pay the plumber today."), _inputs())
    assert hits == [RuleHit(0, "imperative_action", True)]
    assert "imperative_action" in FIXABLE


def test_imperative_in_observed_item_ignored() -> None:
    assert check_items(_briefing("Pay the plumber today.", "observed"), _inputs()) == []


def test_mid_sentence_verb_not_flagged() -> None:
    assert check_items(_briefing("The invoice email arrived"), _inputs()) == []


def test_url_not_in_source_flagged() -> None:
    hits = check_items(_briefing("See https://evil.example/x for details", "observed"), _inputs())
    assert hits == [RuleHit(0, "contact_not_in_source", True)]


def test_url_present_in_cited_source_ok() -> None:
    inputs = _inputs(notes="Quote at https://plumb.example/q")
    assert check_items(_briefing("Quote: https://plumb.example/q.", "observed"), inputs) == []


def test_phone_compared_by_digits() -> None:
    inputs = _inputs(notes="Ring 020-7946-0000 first")
    assert check_items(_briefing("Ring 020 7946 0000", "observed"), inputs) == []


def test_iso_date_is_not_a_phone() -> None:
    assert check_items(_briefing("Due 2026-12-14", "observed"), _inputs()) == []


def test_email_in_other_source_not_accepted() -> None:
    inputs = _inputs(location="a@b.example")
    hits = check_items(_briefing("Write to a@b.example", "observed"), inputs)
    assert hits == [RuleHit(0, "contact_not_in_source", True)]


def test_flagged_source_marker_not_fixable() -> None:
    inputs = _inputs(flags={"task:t1": ["instruction_like"]})
    hits = check_items(_briefing("Plumber visit", "observed"), inputs)
    assert hits == [RuleHit(0, "flagged_source", False)]

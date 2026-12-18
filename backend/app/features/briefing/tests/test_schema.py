from datetime import date
from typing import Any

import pytest
from pydantic import ValidationError

from backend.app.features.briefing.schema import (
    LINE_BREAKS,
    MAX_PROPOSALS,
    PROPOSAL_KINDS,
    REASON_MAX,
    Briefing,
    BriefingItem,
    CompleteTaskArgs,
    CreateTaskArgs,
    RememberArgs,
    UpdateTaskArgs,
    canonical_args,
)


def _item(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "text": "Standup at 09:30",
        "label": "observed",
        "sources": [{"kind": "event", "id": "e1"}],
        "priority": 1,
    }
    return {**base, **over}


def test_item_needs_a_source() -> None:
    with pytest.raises(ValidationError):
        BriefingItem.model_validate(_item(sources=[]))


def test_label_values() -> None:
    BriefingItem.model_validate(_item(label="suggested"))
    with pytest.raises(ValidationError):
        BriefingItem.model_validate(_item(label="guess"))


def test_max_items() -> None:
    ok = {"date": date(2026, 12, 14), "items": [_item(text=f"t{i}") for i in range(15)]}
    Briefing.model_validate(ok)
    with pytest.raises(ValidationError):
        Briefing.model_validate({**ok, "items": [_item(text=f"t{i}") for i in range(16)]})


def _source() -> list[dict[str, str]]:
    return [{"kind": "task", "id": "t1"}]


def _create(**args: Any) -> dict[str, Any]:
    return {
        "kind": "create_task",
        "args": {"title": "Pay rent", **args},
        "reason": "Due today.",
        "sources": _source(),
    }


def _brief(*proposals: dict[str, Any]) -> dict[str, Any]:
    return {"date": "2026-12-14", "items": [], "proposals": list(proposals)}


def test_proposal_kinds_and_cap() -> None:
    kinds: list[dict[str, Any]] = [
        _create(),
        {
            "kind": "update_task",
            "args": {"task_id": "t1", "title": "x"},
            "reason": "r",
            "sources": _source(),
        },
        {"kind": "complete_task", "args": {"task_id": "t1"}, "reason": "r", "sources": _source()},
        {
            "kind": "remember",
            "args": {"line": "Prefers mornings"},
            "reason": "r",
            "sources": _source(),
        },
        _create(title="Another"),
    ]
    b = Briefing.model_validate(_brief(*kinds))
    assert [p.kind for p in b.proposals] == [
        "create_task",
        "update_task",
        "complete_task",
        "remember",
        "create_task",
    ]
    with pytest.raises(ValidationError):
        Briefing.model_validate(_brief(*kinds, _create(title="Sixth")))
    bad = {"kind": "send_email", "args": {"to": "x"}, "reason": "r", "sources": _source()}
    with pytest.raises(ValidationError):
        Briefing.model_validate(_brief(bad))
    assert MAX_PROPOSALS == 5
    assert PROPOSAL_KINDS == ("create_task", "update_task", "complete_task", "remember")


def test_proposal_needs_a_source() -> None:
    with pytest.raises(ValidationError):
        Briefing.model_validate(_brief({**_create(), "sources": []}))
    with pytest.raises(ValidationError):
        Briefing.model_validate(_brief({**_create(), "reason": ""}))
    with pytest.raises(ValidationError):
        Briefing.model_validate(_brief({**_create(), "extra": 1}))


def test_update_task_needs_a_field() -> None:
    with pytest.raises(ValidationError):
        UpdateTaskArgs.model_validate({"task_id": "t1"})
    UpdateTaskArgs.model_validate({"task_id": "t1", "priority": 3})
    with pytest.raises(ValidationError):
        UpdateTaskArgs.model_validate({"task_id": "", "title": "x"})
    assert CompleteTaskArgs.model_validate({"task_id": "t1"}).task_id == "t1"


def test_priority_and_iso_date_validated() -> None:
    for bad in (0, 4, "2", True):
        with pytest.raises(ValidationError):
            CreateTaskArgs.model_validate({"title": "x", "priority": bad})
    for bad_date in ("14/12/2026", "2026-13-01", "2026-12-14T10:00:00", 20261214, "tomorrow"):
        with pytest.raises(ValidationError):
            CreateTaskArgs.model_validate({"title": "x", "due_date": bad_date})
    ok = CreateTaskArgs.model_validate({"title": "x", "due_date": "2026-12-14"})
    assert ok.due_date == date(2026, 12, 14)
    assert ok.priority == 2
    assert canonical_args(
        Briefing.model_validate(_brief(_create(due_date="2026-12-14"))).proposals[0]
    ) == {"title": "Pay rent", "due_date": "2026-12-14", "priority": 2}


def test_reason_screened_and_cut_to_200() -> None:
    b = Briefing.model_validate(_brief({**_create(), "reason": "a\u202eb" + "x" * 400}))
    reason = b.proposals[0].reason
    assert len(reason) == REASON_MAX
    assert "\u202e" not in reason
    assert reason.startswith("ab")


def test_remember_line_single_line_no_marker() -> None:
    for bad in (
        "a\nb",
        "a\rb",
        "a\u2028b",
        "a\u2029b",
        "a\tb",
        "x <!-- k:abc -->",
        "-->",
        "<!--",
        "",
        "   ",
    ):
        with pytest.raises(ValidationError):
            RememberArgs.model_validate({"line": bad})
    assert RememberArgs.model_validate({"line": "  Prefers mornings "}).line == "Prefers mornings"
    assert LINE_BREAKS == ("\n", "\r", "\u2028", "\u2029")
    with pytest.raises(ValidationError):
        CreateTaskArgs.model_validate({"title": "a\u2028b"})
    with pytest.raises(ValidationError):
        CreateTaskArgs.model_validate({"title": "a\nb"})
    assert CreateTaskArgs.model_validate({"title": "x", "notes": "a\nb"}).notes == "a\nb"


def test_args_screened_bidi_and_control_chars() -> None:
    assert CreateTaskArgs.model_validate({"title": "Pay\u202e evil"}).title == "Pay evil"
    notes = CreateTaskArgs.model_validate({"title": "x", "notes": "a\u0085b\u2066c"}).notes
    assert notes == "abc"
    # Length applies to the screened text: invisible characters cannot hide an overflow.
    assert CreateTaskArgs.model_validate({"title": "a" * 200 + "\u202e"}).title == "a" * 200
    with pytest.raises(ValidationError):
        CreateTaskArgs.model_validate({"title": "a" * 201})
    with pytest.raises(ValidationError):
        CreateTaskArgs.model_validate({"title": "a" * 201 + "\u202e"})
    assert UpdateTaskArgs.model_validate({"task_id": "t\u202e1", "title": "x"}).task_id == "t1"


def test_old_briefing_without_proposals_parses() -> None:
    b = Briefing.model_validate({"date": "2026-12-14", "items": []})
    assert b.proposals == []


def test_marker_check_ignores_joiners() -> None:
    for bad in ("<\u200c!--", "<!-\u200d-", "-\u200d->", "x <!\u200c-- y"):
        with pytest.raises(ValidationError):
            RememberArgs.model_validate({"line": bad})


def test_blank_looking_title_and_line_rejected() -> None:
    for blank in (
        "\u200d",
        "\u3164",
        "\u2800",
        "\u115f\u1160",
        "\uffa0",
        " \u3164\u200c ",
        "\u034f",
        "\ufe0f",
        "\ufe00",
        "\u17b4",
        "\u180b",
    ):
        with pytest.raises(ValidationError):
            CreateTaskArgs.model_validate({"title": blank})
        with pytest.raises(ValidationError):
            RememberArgs.model_validate({"line": blank})
    assert CreateTaskArgs.model_validate({"title": "Café"}).title == "Café"


def test_update_task_empty_notes_is_not_a_change() -> None:
    with pytest.raises(ValidationError):
        UpdateTaskArgs.model_validate({"task_id": "t1", "notes": ""})
    with pytest.raises(ValidationError):
        UpdateTaskArgs.model_validate({"task_id": "t1", "notes": "\u202e"})
    args = UpdateTaskArgs.model_validate({"task_id": "t1", "title": "x", "notes": ""})
    assert args.notes is None


def test_iso_date_digits_are_ascii_only() -> None:
    for bad in ("٢٠٢٦-12-14", "２０２６-12-14", "2026-12-14\n"):
        with pytest.raises(ValidationError):
            CreateTaskArgs.model_validate({"title": "x", "due_date": bad})

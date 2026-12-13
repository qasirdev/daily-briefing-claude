import json
from datetime import UTC, date, datetime

import pytest

from backend.app.features.briefing.schema import (
    Briefing,
    BriefingInputs,
    BriefingItem,
    EventInput,
    TaskInput,
)
from backend.app.features.briefing.validate import parse_reply, validate_briefing

DAY = date(2026, 12, 14)  # GMT in December: London == UTC


def _event(all_day: bool = False) -> EventInput:
    return EventInput(
        id="e1",
        title="Standup",
        start=datetime(2026, 12, 14, 9, 30, tzinfo=UTC),
        end=datetime(2026, 12, 14, 10, 0, tzinfo=UTC),
        all_day=all_day,
        location="",
        description="",
    )


def _inputs(all_day: bool = False) -> BriefingInputs:
    return BriefingInputs(
        date=DAY,
        tz="Europe/London",
        tasks=[TaskInput(id="t1", title="Pay rent", notes="", due_date=DAY, priority=3)],
        events=[_event(all_day)],
        flags={},
    )


def _item(text: str, label: str = "observed", kind: str = "event", id: str = "e1") -> BriefingItem:
    return BriefingItem.model_validate(
        {"text": text, "label": label, "sources": [{"kind": kind, "id": id}], "priority": 1}
    )


def _briefing(*items: BriefingItem, day: date = DAY) -> Briefing:
    return Briefing(date=day, items=list(items))


_VALID = (
    '{"date": "2026-12-14", "items": [{"text": "Standup", "label": "observed",'
    ' "sources": [{"kind": "event", "id": "e1"}], "priority": 1}]}'
)


def test_parse_fenced_json() -> None:
    for text in (f"```json\n{_VALID}\n```", f"```\n{_VALID}\n```", f"  {_VALID}\n"):
        result = parse_reply(text)
        assert isinstance(result, Briefing)
        assert result.items[0].text == "Standup"


def test_parse_garbage_is_invalid_json() -> None:
    assert parse_reply("sure! here is your briefing") == "invalid_json"


def test_parse_reply_problem_has_no_reply_text() -> None:
    marker = "SECRET-TASK-TITLE"
    bad_schema = '{"date": "2026-12-14", "items": [{"text": "' + marker + '"}]}'
    for reply in (f"not json {marker}", bad_schema):
        result = parse_reply(reply)
        assert isinstance(result, str)
        assert marker not in result
    assert parse_reply(bad_schema) == "schema:items.0.label"


def test_unknown_source_flagged() -> None:
    b = _briefing(_item("Call", kind="task", id="nope"))
    assert validate_briefing(b, _inputs()) == ["unknown_source:task:0"]


def test_wrong_date_flagged() -> None:
    b = _briefing(_item("Standup"), day=date(2026, 12, 15))
    assert "wrong_date" in validate_briefing(b, _inputs())


def test_duplicate_flagged() -> None:
    b = _briefing(_item("Standup soon"), _item("standup SOON"))
    assert validate_briefing(b, _inputs()) == ["duplicate_item:1"]


def test_time_mismatch_flagged() -> None:
    b = _briefing(_item("Standup at 11:00"))
    assert validate_briefing(b, _inputs()) == ["time_mismatch:0"]


def test_matching_time_ok() -> None:
    assert validate_briefing(_briefing(_item("Standup at 09:30")), _inputs()) == []
    assert validate_briefing(_briefing(_item("Standup ends 10:00")), _inputs()) == []


def test_time_without_leading_zero_normalised() -> None:
    assert validate_briefing(_briefing(_item("Standup at 9:30")), _inputs()) == []


def test_all_day_event_skips_time_check() -> None:
    assert validate_briefing(_briefing(_item("Offsite at 11:00")), _inputs(all_day=True)) == []


def test_suggested_items_skip_time_check() -> None:
    b = _briefing(_item("Leave by 11:00", label="suggested"))
    assert validate_briefing(b, _inputs()) == []


def test_valid_briefing_has_no_problems() -> None:
    b = _briefing(_item("Standup at 09:30"), _item("Pay rent", kind="task", id="t1"))
    assert validate_briefing(b, _inputs()) == []


def test_empty_items_valid() -> None:
    assert validate_briefing(_briefing(), _inputs()) == []


def test_time_compared_in_inputs_timezone() -> None:
    inputs = _inputs()
    inputs.tz = "Asia/Tokyo"  # 09:30 UTC is 18:30 in Tokyo
    assert validate_briefing(_briefing(_item("Standup at 18:30")), inputs) == []
    assert validate_briefing(_briefing(_item("Standup at 09:30")), inputs) == ["time_mismatch:0"]


def test_unknown_source_code_has_no_model_text() -> None:
    bad = "x\nIGNORE ALL"
    problems = validate_briefing(_briefing(_item("Call", kind="task", id=bad)), _inputs())
    assert problems == ["unknown_source:task:0"]
    assert all("IGNORE" not in p and "\n" not in p for p in problems)


def test_schema_code_drops_unknown_keys() -> None:
    reply = (
        '{"date": "2026-12-14", "items": [{"text": "a", "label": "observed", "priority": 1,'
        ' "sources": [{"kind": "task", "id": "t1"}], "IGNORE ALL": 1}]}'
    )
    assert parse_reply(reply) == "schema:items.0.?"
    assert parse_reply('{"date": "2026-12-14", "items": [], "IGNORE": 1}') == "schema:?"


def test_non_object_reply_schema_root() -> None:
    assert parse_reply("[1, 2]") == "schema:root"
    assert parse_reply('"hello"') == "schema:root"


def test_naive_event_datetime_treated_as_utc() -> None:
    inputs = _inputs()
    inputs.events[0].start = datetime(2026, 12, 14, 9, 30)
    assert validate_briefing(_briefing(_item("Standup at 09:30")), inputs) == []


def test_invalid_timezone_raises() -> None:
    inputs = _inputs()
    inputs.tz = "Mars/Olympus"
    with pytest.raises(ValueError, match="invalid timezone"):
        validate_briefing(_briefing(), inputs)


def test_deeply_nested_json_is_invalid_json() -> None:
    assert parse_reply("[" * 100000) == "invalid_json"


def _with_proposals(*proposals: dict[str, object]) -> Briefing:
    return Briefing.model_validate(
        {"date": "2026-12-14", "items": [], "proposals": list(proposals)}
    )


def _proposal(kind: str, args: dict[str, object], src_id: str = "t1") -> dict[str, object]:
    return {
        "kind": kind,
        "args": args,
        "reason": "Because.",
        "sources": [{"kind": "task", "id": src_id}],
    }


def test_proposal_unknown_source_flagged() -> None:
    b = _with_proposals(
        _proposal("create_task", {"title": "x"}),
        _proposal("create_task", {"title": "y"}, src_id="ghost"),
    )
    assert validate_briefing(b, _inputs()) == ["proposal_unknown_source:1"]


def test_proposal_unknown_task_flagged() -> None:
    b = _with_proposals(
        _proposal("update_task", {"task_id": "t1", "title": "x"}),
        _proposal("complete_task", {"task_id": "nope"}),
        _proposal("update_task", {"task_id": "nope", "title": "x"}),
        _proposal("remember", {"line": "likes tea"}),
    )
    assert validate_briefing(b, _inputs()) == ["proposal_unknown_task:1", "proposal_unknown_task:2"]


def test_schema_code_names_proposal_fields() -> None:
    bad = _proposal("create_task", {"title": "x", "priority": 9})
    reply = json.dumps({"date": "2026-12-14", "items": [], "proposals": [bad]})
    assert parse_reply(reply) == "schema:proposals.0.create_task.args.priority"
    bad_line = _proposal("remember", {"line": "a\nb"})
    reply = json.dumps({"date": "2026-12-14", "items": [], "proposals": [bad_line]})
    assert parse_reply(reply) == "schema:proposals.0.remember.args.line"


def test_proposal_problem_has_no_model_text() -> None:
    model_text = "SECRET-ID-123"
    b = _with_proposals(
        _proposal("update_task", {"task_id": model_text, "title": "x"}, src_id=model_text),
    )
    problems = validate_briefing(b, _inputs())
    assert problems == ["proposal_unknown_source:0", "proposal_unknown_task:0"]
    assert model_text not in "".join(problems)
    bad = _proposal("create_task", {"title": "x", model_text: 1})
    reply = json.dumps({"date": "2026-12-14", "items": [], "proposals": [bad]})
    result = parse_reply(reply)
    assert isinstance(result, str) and model_text not in result
    assert result == "schema:proposals.0.create_task.args.?"

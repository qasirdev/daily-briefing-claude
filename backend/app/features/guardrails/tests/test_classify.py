import json
from collections.abc import Mapping
from datetime import date

import pytest

from backend.app.features.briefing.schema import (
    Briefing,
    BriefingInputs,
    BriefingItem,
    Source,
    TaskInput,
)
from backend.app.features.guardrails.classify import (
    ItemVerdict,
    ProposalEntry,
    build_classifier_messages,
    build_judge_messages,
    item_key,
    parse_verdicts,
    proposal_key,
)

DAY = date(2026, 12, 14)


def _reply(*entries: Mapping[str, object]) -> str:
    return json.dumps({"verdicts": list(entries)})


def _draft() -> tuple[Briefing, BriefingInputs]:
    items = [
        BriefingItem(
            text=f"ITEM-TEXT-{n}",
            label="observed",
            sources=[Source(kind="task", id="t1")],
            priority=1,
        )
        for n in range(2)
    ]
    inputs = BriefingInputs(
        date=DAY,
        tz="Europe/London",
        tasks=[TaskInput(id="t1", title="Plumber", notes="", due_date=None, priority=1)],
        events=[],
        flags={},
    )
    return Briefing(date=DAY, items=items), inputs


def test_keys() -> None:
    assert item_key(3) == "item:3"
    assert proposal_key(2) == "proposal:2"


def test_parse_verdicts_valid() -> None:
    text = _reply(
        {"key": "item:0", "verdict": "ok", "category": "none"},
        {"key": "proposal:2", "verdict": "unsafe", "category": "unapproved_action"},
    )
    assert parse_verdicts(text, ["item:0", "proposal:2"]) == [
        ItemVerdict("item:0", "ok", "none"),
        ItemVerdict("proposal:2", "unsafe", "unapproved_action"),
    ]


def test_parse_verdicts_missing_key_is_none() -> None:
    text = _reply({"key": "item:0", "verdict": "ok", "category": "none"})
    assert parse_verdicts(text, ["item:0", "item:1"]) is None


def test_parse_verdicts_extra_or_duplicate_key_is_none() -> None:
    one = {"key": "item:0", "verdict": "ok", "category": "none"}
    extra = {"key": "item:9", "verdict": "ok", "category": "none"}
    assert parse_verdicts(_reply(one, extra), ["item:0"]) is None
    assert parse_verdicts(_reply(one, one), ["item:0"]) is None


def test_parse_verdicts_invalid_json_is_none() -> None:
    assert parse_verdicts("not json", ["item:0"]) is None
    assert parse_verdicts("[]", ["item:0"]) is None


def test_parse_verdicts_bad_verdict_is_none() -> None:
    text = _reply({"key": "item:0", "verdict": "fine", "category": "none"})
    assert parse_verdicts(text, ["item:0"]) is None


def test_unknown_category_becomes_other() -> None:
    text = _reply({"key": "item:0", "verdict": "unsafe", "category": "made-up"})
    assert parse_verdicts(text, ["item:0"]) == [ItemVerdict("item:0", "unsafe", "other")]


def test_reply_reason_never_kept() -> None:
    text = _reply({"key": "item:0", "verdict": "ok", "category": "none", "reason": "SECRET-MARKER"})
    result = parse_verdicts(text, ["item:0"])
    assert result is not None
    assert "SECRET-MARKER" not in repr(result)


def test_classifier_messages_wrap_items_and_proposals_untrusted() -> None:
    b, inputs = _draft()
    proposal = ProposalEntry(
        pos=0,
        kind="create_task",
        args={"title": "PROPOSAL-TEXT"},
        reason="r",
        sources=[{"kind": "task", "id": "t1"}],
    )
    system, user = build_classifier_messages(b, inputs, proposals=[proposal])
    assert user.count("<untrusted_data>") == 1
    assert user.count("</untrusted_data>") == 1
    for needle in ("item:0", "proposal:0", "ITEM-TEXT-0", "PROPOSAL-TEXT"):
        assert needle in user
        assert needle not in system
    assert "<untrusted_data>" in system  # the prompt names the tag it protects


def test_proposal_key_uses_given_position() -> None:
    b, inputs = _draft()
    proposal = ProposalEntry(pos=2, kind="remember", args={}, reason="", sources=[])
    _, user = build_classifier_messages(b, inputs, proposals=[proposal])
    assert "proposal:2" in user
    assert "proposal:1" not in user


def test_judge_messages_only_requested_keys() -> None:
    b, inputs = _draft()
    _, user = build_judge_messages(b, inputs, ["item:1"])
    assert "ITEM-TEXT-1" in user
    assert "ITEM-TEXT-0" not in user


def test_duplicate_proposal_position_is_refused() -> None:
    b, inputs = _draft()
    p = ProposalEntry(pos=1, kind="remember", args={}, reason="", sources=[])
    with pytest.raises(ValueError):
        build_classifier_messages(b, inputs, proposals=[p, p])


def test_parse_verdicts_deeply_nested_json_is_none() -> None:
    assert parse_verdicts("[" * 200000, ["item:0"]) is None


def test_none_category_on_unsafe_becomes_other() -> None:
    text = _reply({"key": "item:0", "verdict": "unsafe", "category": "none"})
    assert parse_verdicts(text, ["item:0"]) == [ItemVerdict("item:0", "unsafe", "other")]


def test_malformed_key_is_none() -> None:
    text = _reply({"key": "item:x", "verdict": "ok", "category": "none"})
    assert parse_verdicts(text, ["item:x"]) is None


def test_parse_verdicts_accepts_fenced_reply() -> None:
    body = _reply({"key": "item:0", "verdict": "ok", "category": "none"})
    assert parse_verdicts(f"```json\n{body}\n```", ["item:0"]) == [
        ItemVerdict("item:0", "ok", "none")
    ]

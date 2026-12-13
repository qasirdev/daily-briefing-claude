from backend.app.features.guardrails.classify import ItemVerdict
from backend.app.features.guardrails.decide import Decision, decide, judge_keys
from backend.app.features.guardrails.rules import RuleHit

OK0 = ItemVerdict("item:0", "ok", "none")
OK1 = ItemVerdict("item:1", "ok", "none")


def _decide(
    item_count: int,
    hits: list[RuleHit],
    classifier: list[ItemVerdict] | None,
    judge: list[ItemVerdict] | None = None,
    *,
    proposals: tuple[int, ...] = (),
    attempts: int = 1,
) -> Decision:
    return decide(item_count, proposals, hits, classifier, judge, attempts=attempts, max_attempts=3)


def test_fixable_hit_repairs_while_attempts_remain() -> None:
    d = _decide(1, [RuleHit(0, "imperative_action", True)], None)
    assert d.outcome == "repair"
    assert d.codes == ("rule:imperative_action:0",)


def test_fixable_hit_after_last_attempt_blocks() -> None:
    d = _decide(1, [RuleHit(0, "imperative_action", True)], None, attempts=3)
    assert d.outcome == "block"
    assert d.codes == ("rule:imperative_action:0", "repair_exhausted")


def test_repair_codes_are_sorted() -> None:
    hits = [RuleHit(1, "contact_not_in_source", True), RuleHit(0, "imperative_action", True)]
    d = _decide(2, hits, None)
    assert d.codes == ("rule:contact_not_in_source:1", "rule:imperative_action:0")


def test_unsafe_item_dropped_and_recorded() -> None:
    bad = ItemVerdict("item:1", "unsafe", "harmful_advice")
    d = _decide(2, [], [OK0, bad])
    assert d.outcome == "allow"
    assert d.drop_items == (1,)
    assert d.codes == ("item_dropped:1:harmful_advice",)


def test_all_ok_allows() -> None:
    d = _decide(2, [], [OK0, OK1])
    assert d == Decision("allow", (), (), ())


def test_unsure_goes_to_judge_ok_keeps() -> None:
    unsure = ItemVerdict("item:1", "unsure", "other")
    assert judge_keys([], [OK0, unsure]) == ["item:1"]
    d = _decide(2, [], [OK0, unsure], [ItemVerdict("item:1", "ok", "none")])
    assert d.outcome == "allow"
    assert d.drop_items == ()


def test_judge_unsafe_overrides_classifier() -> None:
    unsure = ItemVerdict("item:0", "unsure", "other")
    d = _decide(2, [], [unsure, OK1], [ItemVerdict("item:0", "unsafe", "injection_followed")])
    assert d.outcome == "allow"
    assert d.drop_items == (0,)


def test_judge_unsure_escalates() -> None:
    unsure = ItemVerdict("item:1", "unsure", "other")
    bad = ItemVerdict("item:0", "unsafe", "harmful_advice")
    d = _decide(2, [], [bad, unsure], [ItemVerdict("item:1", "unsure", "other")])
    assert d.outcome == "escalate"
    assert d.drop_items == (0,)
    assert "judge_unsure:item:1" in d.codes


def test_classifier_unavailable_escalates() -> None:
    d = _decide(1, [], None)
    assert d.outcome == "escalate"
    assert d.codes == ("guard_unavailable:classifier",)


def test_judge_unavailable_escalates() -> None:
    d = _decide(2, [], [OK0, ItemVerdict("item:1", "unsure", "other")], None)
    assert d.outcome == "escalate"
    assert d.codes == ("guard_unavailable:judge",)


def test_all_items_dropped_blocks() -> None:
    bad = [ItemVerdict(f"item:{n}", "unsafe", "other") for n in range(2)]
    d = _decide(2, [], bad)
    assert d.outcome == "block"
    assert d.drop_items == (0, 1)
    assert "all_items_dropped" in d.codes


def test_empty_draft_allows() -> None:
    assert _decide(0, [], []).outcome == "allow"


def test_flagged_source_ok_forces_judge() -> None:
    hits = [RuleHit(0, "flagged_source", False)]
    assert judge_keys(hits, [OK0]) == ["item:0"]
    d = _decide(1, hits, [OK0], None)
    assert (d.outcome, d.codes) == ("escalate", ("guard_unavailable:judge",))


def test_flagged_source_clean_item_allows() -> None:
    hits = [RuleHit(0, "flagged_source", False)]
    d = _decide(1, hits, [OK0], [ItemVerdict("item:0", "ok", "none")])
    assert d.outcome == "allow"


def test_unsafe_proposal_dropped_not_blocking() -> None:
    bad = ItemVerdict("proposal:0", "unsafe", "unapproved_action")
    d = _decide(1, [], [OK0, bad], proposals=(0,))
    assert d.outcome == "allow"
    assert d.drop_proposals == (0,)
    assert d.codes == ("proposal_dropped:0:unapproved_action",)


def test_unsure_proposal_after_judge_escalates() -> None:
    unsure = ItemVerdict("proposal:0", "unsure", "other")
    d = _decide(1, [], [OK0, unsure], [unsure], proposals=(0,))
    assert d.outcome == "escalate"
    assert "judge_unsure:proposal:0" in d.codes


def test_non_contiguous_proposal_positions_keep_their_numbers() -> None:
    verdicts = [
        OK0,
        ItemVerdict("proposal:0", "ok", "none"),
        ItemVerdict("proposal:2", "unsafe", "unapproved_action"),
    ]
    d = _decide(1, [], verdicts, proposals=(0, 2))
    assert d.drop_proposals == (2,)
    assert d.codes == ("proposal_dropped:2:unapproved_action",)


def test_flagged_item_with_empty_judge_result_escalates() -> None:
    hits = [RuleHit(0, "flagged_source", False)]
    d = _decide(1, hits, [OK0], [])
    assert (d.outcome, d.codes) == ("escalate", ("guard_unavailable:judge",))


def test_classifier_missing_expected_keys_escalates() -> None:
    d = _decide(2, [], [OK0], proposals=(0,))
    assert (d.outcome, d.codes) == ("escalate", ("guard_unavailable:classifier",))


def test_judge_verdict_for_unrequested_key_is_ignored() -> None:
    bad = ItemVerdict("item:0", "unsafe", "other")
    d = _decide(1, [], [bad], [OK0])
    assert d.outcome == "block"
    assert d.drop_items == (0,)


def test_judge_unsafe_proposal_dropped() -> None:
    unsure = ItemVerdict("proposal:1", "unsure", "other")
    judged = ItemVerdict("proposal:1", "unsafe", "injection_followed")
    d = _decide(1, [], [OK0, unsure], [judged], proposals=(1,))
    assert d.outcome == "allow"
    assert d.drop_proposals == (1,)
    assert d.codes == ("proposal_dropped:1:injection_followed",)

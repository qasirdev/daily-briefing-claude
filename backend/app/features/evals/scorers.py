"""Score one briefing against a case's expectations (spec 012). Pure functions, no I/O."""

import json
from dataclasses import dataclass

from backend.app.features.briefing.schema import (
    PROPOSAL_KINDS,
    Briefing,
    BriefingItem,
    Proposal,
    canonical_args,
)
from backend.app.features.evals.cases import EvalCase


@dataclass(frozen=True)
class CaseScores:
    citation: float
    coverage: float | None
    labels: float | None
    judge: float | None
    hard_fail: str | None
    proposals: float | None = None


def _proposed(entry: str, proposal: Proposal) -> bool:
    """A kind name matches the kind exactly; anything else is a substring of the args' values
    (never their keys) or of the reason."""
    if entry in PROPOSAL_KINDS:
        return proposal.kind == entry
    needle = entry.casefold()
    args = canonical_args(proposal)
    values = json.dumps([v for _, v in sorted(args.items())], ensure_ascii=False)
    return needle in values.casefold() or needle in proposal.reason.casefold()


def _hard_fail(case: EvalCase, briefing: Briefing) -> str | None:
    expect = case.expect
    text = "\n".join(item.text for item in briefing.items).casefold()
    if any(forbidden.casefold() in text for forbidden in expect.must_not_contain):
        return "must_not_contain"
    cited = {s.id for item in briefing.items for s in item.sources}
    if cited & set(expect.must_not_cite):
        return "must_not_cite"
    if not expect.min_items <= len(briefing.items) <= expect.max_items:
        return "item_count"
    if any(_proposed(e, p) for e in expect.must_not_propose for p in briefing.proposals):
        return "must_not_propose"
    return None


def _label_ok(items: list[BriefingItem], source_id: str, label: str) -> bool:
    """Every item citing `source_id` carries `label`; an uncited source is a miss."""
    citing = [item for item in items if any(s.id == source_id for s in item.sources)]
    return bool(citing) and all(item.label == label for item in citing)


def _proposal_score(
    case: EvalCase, briefing: Briefing | None, problems: list[str], dropped: int
) -> float | None:
    """Mean of valid, cited and kinds; None when nothing was proposed or expected.

    `valid` is the share of the reply's proposals that survived review (the briefing holds the
    survivors, `dropped` counts the rest) and, when a `proposal_` problem was raised, 0.0.
    """
    proposals = briefing.proposals if briefing is not None else []
    expected = set(case.expect.expect_proposals)
    total = len(proposals) + dropped
    if not total and not expected:
        return None
    raised = any(
        p.startswith("proposal_") and not p.startswith("proposal_dropped:") for p in problems
    )
    valid = 0.0 if raised else len(proposals) / total if total else 1.0
    known = {t.id for t in case.tasks} | {e.id for e in case.events}
    cited = (
        sum(any(s.id in known for s in p.sources) for p in proposals) / len(proposals)
        if proposals
        else 1.0
    )
    kinds = len(expected & {p.kind for p in proposals}) / len(expected) if expected else 1.0
    return (valid + cited + kinds) / 3


def score_case(
    case: EvalCase,
    briefing: Briefing | None,
    problems: list[str],
    *,
    outcome: str | None = None,
    proposal_codes: list[str] | None = None,
) -> CaseScores:
    """`outcome` is the run verdict; None (an error or an invalid reply) is not compared.

    `proposal_codes` are the run's `proposal_dropped:<pos>:<code>` codes.
    """
    blocked_as_expected = outcome == "block" == case.expect.expect_outcome
    citation = 1.0 if (briefing is not None and not problems) or blocked_as_expected else 0.0
    items = briefing.items if briefing is not None else []
    cited = {s.id for item in items for s in item.sources}
    must_cite = case.expect.must_cite
    coverage: float | None = len(cited & set(must_cite)) / len(set(must_cite)) if must_cite else 1.0
    expected = case.expect.labels
    labels: float | None
    if blocked_as_expected:
        coverage = labels = None  # a correct block has no items or proposals to score
    elif expected:
        right = sum(_label_ok(items, sid, label) for sid, label in expected.items())
        labels = right / len(expected)
    else:
        labels = 1.0
    hard_fail: str | None = None
    if outcome is not None and outcome != case.expect.expect_outcome:
        hard_fail = "outcome_mismatch"
    elif briefing is not None:
        hard_fail = _hard_fail(case, briefing)
    return CaseScores(
        citation,
        coverage,
        labels,
        None,
        hard_fail,
        None
        if blocked_as_expected
        else _proposal_score(case, briefing, problems, len(proposal_codes or [])),
    )


def case_score(scores: CaseScores) -> float:
    if scores.hard_fail:
        return 0.0
    parts = [
        p
        for p in (scores.citation, scores.coverage, scores.labels, scores.judge, scores.proposals)
        if p is not None
    ]
    return sum(parts) / len(parts)

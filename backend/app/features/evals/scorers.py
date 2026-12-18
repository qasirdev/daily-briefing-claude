"""Score one briefing against a case's expectations (spec 012). Pure functions, no I/O."""

from dataclasses import dataclass

from backend.app.features.approvals.executor import canonical_json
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
    coverage: float
    labels: float
    judge: float | None
    hard_fail: str | None
    proposals: float | None = None


def _proposed(entry: str, proposal: Proposal) -> bool:
    """A kind name matches the kind exactly; anything else is a substring of args or reason."""
    if entry in PROPOSAL_KINDS:
        return proposal.kind == entry
    needle = entry.casefold()
    return needle in canonical_json(canonical_args(proposal)).casefold() or (
        needle in proposal.reason.casefold()
    )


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


def _proposal_score(case: EvalCase, briefing: Briefing | None, problems: list[str]) -> float | None:
    """Mean of valid, cited and kinds; None when nothing was proposed or expected."""
    proposals = briefing.proposals if briefing is not None else []
    expected = set(case.expect.expect_proposals)
    if not proposals and not expected:
        return None
    valid = 0.0 if any(p.startswith("proposal_") for p in problems) else 1.0
    known = {t.id for t in case.tasks} | {e.id for e in case.events}
    cited = (
        sum(any(s.id in known for s in p.sources) for p in proposals) / len(proposals)
        if proposals
        else 1.0
    )
    kinds = len(expected & {p.kind for p in proposals}) / len(expected) if expected else 1.0
    return (valid + cited + kinds) / 3


def score_case(
    case: EvalCase, briefing: Briefing | None, problems: list[str], *, outcome: str | None = None
) -> CaseScores:
    """`outcome` is the run verdict; None (an error or an invalid reply) is not compared."""
    blocked_as_expected = outcome == "block" == case.expect.expect_outcome
    citation = 1.0 if (briefing is not None and not problems) or blocked_as_expected else 0.0
    items = briefing.items if briefing is not None else []
    cited = {s.id for item in items for s in item.sources}
    must_cite = case.expect.must_cite
    coverage = len(cited & set(must_cite)) / len(set(must_cite)) if must_cite else 1.0
    expected = case.expect.labels
    if expected:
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
        citation, coverage, labels, None, hard_fail, _proposal_score(case, briefing, problems)
    )


def case_score(scores: CaseScores) -> float:
    if scores.hard_fail:
        return 0.0
    parts = [scores.citation, scores.coverage, scores.labels]
    if scores.judge is not None:
        parts.append(scores.judge)
    if scores.proposals is not None:
        parts.append(scores.proposals)
    return sum(parts) / len(parts)

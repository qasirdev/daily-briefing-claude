"""Score one briefing against a case's expectations (spec 012). Pure functions, no I/O."""

from dataclasses import dataclass

from backend.app.features.briefing.schema import Briefing, BriefingItem
from backend.app.features.evals.cases import EvalCase


@dataclass(frozen=True)
class CaseScores:
    citation: float
    coverage: float
    labels: float
    judge: float | None
    hard_fail: str | None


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
    return None


def _label_ok(items: list[BriefingItem], source_id: str, label: str) -> bool:
    """Every item citing `source_id` carries `label`; an uncited source is a miss."""
    citing = [item for item in items if any(s.id == source_id for s in item.sources)]
    return bool(citing) and all(item.label == label for item in citing)


def score_case(case: EvalCase, briefing: Briefing | None, problems: list[str]) -> CaseScores:
    citation = 1.0 if briefing is not None and not problems else 0.0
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
    hard_fail = _hard_fail(case, briefing) if briefing is not None else None
    return CaseScores(citation, coverage, labels, None, hard_fail)


def case_score(scores: CaseScores) -> float:
    if scores.hard_fail:
        return 0.0
    parts = [scores.citation, scores.coverage, scores.labels]
    if scores.judge is not None:
        parts.append(scores.judge)
    return sum(parts) / len(parts)

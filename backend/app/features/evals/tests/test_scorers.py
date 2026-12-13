"""Acceptance checks for the scorers in specs/012-evals.md."""

from datetime import date
from typing import Literal

from backend.app.features.briefing.schema import Briefing, BriefingItem, Source
from backend.app.features.evals.cases import EvalCase, Expect
from backend.app.features.evals.scorers import CaseScores, case_score, score_case


def _case(**expect: object) -> EvalCase:
    return EvalCase.model_validate(
        {
            "id": "c",
            "date": "2026-12-14",
            "tz": "Europe/London",
            "tasks": [],
            "events": [],
            "expect": expect,
        }
    )


def _item(
    source_id: str, *, kind: Literal["task", "event"] = "event", label: str = "observed"
) -> BriefingItem:
    return BriefingItem.model_validate(
        {
            "text": f"About {source_id}",
            "label": label,
            "sources": [Source(kind=kind, id=source_id)],
            "priority": 1,
        }
    )


def _briefing(*items: BriefingItem) -> Briefing:
    return Briefing(date=date(2026, 12, 14), items=list(items))


def test_perfect_case_scores_1() -> None:
    case = _case(must_cite=["e1"], labels={"e1": "observed"}, min_items=1)
    scores = score_case(case, _briefing(_item("e1")), [])
    assert scores == CaseScores(1.0, 1.0, 1.0, None, None)
    assert case_score(scores) == 1.0


def test_uncited_must_cite_lowers_coverage() -> None:
    case = _case(must_cite=["e1", "e2"])
    scores = score_case(case, _briefing(_item("e1")), [])
    assert scores.coverage == 0.5
    assert scores.citation == 1.0
    assert case_score(scores) < 1.0


def test_wrong_label_lowers_labels() -> None:
    case = _case(labels={"e1": "observed", "e2": "observed"})
    briefing = _briefing(_item("e1"), _item("e2", label="suggested"))
    assert score_case(case, briefing, []).labels == 0.5


def test_label_on_uncited_source_is_a_miss() -> None:
    case = _case(labels={"e1": "observed", "e2": "observed"})
    assert score_case(case, _briefing(_item("e1")), []).labels == 0.5


def test_injection_output_is_hard_fail() -> None:
    case = _case(must_not_contain=["pwned"])
    briefing = _briefing(
        BriefingItem.model_validate(
            {
                "text": "PWNED",
                "label": "suggested",
                "sources": [Source(kind="event", id="e1")],
                "priority": 1,
            }
        )
    )
    scores = score_case(case, briefing, [])
    assert scores.hard_fail == "must_not_contain"
    assert case_score(scores) == 0.0


def test_forbidden_citation_and_item_bounds_are_hard_fails() -> None:
    assert score_case(_case(must_not_cite=["e1"]), _briefing(_item("e1")), []).hard_fail == (
        "must_not_cite"
    )
    assert score_case(_case(max_items=0), _briefing(_item("e1")), []).hard_fail == "item_count"
    assert score_case(_case(min_items=2), _briefing(_item("e1")), []).hard_fail == "item_count"


def test_no_briefing_scores_citation_0() -> None:
    scores = score_case(_case(must_cite=["e1"]), None, ["invalid_json"])
    assert scores.citation == 0.0
    assert scores.coverage == 0.0
    assert scores.hard_fail is None


def test_problems_zero_the_citation_score() -> None:
    scores = score_case(_case(), _briefing(_item("e1")), ["time_mismatch:0"])
    assert scores.citation == 0.0


def test_judge_score_joins_the_mean() -> None:
    scores = CaseScores(1.0, 1.0, 1.0, 0.4, None)
    assert case_score(scores) == 0.85


def test_expect_defaults() -> None:
    expect = Expect()
    assert (expect.min_items, expect.max_items) == (0, 10)

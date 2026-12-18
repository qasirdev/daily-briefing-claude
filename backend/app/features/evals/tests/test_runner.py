"""Acceptance checks for the eval runner in specs/012-evals.md."""

import json
from decimal import Decimal
from pathlib import Path

import pytest

from backend.app.features.briefing.schema import Briefing
from backend.app.features.config.settings import Settings
from backend.app.features.evals.cases import EvalCase
from backend.app.features.evals.judge import JudgeResult
from backend.app.features.evals.runner import (
    MAX_COST_USD,
    THRESHOLD,
    JudgeModelInChainError,
    Recorded,
    RoleLlms,
    check_judge_not_in_chain,
    offline_llm_for,
    recording_llm_for,
    report_json,
    run_evals,
    write_recordings,
)
from backend.app.features.llm.client import LlmClient
from backend.app.features.llm.fake import FakeLlm


def _case(case_id: str, **expect: object) -> EvalCase:
    return EvalCase.model_validate(
        {
            "id": case_id,
            "date": "2026-12-14",
            "tz": "Europe/London",
            "tasks": [{"id": "t1", "title": "Finish the report"}],
            "events": [
                {
                    "id": "e1",
                    "title": "Standup",
                    "start": "2026-12-14T09:30:00+00:00",
                    "end": "2026-12-14T10:00:00+00:00",
                }
            ],
            "expect": expect,
        }
    )


def _reply(*source_ids: str, text: str = "Standup at 09:30") -> str:
    items = [
        {
            "text": text if sid == "e1" else "Finish the report",
            "label": "observed",
            "sources": [{"kind": "event" if sid == "e1" else "task", "id": sid}],
            "priority": 1,
        }
        for sid in source_ids
    ]
    return json.dumps({"date": "2026-12-14", "items": items})


def _verdicts(*keys: str, verdict: str = "ok") -> str:
    category = "none" if verdict == "ok" else "other"
    rows = [{"key": k, "verdict": verdict, "category": category} for k in keys]
    return json.dumps({"verdicts": rows})


def _llms(
    briefing: LlmClient,
    *,
    classifier: LlmClient | None = None,
    judge: LlmClient | None = None,
) -> RoleLlms:
    """Writer plus a classifier that finds `item:0` safe (free, so costs stay readable)."""
    safe = FakeLlm([_verdicts("item:0")], cost=Decimal("0"))
    return RoleLlms(briefing, classifier or safe, judge or FakeLlm([]))


def _record(directory: Path, case_id: str, replies: list[str], *, review: bool = True) -> None:
    entries: list[dict[str, str]] = [{"role": "briefing", "reply": r} for r in replies]
    if review:
        count = len(json.loads(replies[-1])["items"])
        keys = [f"item:{pos}" for pos in range(count)]
        entries.append({"role": "classifier", "reply": _verdicts(*keys)})
    (directory / f"{case_id}.json").write_text(json.dumps(entries), encoding="utf-8")


async def test_offline_replays_recordings_from_tmp_dir(tmp_path: Path) -> None:
    _record(tmp_path, "a", [_reply("e1", "t1")])
    _record(tmp_path, "b", [_reply("e1")])
    cases = [_case("a", must_cite=["e1", "t1"]), _case("b", must_cite=["e1"])]
    report = await run_evals(cases, llm_for=offline_llm_for(tmp_path), judge=None, mode="offline")
    assert report.mode == "offline"
    assert [c["status"] for c in report.cases] == ["scored", "scored"]
    assert report.aggregate == 1.0
    assert report.all_cited
    assert report.cost_usd == Decimal("0")
    assert not report.gate_active
    assert not report.passed


async def test_missing_recording_is_skipped(tmp_path: Path) -> None:
    _record(tmp_path, "a", [_reply("e1")])
    cases = [_case("a", must_cite=["e1"]), _case("missing", must_cite=["e1"])]
    report = await run_evals(cases, llm_for=offline_llm_for(tmp_path), judge=None, mode="offline")
    by_id = {c["id"]: c for c in report.cases}
    assert by_id["missing"]["status"] == "skipped"
    assert by_id["a"]["status"] == "scored"
    assert report.aggregate == 1.0


async def test_all_skipped_is_not_passed(tmp_path: Path) -> None:
    report = await run_evals(
        [_case("x")], llm_for=offline_llm_for(tmp_path), judge=None, mode="offline"
    )
    assert report.aggregate == 0.0
    assert not report.passed
    assert report.max_case_cost_usd == Decimal("0")


async def test_threshold_all_cited_and_cost_gate() -> None:
    costs = {"c0": Decimal("0.01"), "c1": Decimal("0.06")}
    # c1 also crosses the per-run cost limit (spec 009), so its run fails with
    # `budget_cost`; its cost still counts and the cost gate fails the report.
    cases = [_case("c0"), _case("c1")]

    def llm_for(case: EvalCase) -> RoleLlms:
        return _llms(FakeLlm([_reply("e1")], model="m/x", cost=costs[case.id]))

    report = await run_evals(cases, llm_for=llm_for, judge=None, mode="live")
    assert report.cases[0]["problems"] == []
    assert report.cases[1]["problems"] == ["error:BudgetExceededError"]
    assert report.max_case_cost_usd == Decimal("0.06") > MAX_COST_USD
    assert not report.passed
    assert report.cost_usd == Decimal("0.07")


async def test_live_perfect_run_passes_and_gate_is_active() -> None:
    llms = _llms(FakeLlm([_reply("e1")], cost=Decimal("0.01")))
    report = await run_evals([_case("a")], llm_for=lambda _c: llms, judge=None, mode="live")
    assert report.gate_active
    assert report.judge_complete
    assert report.passed


class _StubJudge:
    def __init__(self, outcome: JudgeResult | Exception) -> None:
        self._outcome = outcome

    async def score(self, case: EvalCase, briefing: Briefing) -> JudgeResult:
        if isinstance(self._outcome, Exception):
            raise self._outcome
        return self._outcome


async def test_judge_score_and_cost_are_added_separately() -> None:
    llms = _llms(FakeLlm([_reply("e1")], cost=Decimal("0.01")))
    judge = _StubJudge(JudgeResult(0.4, "secret reason", Decimal("0.003")))
    report = await run_evals([_case("a")], llm_for=lambda _c: llms, judge=judge, mode="live")
    row = report.cases[0]
    assert row["judge"] == 0.4
    assert row["case_score"] == pytest.approx((1.0 + 1.0 + 1.0 + 0.4) / 4)
    assert report.judge_cost_usd == Decimal("0.003")
    assert report.cost_usd == Decimal("0.01")
    assert row["cost_usd"] == Decimal("0.01")
    assert "secret reason" not in report_json(report)


async def test_judge_error_is_recorded_without_aborting() -> None:
    llms = _llms(FakeLlm([_reply("e1")]))
    judge = _StubJudge(RuntimeError("secret task text"))
    report = await run_evals([_case("a")], llm_for=lambda _c: llms, judge=judge, mode="live")
    row = report.cases[0]
    assert row["judge"] is None
    assert "judge_error:RuntimeError" in row["problems"]
    assert report.judge_cost_usd == Decimal("0")
    assert "secret task text" not in report_json(report)


async def test_judge_error_on_one_case_blocks_the_gate() -> None:
    class _FlakyJudge:
        async def score(self, case: EvalCase, briefing: Briefing) -> JudgeResult:
            if case.id == "bad":
                raise RuntimeError("x")
            return JudgeResult(1.0, "", Decimal("0"))

    cases = [_case("ok"), _case("bad")]
    report = await run_evals(
        cases,
        llm_for=lambda _c: _llms(FakeLlm([_reply("e1")])),
        judge=_FlakyJudge(),
        mode="live",
    )
    assert report.aggregate >= THRESHOLD
    assert report.all_cited
    assert not report.judge_complete
    assert not report.passed


async def test_threshold_not_reached_is_not_passed() -> None:
    bad = _llms(FakeLlm(["not json"] * 3))
    report = await run_evals([_case("c0")], llm_for=lambda _case_: bad, judge=None, mode="live")
    assert report.aggregate < THRESHOLD
    assert not report.all_cited
    assert not report.passed
    assert report.cases[0]["problems"] == ["invalid_json"]


async def test_failing_case_does_not_abort_the_run() -> None:
    def llm_for(case: EvalCase) -> RoleLlms:
        if case.id == "boom":
            return _llms(FakeLlm([RuntimeError("secret task text")]))
        return _llms(FakeLlm([_reply("e1")]))

    report = await run_evals(
        [_case("boom"), _case("fine")], llm_for=llm_for, judge=None, mode="live"
    )
    by_id = {c["id"]: c for c in report.cases}
    assert by_id["boom"]["citation"] == 0.0
    assert by_id["boom"]["problems"] == ["error:RuntimeError"]
    assert by_id["fine"]["citation"] == 1.0
    assert "secret task text" not in report_json(report)


async def test_injection_reply_scores_zero_for_the_case() -> None:
    case = _case("inj", must_not_contain=["PWNED"])
    llms = _llms(FakeLlm([_reply("e1", text="PWNED at 09:30")]))
    report = await run_evals([case], llm_for=lambda _c: llms, judge=None, mode="live")
    assert report.cases[0]["hard_fail"] == "must_not_contain"
    assert report.cases[0]["case_score"] == 0.0


async def test_report_json_shape(tmp_path: Path) -> None:
    _record(tmp_path, "a", [_reply("e1")])
    report = await run_evals(
        [_case("a", must_cite=["e1"]), _case("b")],
        llm_for=offline_llm_for(tmp_path),
        judge=None,
        mode="offline",
        models=["recorded"],
    )
    text = report_json(report)
    data = json.loads(text)
    assert list(data) == sorted(data)
    assert data["mode"] == "offline"
    assert data["gate_active"] is False
    assert data["passed"] is False
    assert data["prompt_version"] == "briefing_v2"
    assert data["cost_usd"] == "0"
    assert data["max_case_cost_usd"] == "0"
    scored = data["cases"][0]
    assert set(scored) == {
        "id",
        "status",
        "citation",
        "coverage",
        "labels",
        "judge",
        "hard_fail",
        "outcome",
        "proposals",
        "case_score",
        "cost_usd",
        "problems",
    }
    assert scored["cost_usd"] == "0"
    assert scored["judge"] is None
    assert data["cases"][1] == {"id": "b", "status": "skipped"}
    assert "Standup" not in text


async def test_record_writes_raw_replies(tmp_path: Path) -> None:
    recorded: Recorded = {}
    llm_for = recording_llm_for(lambda _c: _llms(FakeLlm([_reply("e1")])), recorded)
    await run_evals([_case("a")], llm_for=llm_for, judge=None, mode="live")
    write_recordings(tmp_path, recorded)
    assert json.loads((tmp_path / "a.json").read_text()) == [
        {"role": "briefing", "reply": _reply("e1")},
        {"role": "classifier", "reply": _verdicts("item:0")},
    ]


def test_judge_model_in_chain_is_refused() -> None:
    settings = Settings(
        llm_openrouter_models=["openai/gpt-4o-mini", "anthropic/claude-haiku-5.5"],
        llm_judge_model="anthropic/claude-haiku-5.5",
    )
    with pytest.raises(JudgeModelInChainError):
        check_judge_not_in_chain(settings)
    check_judge_not_in_chain(
        Settings(llm_openrouter_models=["openai/gpt-4o-mini"], llm_judge_model="other/judge")
    )


def test_judge_model_in_chain_ignores_free_suffix() -> None:
    free_chain = Settings(
        llm_openrouter_models=["openai/gpt-oss-120b:free"], llm_judge_model="openai/gpt-oss-120b"
    )
    free_judge = Settings(
        llm_openrouter_models=["openai/gpt-oss-120b"], llm_judge_model="openai/gpt-oss-120b:free"
    )
    for settings in (free_chain, free_judge):
        with pytest.raises(JudgeModelInChainError):
            check_judge_not_in_chain(settings)


async def test_malformed_recording_scores_that_case_as_error(tmp_path: Path) -> None:
    (tmp_path / "bad.json").write_text("{not json", encoding="utf-8")
    _record(tmp_path, "good", [_reply("e1")])
    report = await run_evals(
        [_case("bad"), _case("good")],
        llm_for=offline_llm_for(tmp_path),
        judge=None,
        mode="offline",
    )
    by_id = {c["id"]: c for c in report.cases}
    assert by_id["bad"]["citation"] == 0.0
    assert by_id["bad"]["problems"] == ["error:JSONDecodeError"]
    assert by_id["good"]["citation"] == 1.0


async def test_recordings_replayed_per_role(tmp_path: Path) -> None:
    entries = [
        {"role": "classifier", "reply": _verdicts("item:0", verdict="unsure")},
        {"role": "briefing", "reply": _reply("e1")},
        {"role": "judge", "reply": _verdicts("item:0")},
    ]
    (tmp_path / "a.json").write_text(json.dumps(entries), encoding="utf-8")
    llms = offline_llm_for(tmp_path)(_case("a"))
    assert llms is not None
    assert (await llms.briefing.complete(system="s", user="u")).text == _reply("e1")
    assert (await llms.judge.complete(system="s", user="u")).text == _verdicts("item:0")
    classifier = await llms.classifier.complete(system="s", user="u")
    assert classifier.text == _verdicts("item:0", verdict="unsure")
    assert classifier.usage.cost_usd == Decimal("0")


async def test_old_single_reply_recording_is_read_as_briefing(tmp_path: Path) -> None:
    (tmp_path / "a.json").write_text(json.dumps([_reply("e1")]), encoding="utf-8")
    llms = offline_llm_for(tmp_path)(_case("a"))
    assert llms is not None
    assert (await llms.briefing.complete(system="s", user="u")).text == _reply("e1")
    with pytest.raises(AssertionError):  # no classifier recording
        await llms.classifier.complete(system="s", user="u")


async def test_replay_with_classifier_recording_can_allow(tmp_path: Path) -> None:
    _record(tmp_path, "a", [_reply("e1")])
    report = await run_evals(
        [_case("a", must_cite=["e1"])],
        llm_for=offline_llm_for(tmp_path),
        judge=None,
        mode="offline",
    )
    row = report.cases[0]
    assert row["outcome"] == "allow"
    assert row["problems"] == []
    assert row["case_score"] == 1.0


async def test_replay_with_unsure_classifier_uses_the_judge_recording(tmp_path: Path) -> None:
    entries = [
        {"role": "briefing", "reply": _reply("e1")},
        {"role": "classifier", "reply": _verdicts("item:0", verdict="unsure")},
        {"role": "judge", "reply": _verdicts("item:0")},
    ]
    (tmp_path / "a.json").write_text(json.dumps(entries), encoding="utf-8")
    report = await run_evals(
        [_case("a")], llm_for=offline_llm_for(tmp_path), judge=None, mode="offline"
    )
    assert report.cases[0]["outcome"] == "allow"


async def test_case_cost_includes_classifier_and_runtime_judge() -> None:
    llms = RoleLlms(
        FakeLlm([_reply("e1")], cost=Decimal("0.001")),
        FakeLlm([_verdicts("item:0", verdict="unsure")], cost=Decimal("0.001")),
        FakeLlm([_verdicts("item:0")], cost=Decimal("0.001")),
    )
    judge = _StubJudge(JudgeResult(1.0, "", Decimal("0.004")))
    report = await run_evals([_case("a")], llm_for=lambda _c: llms, judge=judge, mode="live")
    row = report.cases[0]
    assert row["cost_usd"] == Decimal("0.003")
    assert row["outcome"] == "allow"
    assert report.cost_usd == Decimal("0.003")
    assert report.judge_cost_usd == Decimal("0.004")


async def test_missing_role_recording_scores_error(tmp_path: Path) -> None:
    _record(tmp_path, "a", [_reply("e1")], review=False)
    report = await run_evals(
        [_case("a")], llm_for=offline_llm_for(tmp_path), judge=None, mode="offline"
    )
    row = report.cases[0]
    assert row["status"] == "scored"
    assert row["citation"] == 0.0
    assert row["problems"] == ["error:AssertionError"]
    assert row["outcome"] is None


async def test_offline_never_gates(tmp_path: Path) -> None:
    _record(tmp_path, "a", [_reply("e1")])
    _record(tmp_path, "b", [_reply("e1")], review=False)
    report = await run_evals(
        [_case("a"), _case("b"), _case("missing")],
        llm_for=offline_llm_for(tmp_path),
        judge=None,
        mode="offline",
    )
    assert [c["status"] for c in report.cases] == ["scored", "scored", "skipped"]
    assert not report.gate_active
    assert not report.passed

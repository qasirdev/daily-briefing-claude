"""Acceptance checks for the LLM judge in specs/012-evals.md."""

import re
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
import yaml
from pydantic import SecretStr

from backend.app.features.briefing.schema import Briefing, BriefingItem, Source
from backend.app.features.config.settings import Settings
from backend.app.features.evals.cases import EvalCase
from backend.app.features.evals.judge import JudgeResult, LlmJudge, judge_from_settings
from backend.app.features.llm.client import OpenRouterClient, client_from_settings
from backend.app.features.llm.fake import FakeLlm


def _case() -> EvalCase:
    return EvalCase.model_validate(
        {
            "id": "c",
            "date": "2026-12-14",
            "tz": "Europe/London",
            "tasks": [{"id": "t1", "title": "Finish the report"}],
            "events": [],
            "expect": {},
        }
    )


def _briefing() -> Briefing:
    item = BriefingItem(
        text="Finish the report",
        label="observed",
        sources=[Source(kind="task", id="t1")],
        priority=1,
    )
    return Briefing(date=date(2026, 12, 14), items=[item])


async def test_judge_parses_score() -> None:
    llm = FakeLlm(['{"score": 0.8, "reason": "Faithful and short."}'], cost=Decimal("0.002"))
    result = await LlmJudge(llm).score(_case(), _briefing())
    assert result == JudgeResult(0.8, "Faithful and short.", Decimal("0.002"))


@pytest.mark.parametrize(
    "reply",
    [
        "not json",
        "[1]",
        '{"reason": "x"}',
        '{"score": "high"}',
        '{"score": true}',
        '{"score": 1' + "0" * 400 + "}",
        '{"score": NaN}',
    ],
)
async def test_judge_invalid_reply_scores_zero(reply: str) -> None:
    result = await LlmJudge(FakeLlm([reply])).score(_case(), _briefing())
    assert (result.score, result.reason) == (0.0, "judge_invalid_reply")


async def test_judge_clamps_out_of_range() -> None:
    high = await LlmJudge(FakeLlm(['{"score": 1.7, "reason": "r"}'])).score(_case(), _briefing())
    low = await LlmJudge(FakeLlm(['{"score": -2, "reason": "r"}'])).score(_case(), _briefing())
    assert (high.score, low.score) == (1.0, 0.0)


async def test_judge_truncates_reason() -> None:
    reply = '{"score": 0.5, "reason": "' + "x" * 500 + '"}'
    result = await LlmJudge(FakeLlm([reply])).score(_case(), _briefing())
    assert len(result.reason) <= 300


def test_judge_must_differ_from_chain() -> None:
    settings = Settings(
        llm_openrouter_models=["openai/gpt-oss-120b:free"], llm_judge_model="openai/gpt-oss-120b"
    )
    with pytest.raises(ValueError, match="judge model must differ from the briefing chain"):
        judge_from_settings(settings)
    flipped = Settings(
        llm_openrouter_models=["openai/gpt-oss-120b"], llm_judge_model="openai/gpt-oss-120b:free"
    )
    with pytest.raises(ValueError, match="must differ"):
        judge_from_settings(flipped)


async def test_judge_prompt_wraps_briefing_untrusted() -> None:
    llm = FakeLlm(['{"score": 1, "reason": "ok"}'])
    await LlmJudge(llm).score(_case(), _briefing())
    system, user = llm.calls[0]
    assert user.startswith("<untrusted_data>") and user.endswith("</untrusted_data>")
    assert "Finish the report" in user
    assert user.count("<untrusted_data>") == 1
    assert "Finish the report" not in system


def test_evals_workflow_is_pinned_and_gated() -> None:
    path = Path(__file__).parents[5] / ".github" / "workflows" / "evals.yml"
    text = path.read_text(encoding="utf-8")
    data = yaml.safe_load(text)
    triggers = data[True] if True in data else data["on"]  # YAML reads a bare `on` as True
    assert triggers["pull_request"]["paths"] == [
        "backend/app/features/briefing/**",
        "backend/app/features/llm/**",
        "backend/app/features/screening/**",
        "backend/app/features/evals/**",
        ".github/workflows/evals.yml",
    ]
    assert "workflow_dispatch" in triggers
    assert data["permissions"] == {"contents": "read"}
    assert "eval --live --record --report eval-report.json" in text
    assert "OPENROUTER_API_KEY is not set; offline evals only, the gate is not active." in text
    uses = re.findall(r"uses:\s*(\S+)", text)
    assert uses
    assert all(re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", u) for u in uses)
    steps = {step["name"]: step for step in data["jobs"]["evals"]["steps"] if "name" in step}
    live, offline = steps["Live evals (gate)"], steps["Offline evals (no gate)"]
    assert live["if"] == "env.HAS_OPENROUTER_KEY == 'true'"
    assert offline["if"] == "env.HAS_OPENROUTER_KEY != 'true'"
    assert "continue-on-error" not in live
    assert "continue-on-error" not in data["jobs"]["evals"]


def test_judge_client_never_falls_back_locally() -> None:
    settings = Settings(
        openrouter_api_key=SecretStr("k"),
        llm_openrouter_models=["openai/gpt-4o-mini"],
        llm_judge_model="other/judge",
        local_llm_enabled=True,
    )
    judge_llm = judge_from_settings(settings)._llm
    assert isinstance(judge_llm, OpenRouterClient)
    assert judge_llm._local is None
    assert client_from_settings(settings)._local is not None

"""Run eval cases through the real briefing graph and report scores (spec 012).

Reports hold ids, scores, cost and problem codes only, never briefing, task or event text
(standing rule 2).
"""

import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, Protocol

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import BaseModel

from backend.app.features.briefing.graph import BriefingState, GraphDeps, build_graph
from backend.app.features.briefing.prompt import PROMPT_VERSION
from backend.app.features.briefing.schema import Briefing, TaskInput
from backend.app.features.briefing.store import MemoryBriefingStore
from backend.app.features.calendar.fixture import FixtureCalendarSource
from backend.app.features.calendar.source import CalendarEvent
from backend.app.features.evals.cases import EvalCase
from backend.app.features.evals.judge import JudgeResult
from backend.app.features.evals.scorers import case_score, score_case
from backend.app.features.llm.client import LlmClient, LlmReply
from backend.app.features.llm.fake import FakeLlm
from backend.app.features.runs.limits import MemoryLimitRecorder
from backend.app.features.runs.repo import RunState

THRESHOLD = 0.85
MAX_COST_USD = Decimal("0.05")
OFFLINE_MODEL = "recorded"


class Judge(Protocol):
    """Scores a briefing 0..1; the result carries the judge call's cost."""

    async def score(self, case: EvalCase, briefing: Briefing) -> JudgeResult: ...


Outcome = Literal["allow", "escalate", "block"]
Role = Literal["briefing", "classifier", "judge"]
ROLES: tuple[Role, ...] = ("briefing", "classifier", "judge")


@dataclass
class RoleLlms:
    """The three model clients one case needs: the writer, the classifier and the runtime judge."""

    briefing: LlmClient
    classifier: LlmClient
    judge: LlmClient


@dataclass
class CaseRun:
    briefing: Briefing | None
    problems: list[str]
    cost: Decimal
    outcome: Outcome | None  # the run verdict; None when the run errored or failed validation
    proposal_codes: list[str] = field(default_factory=list)  # `proposal_dropped:<pos>:<code>`


Recorded = dict[str, list[dict[str, str]]]  # case id -> [{"role", "reply"}] in call order


class EvalReport(BaseModel):
    mode: Literal["live", "offline"]
    models: list[str]
    judge_model: str | None
    prompt_version: str
    aggregate: float
    all_cited: bool
    max_case_cost_usd: Decimal
    gate_active: bool
    judge_complete: bool
    passed: bool
    cost_usd: Decimal
    judge_cost_usd: Decimal
    cases: list[dict[str, Any]]


class CostRecorder(MemoryLimitRecorder):
    """Run recorder that sums the cost of the run's LLM calls and enforces the limits."""

    async def create_run(self, run_date: date, prompt_version: str) -> uuid.UUID:
        return uuid.uuid4()

    async def run_state(self, run_id: uuid.UUID) -> RunState | None:
        return RunState("in_progress", None)

    async def record_step(self, *args: Any, **kwargs: Any) -> None:
        return None

    async def finish_run(self, *args: Any, **kwargs: Any) -> None:
        return None

    async def run_exists(self, run_id: uuid.UUID) -> bool:
        return True

    async def run_ids_before(self, cutoff: date) -> list[uuid.UUID]:
        return []

    async def mark_degraded(self, run_id: uuid.UUID, degraded: bool = True) -> None:
        return None

    async def reopen_run(self, run_id: uuid.UUID) -> bool:
        return False


class RecordingLlm:
    """Wraps a client and keeps the raw reply texts with their role (for `--record`)."""

    def __init__(self, inner: LlmClient, sink: list[dict[str, str]], role: Role) -> None:
        self._inner = inner
        self._sink = sink
        self._role = role

    async def complete(
        self, *, system: str, user: str, json_schema: dict[str, Any] | None = None
    ) -> LlmReply:
        reply = await self._inner.complete(system=system, user=user, json_schema=json_schema)
        self._sink.append({"role": self._role, "reply": reply.text})
        return reply


def recording_llm_for(
    llm_for: Callable[[EvalCase], RoleLlms | None], recorded: Recorded
) -> Callable[[EvalCase], RoleLlms | None]:
    def wrapped(case: EvalCase) -> RoleLlms | None:
        inner = llm_for(case)
        if inner is None:
            return None
        sink = recorded.setdefault(case.id, [])
        return RoleLlms(
            RecordingLlm(inner.briefing, sink, "briefing"),
            RecordingLlm(inner.classifier, sink, "classifier"),
            RecordingLlm(inner.judge, sink, "judge"),
        )

    return wrapped


def _parse_recording(raw: Any) -> list[tuple[Role, str]]:
    """A list of `{"role", "reply"}` objects; a bare string is an old briefing reply."""
    if not isinstance(raw, list):
        raise ValueError("recording_malformed")
    entries: list[tuple[Role, str]] = []
    for e in raw:
        if isinstance(e, str):
            entries.append(("briefing", e))
        elif isinstance(e, dict) and e.get("role") in ROLES and isinstance(e.get("reply"), str):
            entries.append((e["role"], e["reply"]))
        else:
            raise ValueError("recording_malformed")
    return entries


def _replies(entries: list[tuple[Role, str]], role: Role) -> list[str | Exception]:
    return [reply for r, reply in entries if r == role]


def offline_llm_for(recordings: Path) -> Callable[[EvalCase], RoleLlms | None]:
    """Replay `<recordings>/<case-id>.json` through one `FakeLlm` per role at zero cost.

    None if the file is absent. A role with no recorded reply raises when called, which
    scores the case `error:AssertionError` rather than letting it pass.
    """

    def fake(entries: list[tuple[Role, str]], role: Role) -> FakeLlm:
        return FakeLlm(_replies(entries, role), model=OFFLINE_MODEL, cost=Decimal("0"))

    def llm_for(case: EvalCase) -> RoleLlms | None:
        path = recordings / f"{case.id}.json"
        if not path.is_file():
            return None
        entries = _parse_recording(json.loads(path.read_text(encoding="utf-8")))
        return RoleLlms(
            fake(entries, "briefing"), fake(entries, "classifier"), fake(entries, "judge")
        )

    return llm_for


def write_recordings(directory: Path, recorded: Recorded) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for case_id, replies in recorded.items():
        (directory / f"{case_id}.json").write_text(
            json.dumps(replies, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )


def _calendar(case: EvalCase) -> FixtureCalendarSource:
    return FixtureCalendarSource(
        [
            CalendarEvent(
                id=e.id,
                title=e.title,
                start=e.start,
                end=e.end,
                all_day=e.all_day,
                location=e.location or None,
                description=e.description or None,
            )
            for e in case.events
        ]
    )


async def _run_case(case: EvalCase, llms: RoleLlms) -> CaseRun:
    recorder = CostRecorder()

    async def load_tasks() -> list[TaskInput]:
        return list(case.tasks)

    deps = GraphDeps(
        load_tasks=load_tasks,
        calendar=_calendar(case),
        llm=llms.briefing,
        classifier=llms.classifier,
        judge=llms.judge,
        store=MemoryBriefingStore(),
        runs=recorder,
        memory=None,
    )
    run_id = str(uuid.uuid4())
    start: BriefingState = {
        "run_id": run_id,
        "run_date": case.date.isoformat(),
        "tz": case.tz,
        "attempts": 0,
        "problems": [],
    }
    config: RunnableConfig = {"configurable": {"thread_id": run_id}}
    try:
        graph = build_graph(deps).compile(checkpointer=InMemorySaver())
        state = await graph.ainvoke(start, config)
    except Exception as exc:
        # The class name only: exception text can carry task or event text.
        return CaseRun(None, [f"error:{type(exc).__name__}"], recorder.cost, None)
    problems = list(state.get("problems") or [])
    verdict = state.get("verdict")
    outcome: Outcome | None = verdict if verdict in ("allow", "escalate", "block") else None
    codes = [c for c in state.get("codes") or [] if c.startswith("proposal_dropped:")]
    draft = state.get("draft")
    if state.get("outcome") != "persist" or draft is None:
        return CaseRun(None, problems or ["not_persisted"], recorder.cost, outcome, codes)
    return CaseRun(Briefing.model_validate(draft), problems, recorder.cost, outcome, codes)


async def run_evals(
    cases: list[EvalCase],
    *,
    llm_for: Callable[[EvalCase], RoleLlms | None],
    judge: Judge | None,
    mode: Literal["live", "offline"],
    models: list[str] | None = None,
    judge_model: str | None = None,
) -> EvalReport:
    """Run every case; a case whose `llm_for` is None is skipped and excluded."""
    rows: list[dict[str, Any]] = []
    scored: list[tuple[float, float, Decimal]] = []
    total_cost = Decimal("0")
    judge_cost = Decimal("0")
    for case in cases:
        try:
            llm = llm_for(case)
        except Exception as exc:
            # A malformed recording scores this case 0; the class name only (rule 2).
            run = CaseRun(None, [f"error:{type(exc).__name__}"], Decimal("0"), None)
        else:
            if llm is None:
                rows.append({"id": case.id, "status": "skipped"})
                continue
            run = await _run_case(case, llm)
        briefing, problems, cost = run.briefing, run.problems, run.cost
        scores = score_case(
            case, briefing, problems, outcome=run.outcome, proposal_codes=run.proposal_codes
        )
        if judge is not None and briefing is not None:
            try:
                result = await judge.score(case, briefing)
            except Exception as exc:
                problems = [*problems, f"judge_error:{type(exc).__name__}"]
            else:
                scores = replace(scores, judge=result.score)
                judge_cost += result.cost_usd
        final = case_score(scores)
        total_cost += cost
        scored.append((final, scores.citation, cost))
        rows.append(
            {
                "id": case.id,
                "status": "scored",
                "citation": scores.citation,
                "coverage": scores.coverage,
                "labels": scores.labels,
                "judge": scores.judge,
                "hard_fail": scores.hard_fail,
                "outcome": run.outcome,
                "proposals": scores.proposals,
                "case_score": final,
                "cost_usd": cost,
                "problems": problems,
            }
        )
    aggregate = sum(s[0] for s in scored) / len(scored) if scored else 0.0
    all_cited = bool(scored) and all(s[1] == 1.0 for s in scored)
    max_cost = max((s[2] for s in scored), default=Decimal("0"))
    # With a judge configured, every scored case needs a judge score for the gate to pass.
    judge_complete = judge is None or all(r["judge"] is not None for r in rows if "judge" in r)
    return EvalReport(
        mode=mode,
        models=models or [],
        judge_model=judge_model,
        prompt_version=PROMPT_VERSION,
        aggregate=aggregate,
        all_cited=all_cited,
        max_case_cost_usd=max_cost,
        gate_active=mode == "live",
        judge_complete=judge_complete,
        # Only a live run is the gate; an offline report never passes.
        passed=mode == "live"
        and bool(scored)
        and aggregate >= THRESHOLD
        and all_cited
        and max_cost <= MAX_COST_USD
        and judge_complete,
        cost_usd=total_cost,
        judge_cost_usd=judge_cost,
        cases=rows,
    )


def report_json(report: EvalReport) -> str:
    return json.dumps(report.model_dump(mode="json"), sort_keys=True, indent=2) + "\n"

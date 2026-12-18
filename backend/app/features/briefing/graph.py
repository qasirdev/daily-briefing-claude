"""The briefing agent as a LangGraph state graph (spec 010).

State holds JSON-safe plain data only: never the deps, clients, tokens or secrets
(standing rule 12). Spans and step records carry ids, counts and codes (standing rule 2).
"""

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, Literal, Protocol, TypedDict, cast
from zoneinfo import ZoneInfo

from langgraph.graph import END, START, StateGraph
from opentelemetry import trace
from opentelemetry.trace import INVALID_SPAN, Span, Tracer

from backend.app.features.briefing.prompt import build_messages, build_repair_messages
from backend.app.features.briefing.schema import (
    BRIEFING_JSON_SCHEMA,
    Briefing,
    BriefingInputs,
    EventInput,
    TaskInput,
    canonical_args,
)
from backend.app.features.briefing.store import BriefingStatus, BriefingStore
from backend.app.features.briefing.validate import parse_reply, validate_briefing
from backend.app.features.calendar.source import (
    CalendarAuthError,
    CalendarError,
    CalendarEvent,
    CalendarScopeError,
    CalendarSource,
)
from backend.app.features.guardrails.classify import (
    VERDICT_JSON_SCHEMA,
    ItemVerdict,
    ProposalEntry,
    build_classifier_messages,
    build_judge_messages,
    item_key,
    parse_verdicts,
    proposal_key,
)
from backend.app.features.guardrails.decide import Decision, decide, judge_keys
from backend.app.features.guardrails.rules import (
    ProposalDrop,
    ProposalDropCode,
    RuleCode,
    RuleHit,
    check_items,
    check_proposals,
)
from backend.app.features.llm.client import LlmClient, LlmError, LlmReply, LlmUsage
from backend.app.features.memory.store import MemoryRead
from backend.app.features.runs.limits import (
    LimitRecorder,
    MemoryLimitRecorder,
    ReserveResult,
    RunLimits,
    limited_call,
)
from backend.app.features.runs.repo import RunState
from backend.app.features.runs.tracing import StepRecorder, StepResult, set_attrs, traced_step
from backend.app.features.screening.screen import LIMITS, screen_text
from backend.app.features.tasks.schemas import TaskOut

MAX_ATTEMPTS = 3  # 1 generate + 2 repairs

LlmRole = Literal["briefing", "classifier", "judge"]


class BriefingState(TypedDict, total=False):
    run_id: str
    run_date: str
    tz: str
    raw: dict[str, Any]
    inputs: dict[str, Any]
    reply: str
    draft: dict[str, Any] | None
    problems: list[str]
    attempts: int
    outcome: str
    preferences: str  # the memory file's text, read once; absent in older checkpoints
    degraded: list[str]  # input codes read as empty after a transient failure, e.g. "calendar"
    hits: list[dict[str, Any]]  # tier-1 rule hits: pos, code, fixable
    proposal_drops: list[dict[str, Any]]  # tier-1 proposal drops: original pos, code
    classifier: list[dict[str, Any]] | None  # verdicts; None = unavailable
    judge: list[dict[str, Any]] | None
    codes: list[str]  # the review's codes (no model text)
    drop_items: list[int]  # item positions `decide` removed before persist
    drop_proposals: list[int]  # original proposal positions `decide` removed
    verdict: str  # allow | repair | escalate | block, from `decide`
    error_code: str  # why a run failed: validation_failed, repair_exhausted, all_items_dropped


class DecisionMissingError(Exception):
    """`persist` was reached without a persistable review decision (message: the outcome)."""


class PreferencesSource(Protocol):
    """Where the user's preferences come from (`MemoryFile`)."""

    def read(self) -> MemoryRead: ...


class RunRecorder(StepRecorder, Protocol):
    """The parts of `RunStore` the agent uses."""

    async def create_run(self, run_date: date, prompt_version: str) -> uuid.UUID: ...

    async def reserve_llm_call(
        self, run_id: uuid.UUID, max_calls: int, max_cost: Decimal
    ) -> ReserveResult: ...

    async def add_usage(self, run_id: uuid.UUID, usage: LlmUsage, model: str) -> Decimal: ...

    async def run_state(self, run_id: uuid.UUID) -> RunState | None: ...

    async def finish_run(
        self,
        run_id: uuid.UUID,
        status: Literal["succeeded", "failed"],
        verdict: Literal["allow", "escalate", "block"] | None,
        error_code: str | None,
    ) -> None: ...

    async def run_exists(self, run_id: uuid.UUID) -> bool: ...

    async def run_ids_before(self, cutoff: date) -> list[uuid.UUID]: ...

    async def mark_degraded(self, run_id: uuid.UUID, degraded: bool = True) -> None: ...

    async def reopen_run(self, run_id: uuid.UUID) -> bool: ...


@dataclass
class GraphDeps:
    load_tasks: Callable[[], Awaitable[list[TaskInput]]]
    calendar: CalendarSource
    llm: LlmClient
    store: BriefingStore
    runs: RunRecorder | None
    tracer: Tracer | None = None
    limits: RunLimits = field(default_factory=RunLimits)
    # None means unavailable: the review escalates instead of allowing (fail safe).
    classifier: LlmClient | None = None
    judge: LlmClient | None = None
    # None means no preferences, not degraded (tests, evals).
    memory: PreferencesSource | None = None


def task_input(task: TaskOut) -> TaskInput:
    return TaskInput(
        id=str(task.id),
        title=task.title,
        notes=task.notes or "",
        due_date=task.due_date,
        priority=task.priority,
    )


def _event_dict(event: CalendarEvent) -> dict[str, Any]:
    return {
        "id": event.id,
        "title": event.title,
        "start": event.start.isoformat(),
        "end": event.end.isoformat(),
        "all_day": event.all_day,
        "location": event.location,
        "description": event.description,
    }


def _screen(raw: str | None, field: str, flags: set[str]) -> str:
    screened = screen_text(raw, max_len=LIMITS[field])
    flags.update(screened.flags)
    return screened.text


def _screen_inputs(state: BriefingState) -> BriefingInputs:
    raw = state["raw"]
    all_flags: dict[str, list[str]] = {}
    tasks: list[TaskInput] = []
    for item in raw["tasks"]:
        flags: set[str] = set()
        task = TaskInput.model_validate(item)
        task.title = _screen(task.title, "title", flags)
        task.notes = _screen(task.notes, "notes", flags)
        tasks.append(task)
        if flags:
            all_flags[f"task:{task.id}"] = sorted(flags)
    events: list[EventInput] = []
    for item in raw["events"]:
        flags = set()
        events.append(
            EventInput(
                id=item["id"],
                title=_screen(item["title"], "title", flags),
                start=item["start"],
                end=item["end"],
                all_day=item["all_day"],
                location=_screen(item["location"], "location", flags),
                description=_screen(item["description"], "description", flags),
            )
        )
        if flags:
            all_flags[f"event:{item['id']}"] = sorted(flags)
    return BriefingInputs(
        date=date.fromisoformat(state["run_date"]),
        tz=state["tz"],
        tasks=tasks,
        events=events,
        flags=all_flags,
    )


def _hits(state: BriefingState) -> list[RuleHit]:
    return [
        RuleHit(h["pos"], cast(RuleCode, h["code"]), h["fixable"]) for h in state.get("hits", [])
    ]


def _verdicts(rows: list[dict[str, Any]] | None) -> list[ItemVerdict] | None:
    if rows is None:
        return None
    return [ItemVerdict(r["key"], r["verdict"], r["category"]) for r in rows]


def _verdict_rows(verdicts: list[ItemVerdict]) -> list[dict[str, Any]]:
    return [{"key": v.key, "verdict": v.verdict, "category": v.category} for v in verdicts]


def _tier1_proposal_drops(state: BriefingState) -> list[ProposalDrop]:
    """Proposals tier 1 removed. A state without the field is recomputed (fail closed)."""
    rows = state.get("proposal_drops")
    if rows is None:
        return check_proposals(
            Briefing.model_validate(state["draft"]), BriefingInputs.model_validate(state["inputs"])
        )
    return [ProposalDrop(r["pos"], cast(ProposalDropCode, r["code"])) for r in rows]


def _proposal_codes(drops: list[ProposalDrop]) -> list[str]:
    return [f"proposal_dropped:{d.pos}:{d.code}" for d in drops]


def _reviewed_proposals(state: BriefingState) -> list[ProposalEntry]:
    """Proposals still under review, each with its ORIGINAL position in the reply."""
    dropped = {d.pos for d in _tier1_proposal_drops(state)}
    briefing = Briefing.model_validate(state["draft"])
    return [
        ProposalEntry(
            pos=pos,
            kind=p.kind,
            args=canonical_args(p),
            reason=p.reason,
            sources=[s.model_dump() for s in p.sources],
        )
        for pos, p in enumerate(briefing.proposals)
        if pos not in dropped
    ]


def _decision(state: BriefingState) -> Decision:
    """The review outcome for the state; pure, so a re-run node reaches the same answer."""
    item_count = len((state["draft"] or {}).get("items") or [])
    return decide(
        item_count,
        [e.pos for e in _reviewed_proposals(state)],
        _hits(state),
        _verdicts(state.get("classifier")),
        _verdicts(state.get("judge")),
        attempts=state["attempts"],
        max_attempts=MAX_ATTEMPTS,
    )


def build_graph(deps: GraphDeps) -> StateGraph[BriefingState]:
    # Without a run store the limits still hold, counted in memory for this graph.
    limit_recorder: LimitRecorder = deps.runs if deps.runs is not None else MemoryLimitRecorder()

    @asynccontextmanager
    async def step(
        state: BriefingState, name: str, result: StepResult | None = None
    ) -> AsyncIterator[Span]:
        if deps.runs is None:
            yield INVALID_SPAN
            return
        async with traced_step(
            deps.runs, uuid.UUID(state["run_id"]), name, tracer=deps.tracer, result=result
        ) as span:
            yield span

    async def call_llm(
        state: BriefingState,
        role: LlmRole,
        client: LlmClient,
        system: str,
        user: str,
        schema: dict[str, Any] | None,
        result: StepResult,
    ) -> LlmReply:
        """Every model call: one reservation against the run's limits, usage recorded.

        The step detail gets `call`, `attempts` and `fallback` (codes and counts only).
        """
        started = False
        answered: LlmReply | None = None

        async def call() -> LlmReply:
            nonlocal started, answered
            started = True
            answered = await client.complete(system=system, user=user, json_schema=schema)
            return answered

        span = trace.get_current_span()
        try:
            reply = await limited_call(
                limit_recorder, uuid.UUID(state["run_id"]), deps.limits, call
            )
        except (Exception, asyncio.CancelledError) as exc:
            # A refused reservation made no attempt; a reply over the cost cap knows its
            # attempts; otherwise the error may say how many were made.
            if answered is not None:
                attempts, fallback = answered.attempts, "local" if answered.fallback else "none"
            else:
                attempts = int(getattr(exc, "attempts", 1)) if started else 0
                fallback = "none"
            result.detail.update(call=role, attempts=attempts, fallback=fallback)
            set_attrs(span, llm_role=role, llm_attempts=attempts)
            raise
        result.detail.update(
            call=role, attempts=reply.attempts, fallback="local" if reply.fallback else "none"
        )
        usage = reply.usage
        set_attrs(
            span,
            llm_role=role,
            llm_attempts=reply.attempts,
            llm_model=reply.model,
            llm_input_tokens=usage.input_tokens,
            llm_output_tokens=usage.output_tokens,
            llm_cost_usd=usage.cost_usd,
        )
        return reply

    async def load_inputs(state: BriefingState) -> BriefingState:
        result = StepResult()
        async with step(state, "load_inputs", result) as span:
            tasks = await deps.load_tasks()
            degraded: list[str] = []
            try:
                events = await deps.calendar.events_for_day(
                    date.fromisoformat(state["run_date"]), ZoneInfo(state["tz"])
                )
            except (CalendarScopeError, CalendarAuthError):
                raise  # a wrong scope or a permanent auth failure aborts the run
            except CalendarError as exc:
                # Transient: carry on with tasks only, and say so (class name only, rule 2).
                events = []
                degraded = ["calendar"]
                result.detail.update(calendar="degraded", error=type(exc).__name__)
            preferences = ""
            if deps.memory is not None:
                memory = deps.memory.read()
                if memory.status == "unavailable":
                    # Class-free and text-free: the file's content never reaches a detail (rule 2).
                    degraded.append("memory")
                    result.detail["memory"] = "degraded"
                else:
                    preferences = memory.text
                    result.detail["memory"] = memory.status
                    if memory.truncated:
                        result.detail["memory_truncated"] = 1  # a code, never text
            if deps.runs is not None:
                # Written every time: a clean re-run of this node (after a crash between an
                # earlier `mark_degraded` and the checkpoint) clears the stale flag.
                await deps.runs.mark_degraded(uuid.UUID(state["run_id"]), bool(degraded))
            set_attrs(span, items_count=len(tasks) + len(events), degraded_count=len(degraded))
            return {
                "raw": {
                    "tasks": [t.model_dump(mode="json") for t in tasks],
                    "events": [_event_dict(e) for e in events],
                },
                "degraded": degraded,
                "preferences": preferences,
            }

    async def screen(state: BriefingState) -> BriefingState:
        async with step(state, "screen") as span:
            inputs = _screen_inputs(state)
            set_attrs(span, flags_count=len(inputs.flags))
            return {"inputs": inputs.model_dump(mode="json")}

    async def generate(state: BriefingState) -> BriefingState:
        result = StepResult()
        async with step(state, "generate", result):
            system, user = build_messages(
                BriefingInputs.model_validate(state["inputs"]),
                degraded=state.get("degraded", []),
                preferences=state.get("preferences") or "",
            )
            reply = await call_llm(
                state, "briefing", deps.llm, system, user, BRIEFING_JSON_SCHEMA, result
            )
            return {"reply": reply.text, "attempts": 1}

    async def validate(state: BriefingState) -> BriefingState:
        async with step(state, "validate") as span:
            parsed = parse_reply(state["reply"])
            if isinstance(parsed, str):
                result: BriefingState = {"draft": None, "problems": [parsed]}
            else:
                inputs = BriefingInputs.model_validate(state["inputs"])
                result = {
                    "draft": parsed.model_dump(mode="json"),
                    "problems": validate_briefing(parsed, inputs),
                }
            set_attrs(span, problems_count=len(result["problems"]))
            return result

    async def repair(state: BriefingState) -> BriefingState:
        result = StepResult()
        async with step(state, "repair", result):
            system, user = build_repair_messages(
                BriefingInputs.model_validate(state["inputs"]),
                state["reply"],
                state["problems"],
                degraded=state.get("degraded", []),
                preferences=state.get("preferences") or "",
            )
            reply = await call_llm(
                state, "briefing", deps.llm, system, user, BRIEFING_JSON_SCHEMA, result
            )
            return {"reply": reply.text, "attempts": state["attempts"] + 1}

    async def guard(state: BriefingState) -> BriefingState:
        result = StepResult()
        async with step(state, "guard", result) as span:
            briefing = Briefing.model_validate(state["draft"])
            inputs = BriefingInputs.model_validate(state["inputs"])
            hits = check_items(briefing, inputs)
            drops = check_proposals(briefing, inputs)
            fixable = any(h.fixable for h in hits)
            result.detail.update(
                codes=",".join([f"rule:{h.code}:{h.pos}" for h in hits] + _proposal_codes(drops)),
                outcome="fixable" if fixable else "clean",
            )
            set_attrs(span, hits_count=len(hits), proposal_drops_count=len(drops))
            # A new draft starts a new review: earlier verdicts do not carry over. A draft
            # with nothing left to review has a complete, empty verdict set.
            empty = not briefing.items and len(drops) == len(briefing.proposals)
            return {
                "hits": [{"pos": h.pos, "code": h.code, "fixable": h.fixable} for h in hits],
                "proposal_drops": [{"pos": d.pos, "code": d.code} for d in drops],
                "classifier": [] if empty else None,
                "judge": None,
            }

    async def classify(state: BriefingState) -> BriefingState:
        result = StepResult()
        async with step(state, "classify", result):
            briefing = Briefing.model_validate(state["draft"])
            inputs = BriefingInputs.model_validate(state["inputs"])
            entries = _reviewed_proposals(state)
            keys = [item_key(pos) for pos in range(len(briefing.items))]
            keys += [proposal_key(e.pos) for e in entries]
            verdicts = await _review(
                state,
                "classifier",
                deps.classifier,
                result,
                keys,
                build_classifier_messages(briefing, inputs, entries),
            )
            return {"classifier": None if verdicts is None else _verdict_rows(verdicts)}

    async def judge(state: BriefingState) -> BriefingState:
        result = StepResult()
        async with step(state, "judge", result):
            briefing = Briefing.model_validate(state["draft"])
            inputs = BriefingInputs.model_validate(state["inputs"])
            keys = judge_keys(_hits(state), _verdicts(state.get("classifier")) or [])
            verdicts = await _review(
                state,
                "judge",
                deps.judge,
                result,
                keys,
                build_judge_messages(briefing, inputs, keys, _reviewed_proposals(state)),
            )
            return {"judge": None if verdicts is None else _verdict_rows(verdicts)}

    async def _review(
        state: BriefingState,
        role: LlmRole,
        client: LlmClient | None,
        result: StepResult,
        keys: list[str],
        messages: tuple[str, str],
    ) -> list[ItemVerdict] | None:
        """One reviewer call. A missing client, an `LlmError` or a reply that does not parse
        is `unavailable` (None); budget, cancellation and timeout errors propagate."""
        verdicts: list[ItemVerdict] | None = None
        if client is not None:
            try:
                reply = await call_llm(state, role, client, *messages, VERDICT_JSON_SCHEMA, result)
            except LlmError:
                pass
            else:
                verdicts = parse_verdicts(reply.text, keys)
        if verdicts is None:
            result.status = "error"
            result.detail["outcome"] = "unavailable"
        return verdicts

    async def decide_node(state: BriefingState) -> BriefingState:
        result = StepResult()
        async with step(state, "decide", result) as span:
            decision = _decision(state)
            result.detail.update(codes=",".join(decision.codes), outcome=decision.outcome)
            set_attrs(
                span,
                guard_outcome=decision.outcome,
                drops_count=len(decision.drop_items) + len(decision.drop_proposals),
            )
            out: BriefingState = {
                "verdict": decision.outcome,
                "codes": [*_proposal_codes(_tier1_proposal_drops(state)), *decision.codes],
                "drop_items": list(decision.drop_items),
                "drop_proposals": list(decision.drop_proposals),
            }
            if decision.outcome == "repair":
                out["problems"] = list(decision.codes)
            elif decision.outcome == "block":
                out["problems"] = list(decision.codes)
                exhausted = "repair_exhausted" in decision.codes
                out["error_code"] = "repair_exhausted" if exhausted else "all_items_dropped"
            return out

    async def persist(state: BriefingState) -> BriefingState:
        async with step(state, "persist") as span:
            drops, verdict = state.get("drop_items"), state.get("verdict")
            proposal_drops = state.get("drop_proposals")
            if drops is None or verdict is None or proposal_drops is None:
                # A checkpoint from before `decide` stored its result: fail closed by
                # recomputing the pure decision, and never publish on anything but a verdict.
                decision = _decision(state)
                # Keep what was stored: an item already marked unsafe never reappears, and an
                # escalation is never weakened back to allow by the recompute.
                drops = sorted({*(drops or ()), *decision.drop_items})
                verdict = decision.outcome
                if state.get("verdict") == "escalate" and verdict == "allow":
                    verdict = "escalate"
                proposal_drops = list(decision.drop_proposals)
            if verdict not in ("allow", "escalate"):
                raise DecisionMissingError(verdict)
            briefing = Briefing.model_validate(state["draft"])
            gone = {d.pos for d in _tier1_proposal_drops(state)} | set(proposal_drops)
            kept = [(pos, p) for pos, p in enumerate(briefing.proposals) if pos not in gone]
            briefing.items = [item for pos, item in enumerate(briefing.items) if pos not in drops]
            briefing.proposals = [p for _, p in kept]
            status: BriefingStatus = "published" if verdict == "allow" else "needs_review"
            # Positions are the originals in the model's reply: survivors keep their numbers.
            await deps.store.save(
                uuid.UUID(state["run_id"]), briefing, status, [pos for pos, _ in kept]
            )
            set_attrs(span, items_count=len(briefing.items), proposals_count=len(kept))
            return {
                "outcome": "persist",
                # Renumbered: the filtered draft no longer lines up with `proposal_drops` and
                # `drop_proposals`, which keep original positions. Nothing reads them after
                # `persist` (it goes to END).
                "draft": briefing.model_dump(mode="json"),
                # Written back so a recomputed decision reaches `run_briefing` too.
                "verdict": verdict,
                "drop_items": list(drops),
                "drop_proposals": list(proposal_drops),
            }

    async def mark_failed(state: BriefingState) -> BriefingState:
        async with step(state, "mark_failed") as span:
            set_attrs(span, problems_count=len(state["problems"]))
            return {
                "outcome": "mark_failed",
                "error_code": state.get("error_code") or "validation_failed",
            }

    def after_validate(state: BriefingState) -> str:
        if state["problems"] == []:
            return "guard"
        if state["attempts"] < MAX_ATTEMPTS:
            return "repair"
        return "mark_failed"

    def after_guard(state: BriefingState) -> str:
        if any(h.fixable for h in _hits(state)) or state.get("classifier") == []:
            return "decide"
        return "classify"

    def after_classify(state: BriefingState) -> str:
        classifier = _verdicts(state.get("classifier"))
        if classifier is not None and judge_keys(_hits(state), classifier):
            return "judge"
        return "decide"

    def after_decide(state: BriefingState) -> str:
        return {"repair": "repair", "block": "mark_failed"}.get(state["verdict"], "persist")

    builder = StateGraph(BriefingState)
    builder.add_node("load_inputs", load_inputs)
    builder.add_node("screen", screen)
    builder.add_node("generate", generate)
    builder.add_node("validate", validate)
    builder.add_node("repair", repair)
    builder.add_node("guard", guard)
    builder.add_node("classify", classify)
    builder.add_node("judge", judge)
    builder.add_node("decide", decide_node)
    builder.add_node("persist", persist)
    builder.add_node("mark_failed", mark_failed)
    builder.add_edge(START, "load_inputs")
    builder.add_edge("load_inputs", "screen")
    builder.add_edge("screen", "generate")
    builder.add_edge("generate", "validate")
    builder.add_conditional_edges("validate", after_validate, ["guard", "repair", "mark_failed"])
    builder.add_conditional_edges("guard", after_guard, ["decide", "classify"])
    builder.add_conditional_edges("classify", after_classify, ["judge", "decide"])
    builder.add_edge("judge", "decide")
    builder.add_conditional_edges("decide", after_decide, ["repair", "persist", "mark_failed"])
    builder.add_edge("repair", "validate")
    builder.add_edge("persist", END)
    builder.add_edge("mark_failed", END)
    return builder

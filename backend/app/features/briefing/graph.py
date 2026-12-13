"""The briefing agent as a LangGraph state graph (spec 010).

State holds JSON-safe plain data only: never the deps, clients, tokens or secrets
(standing rule 12). Spans and step records carry ids, counts and codes (standing rule 2).
"""

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal, Protocol, TypedDict
from zoneinfo import ZoneInfo

from langgraph.graph import END, START, StateGraph
from opentelemetry.trace import INVALID_SPAN, Span, Tracer

from backend.app.features.briefing.prompt import build_messages, build_repair_messages
from backend.app.features.briefing.schema import (
    BRIEFING_JSON_SCHEMA,
    Briefing,
    BriefingInputs,
    EventInput,
    TaskInput,
)
from backend.app.features.briefing.store import BriefingStore
from backend.app.features.briefing.validate import parse_reply, validate_briefing
from backend.app.features.calendar.source import CalendarEvent, CalendarSource
from backend.app.features.llm.client import LlmClient, LlmReply, LlmUsage
from backend.app.features.runs.tracing import StepRecorder, set_attrs, traced_step
from backend.app.features.screening.screen import LIMITS, screen_text
from backend.app.features.tasks.schemas import TaskOut

MAX_ATTEMPTS = 3  # 1 generate + 2 repairs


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


class RunRecorder(StepRecorder, Protocol):
    """The parts of `RunStore` the agent uses."""

    async def create_run(self, run_date: date, prompt_version: str) -> uuid.UUID: ...

    async def add_usage(self, run_id: uuid.UUID, usage: LlmUsage, model: str) -> None: ...

    async def finish_run(
        self,
        run_id: uuid.UUID,
        status: Literal["succeeded", "failed"],
        verdict: Literal["allow", "block"] | None,
        error_code: str | None,
    ) -> None: ...

    async def run_exists(self, run_id: uuid.UUID) -> bool: ...

    async def run_ids_before(self, cutoff: date, *, since: date) -> list[uuid.UUID]: ...


@dataclass
class GraphDeps:
    load_tasks: Callable[[], Awaitable[list[TaskInput]]]
    calendar: CalendarSource
    llm: LlmClient
    store: BriefingStore
    runs: RunRecorder | None
    tracer: Tracer | None = None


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


def build_graph(deps: GraphDeps) -> StateGraph[BriefingState]:
    @asynccontextmanager
    async def step(state: BriefingState, name: str) -> AsyncIterator[Span]:
        if deps.runs is None:
            yield INVALID_SPAN
            return
        async with traced_step(
            deps.runs, uuid.UUID(state["run_id"]), name, tracer=deps.tracer
        ) as span:
            yield span

    async def record_usage(state: BriefingState, span: Span, reply: LlmReply) -> None:
        usage = reply.usage
        set_attrs(
            span,
            llm_model=reply.model,
            llm_input_tokens=usage.input_tokens,
            llm_output_tokens=usage.output_tokens,
            llm_cost_usd=usage.cost_usd,
        )
        if deps.runs is not None:
            await deps.runs.add_usage(uuid.UUID(state["run_id"]), usage, reply.model)

    async def load_inputs(state: BriefingState) -> BriefingState:
        async with step(state, "load_inputs") as span:
            tasks = await deps.load_tasks()
            events = await deps.calendar.events_for_day(
                date.fromisoformat(state["run_date"]), ZoneInfo(state["tz"])
            )
            set_attrs(span, items_count=len(tasks) + len(events))
            return {
                "raw": {
                    "tasks": [t.model_dump(mode="json") for t in tasks],
                    "events": [_event_dict(e) for e in events],
                }
            }

    async def screen(state: BriefingState) -> BriefingState:
        async with step(state, "screen") as span:
            inputs = _screen_inputs(state)
            set_attrs(span, flags_count=len(inputs.flags))
            return {"inputs": inputs.model_dump(mode="json")}

    async def generate(state: BriefingState) -> BriefingState:
        async with step(state, "generate") as span:
            system, user = build_messages(BriefingInputs.model_validate(state["inputs"]))
            reply = await deps.llm.complete(
                system=system, user=user, json_schema=BRIEFING_JSON_SCHEMA
            )
            await record_usage(state, span, reply)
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
        async with step(state, "repair") as span:
            system, user = build_repair_messages(
                BriefingInputs.model_validate(state["inputs"]),
                state["reply"],
                state["problems"],
            )
            reply = await deps.llm.complete(
                system=system, user=user, json_schema=BRIEFING_JSON_SCHEMA
            )
            await record_usage(state, span, reply)
            return {"reply": reply.text, "attempts": state["attempts"] + 1}

    async def persist(state: BriefingState) -> BriefingState:
        async with step(state, "persist") as span:
            briefing = Briefing.model_validate(state["draft"])
            await deps.store.save(uuid.UUID(state["run_id"]), briefing)
            set_attrs(span, items_count=len(briefing.items))
            return {"outcome": "persist"}

    async def mark_failed(state: BriefingState) -> BriefingState:
        async with step(state, "mark_failed") as span:
            set_attrs(span, problems_count=len(state["problems"]))
            return {"outcome": "mark_failed"}

    def after_validate(state: BriefingState) -> str:
        if state["problems"] == []:
            return "persist"
        if state["attempts"] < MAX_ATTEMPTS:
            return "repair"
        return "mark_failed"

    builder = StateGraph(BriefingState)
    builder.add_node("load_inputs", load_inputs)
    builder.add_node("screen", screen)
    builder.add_node("generate", generate)
    builder.add_node("validate", validate)
    builder.add_node("repair", repair)
    builder.add_node("persist", persist)
    builder.add_node("mark_failed", mark_failed)
    builder.add_edge(START, "load_inputs")
    builder.add_edge("load_inputs", "screen")
    builder.add_edge("screen", "generate")
    builder.add_edge("generate", "validate")
    builder.add_conditional_edges("validate", after_validate, ["persist", "repair", "mark_failed"])
    builder.add_edge("repair", "validate")
    builder.add_edge("persist", END)
    builder.add_edge("mark_failed", END)
    return builder

"""Shared fakes for the briefing graph and service tests (invented data only)."""

import json
import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from opentelemetry.trace import Tracer

from backend.app.features.briefing.graph import GraphDeps
from backend.app.features.briefing.schema import TaskInput
from backend.app.features.briefing.store import MemoryBriefingStore
from backend.app.features.calendar.fixture import FixtureCalendarSource
from backend.app.features.calendar.source import CalendarEvent, CalendarSource
from backend.app.features.llm.client import LlmClient, LlmUsage
from backend.app.features.llm.fake import FakeLlm
from backend.app.features.runs.limits import TERMINAL_ERROR_CODES, ReserveResult, RunLimits
from backend.app.features.runs.repo import RunState

RUN_DATE = date(2026, 12, 14)  # GMT in December: London == UTC
TZ = "Europe/London"


def standup(description: str | None = None) -> CalendarEvent:
    return CalendarEvent(
        id="e1",
        title="Standup",
        start=datetime(2026, 12, 14, 9, 30, tzinfo=UTC),
        end=datetime(2026, 12, 14, 10, 0, tzinfo=UTC),
        all_day=False,
        location=None,
        description=description,
    )


def calendar(description: str | None = None) -> FixtureCalendarSource:
    return FixtureCalendarSource([standup(description)])


def reply(task_id: str = "t1", event_id: str = "e1", day: date = RUN_DATE) -> str:
    return json.dumps(
        {
            "date": day.isoformat(),
            "items": [
                {
                    "text": "Standup at 09:30",
                    "label": "observed",
                    "sources": [{"kind": "event", "id": event_id}],
                    "priority": 1,
                },
                {
                    "text": "Finish the report",
                    "label": "observed",
                    "sources": [{"kind": "task", "id": task_id}],
                    "priority": 2,
                },
            ],
        }
    )


GOOD_REPLY = reply()
TASK_ONLY_REPLY = json.dumps(
    {
        "date": RUN_DATE.isoformat(),
        "items": [
            {
                "text": "Finish the report",
                "label": "observed",
                "sources": [{"kind": "task", "id": "t1"}],
                "priority": 1,
            }
        ],
    }
)
UNKNOWN_SOURCE_REPLY = reply(task_id="t9")


def _verdict_rows(keys: Sequence[str], verdicts: Sequence[str], category: str) -> list[Any]:
    return [
        {"key": key, "verdict": verdict, "category": "none" if verdict == "ok" else category}
        for key, verdict in zip(keys, verdicts, strict=True)
    ]


def classifier_reply(*verdicts: str, category: str = "none", proposals: Sequence[str] = ()) -> str:
    """A classifier reply: one verdict per item (`item:0`...), then per proposal."""
    keys = [f"item:{i}" for i in range(len(verdicts))]
    keys += [f"proposal:{i}" for i in range(len(proposals))]
    rows = _verdict_rows(keys, [*verdicts, *proposals], category)
    return json.dumps({"verdicts": rows})


def judge_reply(pairs: dict[str, str]) -> str:
    """A judge reply for keys like `item:0`."""
    rows = _verdict_rows(list(pairs), list(pairs.values()), "other")
    return json.dumps({"verdicts": rows})


class _Default:
    """Marks a `make_deps` argument that was not given (None means unavailable)."""


DEFAULT = _Default()


class TaskLoader:
    """Counts calls so resume tests can prove `load_inputs` ran once."""

    def __init__(self, notes: str = "") -> None:
        self.calls = 0
        self._notes = notes

    async def __call__(self) -> list[TaskInput]:
        self.calls += 1
        return [
            TaskInput(id="t1", title="Write report", notes=self._notes, due_date=None, priority=2)
        ]


class FakeRuns:
    """In-memory stand-in for `RunStore`; like it, rejects unknown run ids."""

    def __init__(self, run_dates: dict[uuid.UUID, date] | None = None) -> None:
        self.run_dates: dict[uuid.UUID, date] = dict(run_dates or {})
        self.finished: dict[uuid.UUID, tuple[str, str | None, str | None]] = {}
        self.finish_calls: list[tuple[str, str | None, str | None]] = []
        self.steps: list[tuple[uuid.UUID, str, str, dict[str, int | str | float]]] = []
        self.usage: list[tuple[uuid.UUID, LlmUsage, str]] = []
        self.llm_calls: dict[uuid.UUID, int] = {}
        self.cost: dict[uuid.UUID, Decimal] = {}
        self.degraded: list[uuid.UUID] = []  # one entry per `mark_degraded(id, True)`
        self.degraded_flag: dict[uuid.UUID, bool] = {}
        self.reopened: list[uuid.UUID] = []

    def _require(self, run_id: uuid.UUID) -> None:
        if run_id not in self.run_dates:
            raise LookupError(f"unknown run {run_id}")

    async def run_exists(self, run_id: uuid.UUID) -> bool:
        return run_id in self.run_dates

    async def create_run(self, run_date: date, prompt_version: str) -> uuid.UUID:
        run_id = uuid.uuid4()
        self.run_dates[run_id] = run_date
        return run_id

    async def record_step(
        self,
        run_id: uuid.UUID,
        name: str,
        status: Any,
        started_at: datetime,
        finished_at: datetime,
        detail: dict[str, int | str | float],
    ) -> None:
        self._require(run_id)
        self.steps.append((run_id, name, status, detail))

    async def reserve_llm_call(
        self, run_id: uuid.UUID, max_calls: int, max_cost: Decimal
    ) -> ReserveResult:
        self._require(run_id)
        calls = self.llm_calls.get(run_id, 0)
        if calls >= max_calls:
            return "budget_calls"
        if self.cost.get(run_id, Decimal("0")) >= max_cost:
            return "budget_cost"
        self.llm_calls[run_id] = calls + 1
        return "ok"

    async def add_usage(self, run_id: uuid.UUID, usage: LlmUsage, model: str) -> Decimal:
        self._require(run_id)
        self.usage.append((run_id, usage, model))
        self.cost[run_id] = self.cost.get(run_id, Decimal("0")) + usage.cost_usd
        return self.cost[run_id]

    async def run_state(self, run_id: uuid.UUID) -> RunState | None:
        if run_id not in self.run_dates:
            return None
        status, _, error_code = self.finished.get(run_id, ("in_progress", None, None))
        return RunState(status, error_code)

    async def finish_run(
        self,
        run_id: uuid.UUID,
        status: Any,
        verdict: Any,
        error_code: str | None,
    ) -> None:
        self._require(run_id)
        self.finished[run_id] = (status, verdict, error_code)
        self.finish_calls.append((status, verdict, error_code))

    async def run_ids_before(self, cutoff: date) -> list[uuid.UUID]:
        return [run_id for run_id, day in self.run_dates.items() if day < cutoff]

    async def mark_degraded(self, run_id: uuid.UUID, degraded: bool = True) -> None:
        self._require(run_id)
        self.degraded_flag[run_id] = degraded
        if degraded:
            self.degraded.append(run_id)

    async def reopen_run(self, run_id: uuid.UUID) -> bool:
        status, _, error_code = self.finished.get(run_id, ("in_progress", None, None))
        if status != "failed" or error_code in TERMINAL_ERROR_CODES:
            return False
        self.finished[run_id] = ("in_progress", None, None)
        self.reopened.append(run_id)
        return True


class FailingFinishRuns(FakeRuns):
    """`finish_run` always fails, as if the database went away mid-run."""

    async def finish_run(
        self,
        run_id: uuid.UUID,
        status: Any,
        verdict: Any,
        error_code: str | None,
    ) -> None:
        raise RuntimeError("db down: SECRET-MARKER")


def make_deps(
    llm: LlmClient,
    *,
    store: MemoryBriefingStore | None = None,
    runs: FakeRuns | None = None,
    load_tasks: TaskLoader | None = None,
    source: CalendarSource | None = None,
    tracer: Tracer | None = None,
    limits: RunLimits | None = None,
    classifier: LlmClient | None | _Default = DEFAULT,
    judge: LlmClient | None = None,
) -> GraphDeps:
    return GraphDeps(
        load_tasks=load_tasks or TaskLoader(),
        calendar=source or calendar(),
        llm=llm,
        store=store or MemoryBriefingStore(),
        runs=runs,
        tracer=tracer,
        limits=limits or RunLimits(),
        classifier=(
            FakeLlm([classifier_reply("ok", "ok")])
            if isinstance(classifier, _Default)
            else classifier
        ),
        judge=judge,
    )


class FailingCalendar:
    """A calendar source that always raises the given error."""

    def __init__(self, error: Exception) -> None:
        self.error = error
        self.calls = 0

    async def events_for_day(self, day: date, tz: ZoneInfo) -> list[CalendarEvent]:
        self.calls += 1
        raise self.error


class TokenCalendar:
    """Looks like `GoogleCalendarSource`: holds an access token in the tool layer."""

    def __init__(self) -> None:
        self.access_token = "ya29.secret"  # noqa: S105 - fake token
        self._inner = calendar()

    async def events_for_day(self, day: date, tz: ZoneInfo) -> list[CalendarEvent]:
        return await self._inner.events_for_day(day, tz)

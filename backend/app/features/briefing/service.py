"""Run the briefing graph with a checkpointer, record the outcome, prune old checkpoints."""

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Literal

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from opentelemetry.trace import Status, StatusCode

from backend.app.features.briefing.graph import (
    BriefingState,
    GraphDeps,
    RunRecorder,
    build_graph,
)
from backend.app.features.briefing.prompt import PROMPT_VERSION
from backend.app.features.calendar.source import CalendarAuthError
from backend.app.features.config.settings import Settings
from backend.app.features.db.session import libpq_url, with_connect_timeout
from backend.app.features.runs.limits import TERMINAL_ERROR_CODES, BudgetExceededError
from backend.app.features.runs.tracing import RUN_DEADLINE, app_span, set_attrs

# Checkpoints hold raw task and event text; they are deleted after two weeks. Every
# expired run is pruned, however long ago (fail closed): `adelete_thread` is a no-op for a
# thread already deleted, and one user makes ~250 runs a year.
CHECKPOINT_RETENTION_DAYS = 14

logger = logging.getLogger(__name__)


@dataclass
class RunResult:
    run_id: uuid.UUID
    status: Literal["succeeded", "failed"]
    items: int
    problems: list[str]
    error_code: str | None = None
    degraded: list[str] = field(default_factory=list)
    verdict: str | None = None  # allow | escalate | block


async def prune_checkpoints(
    checkpointer: BaseCheckpointSaver[str], run_ids: list[uuid.UUID]
) -> None:
    for run_id in run_ids:
        await checkpointer.adelete_thread(str(run_id))


@asynccontextmanager
async def postgres_checkpointer(settings: Settings) -> AsyncIterator[AsyncPostgresSaver]:
    async with AsyncPostgresSaver.from_conn_string(
        libpq_url(with_connect_timeout(settings.database_url))
    ) as saver:
        await saver.setup()
        yield saver


def error_code_for(exc: BaseException) -> str:
    """A run's error code: a budget code, `calendar_auth`, else the class name (exception
    text can carry task or event text, so it is never used)."""
    if isinstance(exc, BudgetExceededError):
        return exc.code
    if isinstance(exc, CalendarAuthError):
        return "calendar_auth"
    return type(exc).__name__


async def _finish_failed(runs: RunRecorder, run_id: uuid.UUID, error_code: str) -> None:
    """Record a failed run; a failure to record never replaces the original outcome."""
    try:
        await runs.finish_run(run_id, "failed", None, error_code)
    except Exception as record_error:
        logger.warning("could not record failed run: %s", type(record_error).__name__)


def _thread(run_id: uuid.UUID) -> RunnableConfig:
    return {"configurable": {"thread_id": str(run_id)}}


async def run_briefing(
    deps: GraphDeps,
    checkpointer: BaseCheckpointSaver[str],
    *,
    run_date: date | None = None,
    tz: str | None = None,
    resume_run_id: uuid.UUID | None = None,
) -> RunResult:
    """Start a new run for `run_date` in `tz`, or resume `resume_run_id`.

    A new run needs `run_date` and `tz`. On resume both are optional and ignored: the
    checkpoint already holds them. Resuming an id with no run record returns a failed
    result with error code `unknown_run` without touching the graph or the run store;
    resuming a run that failed on a budget (terminal) returns its code the same way.
    Resuming a run still `in_progress` (its process died mid-step) first records the next
    pending node as an `unknown` step (`reason=interrupted`): it may have had effects.
    Resuming a failed, resumable run first reopens it (`in_progress`, code cleared).

    The graph gets `deps.limits.timeout_s` of wall-clock time per invocation; past it the
    run is cancelled and recorded as failed with `run_timeout` (resumable). A run
    cancelled from outside is recorded as failed (`CancelledError`) and the cancellation
    re-raised. `finish_run` is called once per invocation that runs the graph.
    """
    runs = deps.runs
    if runs is None:
        raise ValueError("run_briefing needs a run store")
    graph = build_graph(deps).compile(checkpointer=checkpointer)
    with app_span("briefing.run", tracer=deps.tracer) as span:
        payload: BriefingState | None
        if resume_run_id is not None:
            run_state = await runs.run_state(resume_run_id)
            if run_state is None:
                span.set_status(Status(StatusCode.ERROR))
                return RunResult(resume_run_id, "failed", 0, [], "unknown_run")
            if run_state.error_code in TERMINAL_ERROR_CODES:
                span.set_status(Status(StatusCode.ERROR))
                return RunResult(resume_run_id, "failed", 0, [], run_state.error_code)
            run_id = resume_run_id
            payload = None
            if run_state.status == "in_progress":
                pending = (await graph.aget_state(_thread(run_id))).next
                if pending:
                    now = datetime.now(UTC)
                    await runs.record_step(
                        run_id, pending[0], "unknown", now, now, {"reason": "interrupted"}
                    )
            elif run_state.status == "failed":
                # Back to in_progress, so a crash during this invocation is detected above
                # on the next resume.
                await runs.reopen_run(run_id)
        else:
            if run_date is None or tz is None:
                raise ValueError("a new run needs run_date and tz")
            cutoff = run_date - timedelta(days=CHECKPOINT_RETENTION_DAYS)
            await prune_checkpoints(checkpointer, await runs.run_ids_before(cutoff))
            run_id = await runs.create_run(run_date, PROMPT_VERSION)
            payload = {
                "run_id": str(run_id),
                "run_date": run_date.isoformat(),
                "tz": tz,
                "attempts": 0,
                "problems": [],
            }
        set_attrs(span, run_id=str(run_id))
        config = _thread(run_id)
        # The wall clock restarts on every invocation; the call and cost counters do not.
        timeout_s = deps.limits.timeout_s
        deadline_token = RUN_DEADLINE.set(time.monotonic() + timeout_s)
        timer = asyncio.timeout(timeout_s)
        try:
            async with timer:
                state = await graph.ainvoke(payload, config)
        except TimeoutError as exc:
            span.set_status(Status(StatusCode.ERROR))
            error_code = "run_timeout" if timer.expired() else error_code_for(exc)
            await _finish_failed(runs, run_id, error_code)
            return RunResult(run_id, "failed", 0, [], error_code)
        except asyncio.CancelledError:
            # Cancelled from outside: `asyncio.timeout` turns its own cancel into TimeoutError.
            span.set_status(Status(StatusCode.ERROR))
            await _finish_failed(runs, run_id, "CancelledError")
            raise
        except Exception as exc:
            # The timer decides, however the cancellation surfaced (a layer may wrap it).
            span.set_status(Status(StatusCode.ERROR))
            error_code = "run_timeout" if timer.expired() else error_code_for(exc)
            await _finish_failed(runs, run_id, error_code)
            return RunResult(run_id, "failed", 0, [], error_code)
        finally:
            RUN_DEADLINE.reset(deadline_token)
        problems = list(state.get("problems") or [])
        degraded = list(state.get("degraded") or [])
        set_attrs(span, problems_count=len(problems), degraded_count=len(degraded))
        if state.get("outcome") == "persist":
            items = len((state.get("draft") or {}).get("items") or [])
            set_attrs(span, items_count=items)
            verdict: Literal["allow", "escalate"] = (
                "escalate" if state.get("verdict") == "escalate" else "allow"
            )
            await runs.finish_run(run_id, "succeeded", verdict, None)
            return RunResult(
                run_id, "succeeded", items, problems, degraded=degraded, verdict=verdict
            )
        span.set_status(Status(StatusCode.ERROR))
        error_code = state.get("error_code") or "validation_failed"
        await runs.finish_run(run_id, "failed", "block", error_code)
        return RunResult(run_id, "failed", 0, problems, error_code, degraded, "block")

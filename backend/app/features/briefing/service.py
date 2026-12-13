"""Run the briefing graph with a checkpointer, record the outcome, prune old checkpoints."""

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, timedelta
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
from backend.app.features.config.settings import Settings
from backend.app.features.db.session import libpq_url
from backend.app.features.runs.tracing import app_span, set_attrs

# Checkpoints hold raw task and event text; they are deleted after two weeks.
CHECKPOINT_RETENTION_DAYS = 14
# Each new run prunes only runs that expired within the last week: constant work, and a
# week's window tolerates missed days.
PRUNE_WINDOW_DAYS = 7

logger = logging.getLogger(__name__)


@dataclass
class RunResult:
    run_id: uuid.UUID
    status: Literal["succeeded", "failed"]
    items: int
    problems: list[str]
    error_code: str | None = None


async def prune_checkpoints(
    checkpointer: BaseCheckpointSaver[str], run_ids: list[uuid.UUID]
) -> None:
    for run_id in run_ids:
        await checkpointer.adelete_thread(str(run_id))


@asynccontextmanager
async def postgres_checkpointer(settings: Settings) -> AsyncIterator[AsyncPostgresSaver]:
    async with AsyncPostgresSaver.from_conn_string(libpq_url(settings.database_url)) as saver:
        await saver.setup()
        yield saver


async def _finish_failed(runs: RunRecorder, run_id: uuid.UUID, error_code: str) -> None:
    """Record a failed run; a failure to record never replaces the original outcome."""
    try:
        await runs.finish_run(run_id, "failed", None, error_code)
    except Exception as record_error:
        logger.warning("could not record failed run: %s", type(record_error).__name__)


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
    result with error code `unknown_run` without touching the graph or the run store.
    A cancelled run is recorded as failed (`CancelledError`) and the cancellation re-raised.
    """
    runs = deps.runs
    if runs is None:
        raise ValueError("run_briefing needs a run store")
    graph = build_graph(deps).compile(checkpointer=checkpointer)
    with app_span("briefing.run", tracer=deps.tracer) as span:
        payload: BriefingState | None
        if resume_run_id is not None:
            if not await runs.run_exists(resume_run_id):
                span.set_status(Status(StatusCode.ERROR))
                return RunResult(resume_run_id, "failed", 0, [], "unknown_run")
            run_id = resume_run_id
            payload = None
        else:
            if run_date is None or tz is None:
                raise ValueError("a new run needs run_date and tz")
            cutoff = run_date - timedelta(days=CHECKPOINT_RETENTION_DAYS)
            since = cutoff - timedelta(days=PRUNE_WINDOW_DAYS)
            await prune_checkpoints(checkpointer, await runs.run_ids_before(cutoff, since=since))
            run_id = await runs.create_run(run_date, PROMPT_VERSION)
            payload = {
                "run_id": str(run_id),
                "run_date": run_date.isoformat(),
                "tz": tz,
                "attempts": 0,
                "problems": [],
            }
        set_attrs(span, run_id=str(run_id))
        config: RunnableConfig = {"configurable": {"thread_id": str(run_id)}}
        try:
            state = await graph.ainvoke(payload, config)
        except asyncio.CancelledError:
            span.set_status(Status(StatusCode.ERROR))
            await _finish_failed(runs, run_id, "CancelledError")
            raise
        except Exception as exc:
            # The class name only: exception text can carry task or event text.
            span.set_status(Status(StatusCode.ERROR))
            error_code = type(exc).__name__
            await _finish_failed(runs, run_id, error_code)
            return RunResult(run_id, "failed", 0, [], error_code)
        problems = list(state.get("problems") or [])
        set_attrs(span, problems_count=len(problems))
        if state.get("outcome") == "persist":
            items = len((state.get("draft") or {}).get("items") or [])
            set_attrs(span, items_count=items)
            await runs.finish_run(run_id, "succeeded", "allow", None)
            return RunResult(run_id, "succeeded", items, problems)
        span.set_status(Status(StatusCode.ERROR))
        await runs.finish_run(run_id, "failed", "block", "validation_failed")
        return RunResult(run_id, "failed", 0, problems, "validation_failed")

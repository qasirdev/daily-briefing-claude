"""Allow-listed OpenTelemetry spans around briefing steps (spec 009).

Span attributes carry ids, counts and codes only (standing rule 2).
"""

import asyncio
import logging
import os
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal, Protocol

from opentelemetry import trace
from opentelemetry.trace import Span, Status, StatusCode, Tracer

ALLOWED_ATTRIBUTE_KEYS = frozenset(
    {
        "run.id",
        "step.name",
        "llm.model",
        "llm.input_tokens",
        "llm.output_tokens",
        "llm.cost_usd",
        "items.count",
        "problems.count",
        "flags.count",
        "hits.count",
        "llm.role",
        "llm.calls",
        "llm.attempts",
        "guard.outcome",
        "drops.count",
        "degraded.count",
        "proposals.count",
    }
)

StepStatus = Literal["ok", "error", "timeout", "unknown"]
StepDetail = dict[str, int | str | float]

# The run's wall-clock deadline as a `time.monotonic()` value; None outside a run.
RUN_DEADLINE: ContextVar[float | None] = ContextVar("RUN_DEADLINE", default=None)


@dataclass
class StepResult:
    """What a step records on exit; the step body may set both (codes and counts only)."""

    status: StepStatus = "ok"
    detail: StepDetail = field(default_factory=dict)


_KWARG_TO_KEY = {key.replace(".", "_"): key for key in ALLOWED_ATTRIBUTE_KEYS}
logger = logging.getLogger(__name__)


class StepRecorder(Protocol):
    async def record_step(
        self,
        run_id: uuid.UUID,
        name: str,
        status: StepStatus,
        started_at: datetime,
        finished_at: datetime,
        detail: dict[str, int | str | float],
    ) -> None: ...


def set_attrs(span: Span, **attrs: str | int | float | bool | Decimal) -> None:
    """Set allow-listed attributes; `llm_model` maps to `llm.model`. Others are dropped."""
    for name, value in attrs.items():
        key = _KWARG_TO_KEY.get(name)
        if key is None:
            continue
        span.set_attribute(key, float(value) if isinstance(value, Decimal) else value)


@contextmanager
def app_span(name: str, *, tracer: Tracer | None = None) -> Iterator[Span]:
    """Open a span that never records exception text (standing rule 2).

    The SDK would put "<Class>: <message>" in the status description and an exception
    event; exception text can hold event or task text, so on failure the status is set to
    ERROR by hand, without a description, and the exception is re-raised.
    """
    active = tracer or trace.get_tracer("daily_briefing")
    with active.start_as_current_span(
        name, record_exception=False, set_status_on_exception=False
    ) as span:
        try:
            yield span
        except (Exception, asyncio.CancelledError):
            span.set_status(Status(StatusCode.ERROR))
            raise


def _deadline_passed() -> bool:
    deadline = RUN_DEADLINE.get()
    return deadline is not None and time.monotonic() >= deadline


def _failure(exc: BaseException) -> tuple[StepStatus, str]:
    """The step status and error code for an exception (class name only, rule 2)."""
    if isinstance(exc, asyncio.CancelledError | TimeoutError) and _deadline_passed():
        return "timeout", "run_timeout"
    if getattr(exc, "timeout", False) is True:
        return "timeout", type(exc).__name__
    return "error", type(exc).__name__


@asynccontextmanager
async def traced_step(
    recorder: StepRecorder,
    run_id: uuid.UUID,
    name: str,
    *,
    tracer: Tracer | None = None,
    result: StepResult | None = None,
) -> AsyncIterator[Span]:
    """Span plus step record; `result` carries the status and detail the body chose.

    On an exception the step is `timeout` when the run deadline passed (`run_timeout`) or
    the exception says `timeout=True`, else `error`; the detail gains the error code.
    """
    outcome = result if result is not None else StepResult()
    started_at = datetime.now(UTC)
    with app_span(f"briefing.{name}", tracer=tracer) as span:
        set_attrs(span, run_id=str(run_id), step_name=name)
        try:
            yield span
        except (Exception, asyncio.CancelledError) as exc:
            status, error = _failure(exc)
            try:
                await recorder.record_step(
                    run_id,
                    name,
                    status,
                    started_at,
                    datetime.now(UTC),
                    {**outcome.detail, "error": error},
                )
            except Exception as record_error:
                logger.warning("could not record failed step: %s", type(record_error).__name__)
            raise
        await recorder.record_step(
            run_id, name, outcome.status, started_at, datetime.now(UTC), dict(outcome.detail)
        )


def disable_third_party_tracing() -> None:
    """Switch off LangSmith upload for this process (standing rules 2 and 12).

    LangSmith ships with LangChain/LangGraph and would send every graph state, which holds
    raw task and event text, if tracing were enabled in the shell.
    """
    os.environ["LANGSMITH_TRACING"] = "false"
    os.environ["LANGSMITH_TRACING_V2"] = "false"  # LangSmith reads this one first
    os.environ["LANGCHAIN_TRACING_V2"] = "false"
    for key in ("LANGSMITH_API_KEY", "LANGCHAIN_API_KEY"):
        os.environ.pop(key, None)

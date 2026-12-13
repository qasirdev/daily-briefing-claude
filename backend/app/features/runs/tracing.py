"""Allow-listed OpenTelemetry spans around briefing steps (spec 009).

Span attributes carry ids, counts and codes only (standing rule 2).
"""

import asyncio
import logging
import os
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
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
    }
)


_KWARG_TO_KEY = {key.replace(".", "_"): key for key in ALLOWED_ATTRIBUTE_KEYS}
logger = logging.getLogger(__name__)


class StepRecorder(Protocol):
    async def record_step(
        self,
        run_id: uuid.UUID,
        name: str,
        status: Literal["ok", "error"],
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


@asynccontextmanager
async def traced_step(
    recorder: StepRecorder,
    run_id: uuid.UUID,
    name: str,
    *,
    tracer: Tracer | None = None,
) -> AsyncIterator[Span]:
    started_at = datetime.now(UTC)
    with app_span(f"briefing.{name}", tracer=tracer) as span:
        set_attrs(span, run_id=str(run_id), step_name=name)
        try:
            yield span
        except (Exception, asyncio.CancelledError) as exc:
            try:
                await recorder.record_step(
                    run_id,
                    name,
                    "error",
                    started_at,
                    datetime.now(UTC),
                    {"error": type(exc).__name__},
                )
            except Exception as record_error:
                logger.warning("could not record failed step: %s", type(record_error).__name__)
            raise
        await recorder.record_step(run_id, name, "ok", started_at, datetime.now(UTC), {})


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

"""Allow-listed OpenTelemetry spans around briefing steps (spec 009).

Span attributes carry ids, counts and codes only (standing rule 2).
"""

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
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
        key = name.replace("_", ".")
        if key not in ALLOWED_ATTRIBUTE_KEYS:
            continue
        span.set_attribute(key, float(value) if isinstance(value, Decimal) else value)


@asynccontextmanager
async def traced_step(
    recorder: StepRecorder,
    run_id: uuid.UUID,
    name: str,
    *,
    tracer: Tracer | None = None,
) -> AsyncIterator[Span]:
    active = tracer or trace.get_tracer("daily_briefing")
    started_at = datetime.now(UTC)
    with active.start_as_current_span(f"briefing.{name}", record_exception=False) as span:
        set_attrs(span, run_id=str(run_id), step_name=name)
        try:
            yield span
        except Exception as exc:
            span.set_status(Status(StatusCode.ERROR))
            await recorder.record_step(
                run_id, name, "error", started_at, datetime.now(UTC), {"error": type(exc).__name__}
            )
            raise
        await recorder.record_step(run_id, name, "ok", started_at, datetime.now(UTC), {})

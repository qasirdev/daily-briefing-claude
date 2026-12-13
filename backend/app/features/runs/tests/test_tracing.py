"""Acceptance checks for specs/009-runs.md (tracing, no database)."""

import uuid
from datetime import datetime
from typing import Any

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode, Tracer

from backend.app.features.runs.tracing import set_attrs, traced_step


class FakeRecorder:
    def __init__(self) -> None:
        self.steps: list[dict[str, Any]] = []

    async def record_step(
        self,
        run_id: uuid.UUID,
        name: str,
        status: str,
        started_at: datetime,
        finished_at: datetime,
        detail: dict[str, int | str | float],
    ) -> None:
        self.steps.append(
            {
                "run_id": run_id,
                "name": name,
                "status": status,
                "started_at": started_at,
                "finished_at": finished_at,
                "detail": detail,
            }
        )


def _tracer() -> tuple[Tracer, InMemorySpanExporter]:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return provider.get_tracer("test"), exporter


async def test_span_and_step_recorded() -> None:
    tracer, exporter = _tracer()
    recorder = FakeRecorder()
    run_id = uuid.uuid4()
    async with traced_step(recorder, run_id, "fetch", tracer=tracer):
        pass
    (span,) = exporter.get_finished_spans()
    assert span.name == "briefing.fetch"
    assert span.attributes is not None
    assert span.attributes["run.id"] == str(run_id)
    assert span.attributes["step.name"] == "fetch"
    (step,) = recorder.steps
    assert step["run_id"] == run_id
    assert step["name"] == "fetch"
    assert step["status"] == "ok"
    assert step["finished_at"] >= step["started_at"]


async def test_error_marks_step_error_and_reraises() -> None:
    tracer, exporter = _tracer()
    recorder = FakeRecorder()
    with pytest.raises(ValueError, match="boom"):
        async with traced_step(recorder, uuid.uuid4(), "draft", tracer=tracer):
            raise ValueError("boom")
    (step,) = recorder.steps
    assert step["status"] == "error"
    assert step["detail"] == {"error": "ValueError"}
    (span,) = exporter.get_finished_spans()
    assert span.status.status_code == StatusCode.ERROR


async def test_disallowed_attributes_dropped() -> None:
    tracer, exporter = _tracer()
    async with traced_step(FakeRecorder(), uuid.uuid4(), "draft", tracer=tracer) as span:
        set_attrs(span, title="x", llm_model="m", items_count=3)
    (finished,) = exporter.get_finished_spans()
    attrs = dict(finished.attributes or {})
    assert "title" not in attrs
    assert "x" not in attrs.values()
    assert attrs["llm.model"] == "m"
    assert attrs["items.count"] == 3

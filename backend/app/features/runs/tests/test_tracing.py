"""Acceptance checks for specs/009-runs.md (tracing, no database)."""

import asyncio
import time
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode, Tracer

from backend.app.features.llm.client import LlmError
from backend.app.features.runs.tracing import (
    ALLOWED_ATTRIBUTE_KEYS,
    RUN_DEADLINE,
    StepResult,
    app_span,
    disable_third_party_tracing,
    set_attrs,
    traced_step,
)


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


async def test_all_allowed_attributes_set() -> None:
    tracer, exporter = _tracer()
    async with traced_step(FakeRecorder(), uuid.uuid4(), "draft", tracer=tracer) as span:
        set_attrs(
            span,
            run_id="r",
            step_name="s",
            llm_model="m",
            llm_input_tokens=1,
            llm_output_tokens=2,
            llm_cost_usd=Decimal("0.5"),
            items_count=3,
            problems_count=4,
            flags_count=5,
            hits_count=0,
            llm_role="briefing",
            llm_calls=1,
            llm_attempts=2,
            guard_outcome="allow",
            drops_count=0,
            degraded_count=0,
            proposals_count=0,
        )
    (finished,) = exporter.get_finished_spans()
    attrs = dict(finished.attributes or {})
    for key in ALLOWED_ATTRIBUTE_KEYS:
        assert key in attrs
    assert attrs["llm.input_tokens"] == 1
    assert attrs["llm.output_tokens"] == 2
    assert attrs["llm.cost_usd"] == 0.5
    assert attrs["flags.count"] == 5


class FailingRecorder:
    async def record_step(
        self,
        run_id: uuid.UUID,
        name: str,
        status: str,
        started_at: datetime,
        finished_at: datetime,
        detail: dict[str, int | str | float],
    ) -> None:
        raise RuntimeError("db down")


async def test_record_failure_does_not_mask_original_error() -> None:
    tracer, _ = _tracer()
    with pytest.raises(ValueError, match="boom"):
        async with traced_step(FailingRecorder(), uuid.uuid4(), "draft", tracer=tracer):
            raise ValueError("boom")


async def test_cancellation_recorded_as_error_and_reraised() -> None:
    tracer, _ = _tracer()
    recorder = FakeRecorder()
    with pytest.raises(asyncio.CancelledError):
        async with traced_step(recorder, uuid.uuid4(), "draft", tracer=tracer):
            raise asyncio.CancelledError
    assert recorder.steps[0]["status"] == "error"
    assert recorder.steps[0]["detail"] == {"error": "CancelledError"}


async def test_exception_message_not_on_span() -> None:
    tracer, exporter = _tracer()
    marker = "SECRET-MARKER"
    with pytest.raises(ValueError):
        with tracer.start_as_current_span(
            "parent", record_exception=False, set_status_on_exception=False
        ):
            async with traced_step(FakeRecorder(), uuid.uuid4(), "draft", tracer=tracer):
                raise ValueError(marker)
    spans = exporter.get_finished_spans()
    assert {s.name for s in spans} == {"parent", "briefing.draft"}
    for span in spans:
        assert marker not in (span.status.description or "")
        for event in span.events:
            assert marker not in repr(dict(event.attributes or {}))
        assert marker not in repr(dict(span.attributes or {}))
    child = next(s for s in spans if s.name == "briefing.draft")
    assert child.status.status_code == StatusCode.ERROR


async def test_step_timeout_when_run_deadline_passed() -> None:
    tracer, _ = _tracer()
    recorder = FakeRecorder()
    token = RUN_DEADLINE.set(time.monotonic() - 1)
    try:
        with pytest.raises(asyncio.CancelledError):
            async with traced_step(recorder, uuid.uuid4(), "generate", tracer=tracer):
                raise asyncio.CancelledError
    finally:
        RUN_DEADLINE.reset(token)
    (step,) = recorder.steps
    assert step["status"] == "timeout"
    assert step["detail"] == {"error": "run_timeout"}


async def test_cancel_before_deadline_is_error() -> None:
    tracer, _ = _tracer()
    recorder = FakeRecorder()
    token = RUN_DEADLINE.set(time.monotonic() + 60)
    try:
        with pytest.raises(asyncio.CancelledError):
            async with traced_step(recorder, uuid.uuid4(), "generate", tracer=tracer):
                raise asyncio.CancelledError
    finally:
        RUN_DEADLINE.reset(token)
    assert recorder.steps[0]["status"] == "error"
    assert recorder.steps[0]["detail"] == {"error": "CancelledError"}


async def test_llm_timeout_recorded_as_timeout() -> None:
    tracer, _ = _tracer()
    recorder = FakeRecorder()
    result = StepResult(detail={"call": "briefing", "attempts": 3, "fallback": "none"})
    with pytest.raises(LlmError):
        async with traced_step(recorder, uuid.uuid4(), "generate", tracer=tracer, result=result):
            raise LlmError("APITimeoutError", timeout=True, attempts=3)
    (step,) = recorder.steps
    assert step["status"] == "timeout"
    assert step["detail"] == {
        "call": "briefing",
        "attempts": 3,
        "fallback": "none",
        "error": "LlmError",
    }


async def test_step_result_status_and_detail_recorded() -> None:
    tracer, _ = _tracer()
    recorder = FakeRecorder()
    result = StepResult()
    async with traced_step(recorder, uuid.uuid4(), "classify", tracer=tracer, result=result):
        result.status = "error"
        result.detail["outcome"] = "unavailable"
    (step,) = recorder.steps
    assert step["status"] == "error"
    assert step["detail"] == {"outcome": "unavailable"}


def test_app_span_marks_error_without_text() -> None:
    tracer, exporter = _tracer()
    with pytest.raises(RuntimeError):
        with app_span("briefing.run", tracer=tracer):
            raise RuntimeError("SECRET-MARKER")
    (span,) = exporter.get_finished_spans()
    assert span.name == "briefing.run"
    assert span.status.status_code == StatusCode.ERROR
    assert span.status.description is None
    assert span.events == ()


def test_disable_third_party_tracing_forces_langsmith_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os

    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGSMITH_TRACING_V2", "true")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "true")
    monkeypatch.setenv("LANGSMITH_API_KEY", "ls-secret")
    monkeypatch.setenv("LANGCHAIN_API_KEY", "ls-secret")
    disable_third_party_tracing()
    assert os.environ["LANGSMITH_TRACING"] == "false"
    assert os.environ["LANGSMITH_TRACING_V2"] == "false"
    assert os.environ["LANGCHAIN_TRACING_V2"] == "false"
    assert "LANGSMITH_API_KEY" not in os.environ
    assert "LANGCHAIN_API_KEY" not in os.environ

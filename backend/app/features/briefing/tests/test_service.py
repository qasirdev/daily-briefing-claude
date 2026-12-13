"""Acceptance checks for the briefing service in specs/010-briefing.md."""

import os
import uuid
from datetime import timedelta

import pytest
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from backend.app.features.briefing.graph import BriefingState, RunRecorder, build_graph
from backend.app.features.briefing.service import (
    CHECKPOINT_RETENTION_DAYS,
    postgres_checkpointer,
    run_briefing,
)
from backend.app.features.briefing.store import MemoryBriefingStore
from backend.app.features.briefing.tests.fakes import (
    GOOD_REPLY,
    RUN_DATE,
    TZ,
    UNKNOWN_SOURCE_REPLY,
    FakeRuns,
    TaskLoader,
    make_deps,
)
from backend.app.features.config.settings import Settings
from backend.app.features.llm.client import LlmError
from backend.app.features.llm.fake import FakeLlm
from backend.app.features.runs.repo import RunStore

# RunStore must satisfy the graph's recorder protocol (checked by mypy).
_RUN_STORE_IS_RECORDER: type[RunRecorder] = RunStore


def _config(run_id: uuid.UUID) -> RunnableConfig:
    return {"configurable": {"thread_id": str(run_id)}}


async def test_failed_run_recorded_with_error_code() -> None:
    runs = FakeRuns()
    deps = make_deps(FakeLlm([LlmError("RateLimitError (HTTP 429)")]), runs=runs)
    result = await run_briefing(deps, InMemorySaver(), run_date=RUN_DATE, tz=TZ)
    assert result.status == "failed"
    assert result.items == 0
    assert runs.finished[result.run_id] == ("failed", None, "LlmError")


async def test_success_records_verdict_allow() -> None:
    runs = FakeRuns()
    store = MemoryBriefingStore()
    deps = make_deps(FakeLlm([GOOD_REPLY]), runs=runs, store=store)
    result = await run_briefing(deps, InMemorySaver(), run_date=RUN_DATE, tz=TZ)
    assert result.status == "succeeded"
    assert result.items == 2
    assert result.problems == []
    assert runs.finished[result.run_id] == ("succeeded", "allow", None)
    assert store.saved[RUN_DATE][0] == result.run_id


async def test_validation_failure_records_block() -> None:
    runs = FakeRuns()
    deps = make_deps(FakeLlm([UNKNOWN_SOURCE_REPLY] * 3), runs=runs)
    result = await run_briefing(deps, InMemorySaver(), run_date=RUN_DATE, tz=TZ)
    assert result.status == "failed"
    assert any(p.startswith("unknown_source:") for p in result.problems)
    assert runs.finished[result.run_id] == ("failed", "block", "validation_failed")


async def test_run_records_steps_and_usage() -> None:
    runs = FakeRuns()
    deps = make_deps(FakeLlm([GOOD_REPLY]), runs=runs)
    result = await run_briefing(deps, InMemorySaver(), run_date=RUN_DATE, tz=TZ)
    names = [(name, status) for run_id, name, status, _ in runs.steps if run_id == result.run_id]
    assert names == [
        ("load_inputs", "ok"),
        ("screen", "ok"),
        ("generate", "ok"),
        ("validate", "ok"),
        ("persist", "ok"),
    ]
    assert [(run_id, model) for run_id, _, model in runs.usage] == [(result.run_id, "fake/model")]


async def test_resume_after_failure_finishes_run() -> None:
    saver = InMemorySaver()
    runs = FakeRuns()
    loader = TaskLoader()
    store = MemoryBriefingStore()
    first = await run_briefing(
        make_deps(
            FakeLlm([LlmError("APITimeoutError")]), runs=runs, load_tasks=loader, store=store
        ),
        saver,
        run_date=RUN_DATE,
        tz=TZ,
    )
    assert first.status == "failed"
    resumed = await run_briefing(
        make_deps(FakeLlm([GOOD_REPLY]), runs=runs, load_tasks=loader, store=store),
        saver,
        run_date=RUN_DATE,
        tz=TZ,
        resume_run_id=first.run_id,
    )
    assert resumed.run_id == first.run_id
    assert resumed.status == "succeeded"
    assert runs.finished[first.run_id] == ("succeeded", "allow", None)
    assert loader.calls == 1
    assert len(runs.run_dates) == 1


async def test_resume_without_checkpoint_fails() -> None:
    runs = FakeRuns()
    missing = uuid.uuid4()
    result = await run_briefing(
        make_deps(FakeLlm([]), runs=runs),
        InMemorySaver(),
        run_date=RUN_DATE,
        tz=TZ,
        resume_run_id=missing,
    )
    assert result.status == "failed"
    assert runs.finished[missing] == ("failed", None, "EmptyInputError")


async def test_old_checkpoints_pruned() -> None:
    assert CHECKPOINT_RETENTION_DAYS == 14
    old_id, recent_id = uuid.uuid4(), uuid.uuid4()
    runs = FakeRuns(
        {old_id: RUN_DATE - timedelta(days=15), recent_id: RUN_DATE - timedelta(days=1)}
    )
    saver = InMemorySaver()
    for run_id in (old_id, recent_id):
        graph = build_graph(make_deps(FakeLlm([GOOD_REPLY]))).compile(checkpointer=saver)
        state: BriefingState = {"run_id": str(run_id), "run_date": RUN_DATE.isoformat(), "tz": TZ}
        await graph.ainvoke(state, _config(run_id))
        assert await saver.aget_tuple(_config(run_id)) is not None

    result = await run_briefing(
        make_deps(FakeLlm([GOOD_REPLY]), runs=runs), saver, run_date=RUN_DATE, tz=TZ
    )
    assert result.status == "succeeded"
    assert await saver.aget_tuple(_config(old_id)) is None
    assert await saver.aget_tuple(_config(recent_id)) is not None
    assert await saver.aget_tuple(_config(result.run_id)) is not None


async def test_run_span_has_no_exception_text() -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    deps = make_deps(
        FakeLlm([RuntimeError("SECRET-MARKER")]),
        runs=FakeRuns(),
        tracer=provider.get_tracer("test"),
    )
    result = await run_briefing(deps, InMemorySaver(), run_date=RUN_DATE, tz=TZ)
    assert result.status == "failed"
    spans = exporter.get_finished_spans()
    assert {s.name for s in spans} >= {"briefing.run", "briefing.generate"}
    for span in spans:
        assert "SECRET-MARKER" not in str(span.status.description)
        assert "SECRET-MARKER" not in repr(dict(span.attributes or {}))
        for event in span.events:
            assert "SECRET-MARKER" not in event.name
            assert "SECRET-MARKER" not in repr(dict(event.attributes or {}))
    run_span = next(s for s in spans if s.name == "briefing.run")
    assert run_span.status.description is None


@pytest.mark.db
async def test_postgres_checkpointer_setup() -> None:
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set")
    settings = Settings(_env_file=None, database_url=url)  # type: ignore[call-arg]
    async with postgres_checkpointer(settings) as saver:
        assert await saver.aget_tuple(_config(uuid.uuid4())) is None

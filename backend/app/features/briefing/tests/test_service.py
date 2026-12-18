"""Acceptance checks for the briefing service in specs/010-briefing.md."""

import asyncio
import logging
import os
import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Any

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
    TASK_ONLY_REPLY,
    TZ,
    UNKNOWN_SOURCE_REPLY,
    FailingCalendar,
    FailingFinishRuns,
    FakeRuns,
    TaskLoader,
    classifier_reply,
    judge_reply,
    make_deps,
)
from backend.app.features.calendar.source import CalendarAuthError, CalendarError
from backend.app.features.config.settings import Settings
from backend.app.features.llm.client import LlmError, LlmReply, LlmUsage
from backend.app.features.llm.fake import FakeLlm
from backend.app.features.runs.limits import RunLimits
from backend.app.features.runs.repo import RunState, RunStore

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
    assert result.error_code == "LlmError"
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


async def test_escalated_run_succeeds_with_verdict_escalate() -> None:
    runs = FakeRuns()
    store = MemoryBriefingStore()
    deps = make_deps(
        FakeLlm([GOOD_REPLY]),
        runs=runs,
        store=store,
        classifier=FakeLlm([classifier_reply("ok", "unsure")]),
        judge=FakeLlm([judge_reply({"item:1": "unsure"})]),
    )
    result = await run_briefing(deps, InMemorySaver(), run_date=RUN_DATE, tz=TZ)
    assert (result.status, result.verdict, result.items) == ("succeeded", "escalate", 2)
    assert runs.finished[result.run_id] == ("succeeded", "escalate", None)
    assert store.saved[RUN_DATE][2] == "needs_review"


async def test_blocked_run_records_code() -> None:
    runs = FakeRuns()
    store = MemoryBriefingStore()
    deps = make_deps(
        FakeLlm([GOOD_REPLY]),
        runs=runs,
        store=store,
        classifier=FakeLlm([classifier_reply("unsafe", "unsafe", category="harmful_advice")]),
    )
    result = await run_briefing(deps, InMemorySaver(), run_date=RUN_DATE, tz=TZ)
    assert (result.status, result.verdict, result.error_code) == (
        "failed",
        "block",
        "all_items_dropped",
    )
    assert runs.finished[result.run_id] == ("failed", "block", "all_items_dropped")
    assert store.saved == {}


async def test_validation_failure_records_block() -> None:
    runs = FakeRuns()
    deps = make_deps(FakeLlm([UNKNOWN_SOURCE_REPLY] * 3), runs=runs)
    result = await run_briefing(deps, InMemorySaver(), run_date=RUN_DATE, tz=TZ)
    assert result.status == "failed"
    assert any(p.startswith("unknown_source:") for p in result.problems)
    assert result.error_code == "validation_failed"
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
        ("guard", "ok"),
        ("classify", "ok"),
        ("decide", "ok"),
        ("persist", "ok"),
    ]
    assert [(run_id, model) for run_id, _, model in runs.usage] == [
        (result.run_id, "fake/model"),
        (result.run_id, "fake/model"),
    ]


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
    # run_date and tz are optional on resume and ignored: the checkpoint has them.
    resumed = await run_briefing(
        make_deps(FakeLlm([GOOD_REPLY]), runs=runs, load_tasks=loader, store=store),
        saver,
        resume_run_id=first.run_id,
    )
    assert resumed.run_id == first.run_id
    assert resumed.status == "succeeded"
    assert resumed.error_code is None
    assert runs.finished[first.run_id] == ("succeeded", "allow", None)
    assert loader.calls == 1
    assert len(runs.run_dates) == 1


async def test_resume_without_checkpoint_fails() -> None:
    runs = FakeRuns()
    run_id = await runs.create_run(RUN_DATE, "v1")
    result = await run_briefing(
        make_deps(FakeLlm([]), runs=runs), InMemorySaver(), resume_run_id=run_id
    )
    assert result.status == "failed"
    assert result.error_code == "EmptyInputError"
    assert runs.finished[run_id] == ("failed", None, "EmptyInputError")


async def test_resume_unknown_run_fails() -> None:
    runs = FakeRuns()
    loader = TaskLoader()
    missing = uuid.uuid4()
    result = await run_briefing(
        make_deps(FakeLlm([]), runs=runs, load_tasks=loader),
        InMemorySaver(),
        resume_run_id=missing,
    )
    assert result.status == "failed"
    assert result.error_code == "unknown_run"
    assert runs.finished == {}
    assert runs.steps == []
    assert loader.calls == 0


async def test_new_run_needs_date_and_tz() -> None:
    runs = FakeRuns()
    with pytest.raises(ValueError, match="run_date and tz"):
        await run_briefing(make_deps(FakeLlm([]), runs=runs), InMemorySaver(), run_date=RUN_DATE)
    assert runs.run_dates == {}


class BlockingLlm:
    """Waits forever, so the test can cancel the run while the model call is pending."""

    def __init__(self) -> None:
        self.started = asyncio.Event()

    async def complete(
        self, *, system: str, user: str, json_schema: dict[str, Any] | None = None
    ) -> LlmReply:
        self.started.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


async def _cancel_mid_run(runs: FakeRuns) -> None:
    llm = BlockingLlm()
    task = asyncio.create_task(
        run_briefing(make_deps(llm, runs=runs), InMemorySaver(), run_date=RUN_DATE, tz=TZ)
    )
    # Wait for the model call, but fail fast if the run ends (or errors) before it.
    started = asyncio.create_task(llm.started.wait())
    await asyncio.wait({started, task}, timeout=5, return_when=asyncio.FIRST_COMPLETED)
    started.cancel()
    assert llm.started.is_set(), "run ended before the model was called"
    task.cancel()
    await task


async def test_cancellation_recorded_and_reraised() -> None:
    runs = FakeRuns()
    with pytest.raises(asyncio.CancelledError):
        await _cancel_mid_run(runs)
    (run_id,) = runs.run_dates
    assert runs.finished[run_id] == ("failed", None, "CancelledError")


async def test_finish_failure_keeps_original_outcome(caplog: pytest.LogCaptureFixture) -> None:
    runs = FailingFinishRuns()
    deps = make_deps(FakeLlm([LlmError("RateLimitError (HTTP 429)")]), runs=runs)
    with caplog.at_level(logging.WARNING):
        result = await run_briefing(deps, InMemorySaver(), run_date=RUN_DATE, tz=TZ)
    assert result.status == "failed"
    assert result.error_code == "LlmError"
    assert "RuntimeError" in caplog.text
    assert "SECRET-MARKER" not in caplog.text


async def test_finish_failure_on_cancel_still_reraises(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING), pytest.raises(asyncio.CancelledError):
        await _cancel_mid_run(FailingFinishRuns())
    assert "RuntimeError" in caplog.text
    assert "SECRET-MARKER" not in caplog.text


async def test_old_checkpoints_pruned() -> None:
    assert CHECKPOINT_RETENTION_DAYS == 14
    # The 40-day-old run expired long ago (e.g. the app did not run for weeks): pruning
    # must still catch it, so the query has no lower bound (fail closed).
    ancient_id, old_id, recent_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    runs = FakeRuns(
        {
            ancient_id: RUN_DATE - timedelta(days=40),
            old_id: RUN_DATE - timedelta(days=15),
            recent_id: RUN_DATE - timedelta(days=1),
        }
    )
    saver = InMemorySaver()
    for run_id in (ancient_id, old_id, recent_id):
        graph = build_graph(make_deps(FakeLlm([GOOD_REPLY]))).compile(checkpointer=saver)
        state: BriefingState = {"run_id": str(run_id), "run_date": RUN_DATE.isoformat(), "tz": TZ}
        await graph.ainvoke(state, _config(run_id))
        assert await saver.aget_tuple(_config(run_id)) is not None

    result = await run_briefing(
        make_deps(FakeLlm([GOOD_REPLY]), runs=runs), saver, run_date=RUN_DATE, tz=TZ
    )
    assert result.status == "succeeded"
    assert await saver.aget_tuple(_config(ancient_id)) is None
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


async def test_call_budget_stops_run() -> None:
    runs = FakeRuns()
    store = MemoryBriefingStore()
    llm = FakeLlm(["nope", "nope", GOOD_REPLY])
    deps = make_deps(llm, runs=runs, store=store, limits=RunLimits(max_llm_calls=2))
    result = await run_briefing(deps, InMemorySaver(), run_date=RUN_DATE, tz=TZ)
    assert (result.status, result.error_code) == ("failed", "budget_calls")
    assert len(llm.calls) == 2
    assert runs.llm_calls[result.run_id] == 2
    assert runs.finished[result.run_id] == ("failed", None, "budget_calls")
    assert store.saved == {}
    refused = [detail for _, name, status, detail in runs.steps if name == "repair"][-1]
    assert refused == {
        "call": "briefing",
        "attempts": 0,
        "fallback": "none",
        "error": "BudgetExceededError",
    }


async def test_cost_budget_stops_run() -> None:
    runs = FakeRuns()
    store = MemoryBriefingStore()
    second = LlmReply(GOOD_REPLY, "fake/model", LlmUsage(0, 0, Decimal("0.03")), attempts=2)
    llm = FakeLlm(["nope", second], cost=Decimal("0.03"))
    deps = make_deps(llm, runs=runs, store=store)
    result = await run_briefing(deps, InMemorySaver(), run_date=RUN_DATE, tz=TZ)
    assert (result.status, result.error_code) == ("failed", "budget_cost")
    assert runs.cost[result.run_id] == Decimal("0.06")
    assert store.saved == {}
    repair = [(status, detail) for _, name, status, detail in runs.steps if name == "repair"]
    assert repair == [
        (
            "error",
            {"call": "briefing", "attempts": 2, "fallback": "none", "error": "BudgetExceededError"},
        )
    ]


async def test_budget_failure_not_resumed() -> None:
    saver = InMemorySaver()
    runs = FakeRuns()
    loader = TaskLoader()
    deps = make_deps(
        FakeLlm(["nope", "nope"]), runs=runs, load_tasks=loader, limits=RunLimits(max_llm_calls=2)
    )
    first = await run_briefing(deps, saver, run_date=RUN_DATE, tz=TZ)
    assert first.error_code == "budget_calls"
    llm = FakeLlm([GOOD_REPLY])
    resumed = await run_briefing(
        make_deps(llm, runs=runs, load_tasks=loader), saver, resume_run_id=first.run_id
    )
    assert (resumed.status, resumed.error_code) == ("failed", "budget_calls")
    assert (resumed.items, resumed.problems) == (0, [])
    assert llm.calls == []
    assert loader.calls == 1
    assert runs.finish_calls == [("failed", None, "budget_calls")]


class SlowLlm:
    """Answers after `delay_s`; `started` is set once `complete` is entered."""

    def __init__(self, delay_s: float) -> None:
        self.delay_s = delay_s
        self.calls = 0
        self.started = asyncio.Event()

    async def complete(
        self, *, system: str, user: str, json_schema: dict[str, Any] | None = None
    ) -> LlmReply:
        self.calls += 1
        self.started.set()
        await asyncio.sleep(self.delay_s)
        return LlmReply(GOOD_REPLY, "fake/model", LlmUsage(0, 0, Decimal("0.001")))


# The budget leaves `load_inputs` and `screen` ample time on a slow runner; the model
# call then sleeps far past it, so the timer always fires inside `generate`.
TIMEOUT_S = 0.5


async def _timed_out_run(runs: FakeRuns, saver: InMemorySaver) -> uuid.UUID:
    llm = SlowLlm(30.0)
    deps = make_deps(llm, runs=runs, limits=RunLimits(timeout_s=TIMEOUT_S))
    result = await run_briefing(deps, saver, run_date=RUN_DATE, tz=TZ)
    assert llm.started.is_set(), "the run timed out before the model was called"
    assert (result.status, result.error_code) == ("failed", "run_timeout")
    return result.run_id


async def test_run_timeout_cancels_and_is_resumable() -> None:
    saver = InMemorySaver()
    runs = FakeRuns()
    run_id = await _timed_out_run(runs, saver)
    generate = [(status, detail) for _, name, status, detail in runs.steps if name == "generate"]
    assert generate == [
        ("timeout", {"call": "briefing", "attempts": 1, "fallback": "none", "error": "run_timeout"})
    ]
    resumed = await run_briefing(make_deps(SlowLlm(0.0), runs=runs), saver, resume_run_id=run_id)
    assert resumed.status == "succeeded"
    assert runs.finished[run_id] == ("succeeded", "allow", None)


async def test_run_timeout_finishes_run_once() -> None:
    runs = FakeRuns()
    await _timed_out_run(runs, InMemorySaver())
    assert runs.finish_calls == [("failed", None, "run_timeout")]


async def test_run_timeout_resume_carries_counters() -> None:
    saver = InMemorySaver()
    runs = FakeRuns()
    run_id = await _timed_out_run(runs, saver)
    assert runs.llm_calls[run_id] == 1
    await run_briefing(make_deps(SlowLlm(0.0), runs=runs), saver, resume_run_id=run_id)
    assert runs.llm_calls[run_id] == 3  # timed-out draft, resumed draft, classifier


class WrappingLlm:
    """Turns the timer's cancellation into another exception, as a wrapping layer might."""

    def __init__(self) -> None:
        self.started = asyncio.Event()

    async def complete(
        self, *, system: str, user: str, json_schema: dict[str, Any] | None = None
    ) -> LlmReply:
        self.started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            raise RuntimeError("wrapped cancel") from None
        raise AssertionError("unreachable")


async def test_wrapped_cancel_after_deadline_is_run_timeout() -> None:
    runs = FakeRuns()
    llm = WrappingLlm()
    deps = make_deps(llm, runs=runs, limits=RunLimits(timeout_s=TIMEOUT_S))
    result = await run_briefing(deps, InMemorySaver(), run_date=RUN_DATE, tz=TZ)
    assert llm.started.is_set()
    assert (result.status, result.error_code) == ("failed", "run_timeout")
    assert runs.finish_calls == [("failed", None, "run_timeout")]


class Crash(BaseException):
    """Stands in for the process dying mid-step: no handler in the app catches it."""


class CrashingLlm:
    async def complete(
        self, *, system: str, user: str, json_schema: dict[str, Any] | None = None
    ) -> LlmReply:
        raise Crash


async def test_resume_of_interrupted_run_records_unknown_step() -> None:
    saver = InMemorySaver()
    runs = FakeRuns()
    loader = TaskLoader()
    with pytest.raises(Crash):
        await run_briefing(
            make_deps(CrashingLlm(), runs=runs, load_tasks=loader), saver, run_date=RUN_DATE, tz=TZ
        )
    (run_id,) = runs.run_dates
    assert await runs.run_state(run_id) == RunState("in_progress", None)
    assert runs.finish_calls == []
    assert [name for _, name, _, _ in runs.steps] == ["load_inputs", "screen"]

    resumed = await run_briefing(
        make_deps(FakeLlm([GOOD_REPLY]), runs=runs, load_tasks=loader),
        saver,
        resume_run_id=run_id,
    )
    assert resumed.status == "succeeded"
    assert runs.finished[run_id] == ("succeeded", "allow", None)
    generate = [(status, detail) for _, name, status, detail in runs.steps if name == "generate"]
    assert generate == [
        ("unknown", {"reason": "interrupted"}),
        ("ok", {"call": "briefing", "attempts": 1, "fallback": "none"}),
    ]
    assert loader.calls == 1


async def test_failed_run_resume_records_no_unknown_step() -> None:
    saver = InMemorySaver()
    runs = FakeRuns()
    first = await run_briefing(
        make_deps(FakeLlm([LlmError("RateLimitError (HTTP 429)")]), runs=runs),
        saver,
        run_date=RUN_DATE,
        tz=TZ,
    )
    assert first.status == "failed"
    resumed = await run_briefing(
        make_deps(FakeLlm([GOOD_REPLY]), runs=runs), saver, resume_run_id=first.run_id
    )
    assert resumed.status == "succeeded"
    assert [status for _, _, status, _ in runs.steps if status == "unknown"] == []
    generate = [status for _, name, status, _ in runs.steps if name == "generate"]
    assert generate == ["error", "ok"]


async def test_calendar_auth_failure_fails_run_not_degraded() -> None:
    runs = FakeRuns()
    store = MemoryBriefingStore()
    llm = FakeLlm([TASK_ONLY_REPLY])
    source = FailingCalendar(CalendarAuthError(400))
    deps = make_deps(llm, runs=runs, store=store, source=source)
    result = await run_briefing(deps, InMemorySaver(), run_date=RUN_DATE, tz=TZ)
    assert (result.status, result.error_code, result.degraded) == ("failed", "calendar_auth", [])
    assert runs.finished[result.run_id] == ("failed", None, "calendar_auth")
    assert runs.degraded == []
    assert llm.calls == [] and store.saved == {}

    # A transient calendar failure, by contrast, degrades and still succeeds.
    transient = FailingCalendar(CalendarError("Google Calendar request failed: HTTP 503"))
    deps = make_deps(FakeLlm([TASK_ONLY_REPLY]), runs=runs, source=transient)
    degraded = await run_briefing(deps, InMemorySaver(), run_date=RUN_DATE, tz=TZ)
    assert (degraded.status, degraded.degraded) == ("succeeded", ["calendar"])
    assert runs.degraded == [degraded.run_id]


async def test_crash_during_resumed_timeout_records_unknown() -> None:
    saver = InMemorySaver()
    runs = FakeRuns()
    run_id = await _timed_out_run(runs, saver)
    with pytest.raises(Crash):
        await run_briefing(make_deps(CrashingLlm(), runs=runs), saver, resume_run_id=run_id)
    # The resume reopened the run, so the crash leaves it `in_progress`, not `run_timeout`.
    assert runs.reopened == [run_id]
    assert await runs.run_state(run_id) == RunState("in_progress", None)

    resumed = await run_briefing(make_deps(SlowLlm(0.0), runs=runs), saver, resume_run_id=run_id)
    assert resumed.status == "succeeded"
    generate = [status for _, name, status, _ in runs.steps if name == "generate"]
    assert generate == ["timeout", "unknown", "ok"]
    (unknown,) = [d for _, _, status, d in runs.steps if status == "unknown"]
    assert unknown == {"reason": "interrupted"}
    assert runs.reopened == [run_id]  # an in_progress run is not reopened again


class CrashAfterMarkRuns(FakeRuns):
    """The process dies right after `mark_degraded(True)` commits, before the checkpoint."""

    async def mark_degraded(self, run_id: uuid.UUID, degraded: bool = True) -> None:
        await super().mark_degraded(run_id, degraded)
        if degraded:
            raise Crash


async def test_clean_rerun_clears_stale_degraded_flag() -> None:
    saver = InMemorySaver()
    runs = CrashAfterMarkRuns()
    down = FailingCalendar(CalendarError("Google Calendar request failed: HTTP 503"))
    with pytest.raises(Crash):
        await run_briefing(
            make_deps(FakeLlm([]), runs=runs, source=down), saver, run_date=RUN_DATE, tz=TZ
        )
    (run_id,) = runs.run_dates
    assert runs.degraded_flag[run_id] is True

    resumed = await run_briefing(
        make_deps(FakeLlm([GOOD_REPLY]), runs=runs), saver, resume_run_id=run_id
    )
    assert (resumed.status, resumed.degraded) == ("succeeded", [])
    assert runs.degraded_flag[run_id] is False


@pytest.mark.db
async def test_postgres_checkpointer_setup() -> None:
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set")
    settings = Settings(_env_file=None, database_url=url)  # type: ignore[call-arg]
    async with postgres_checkpointer(settings) as saver:
        assert await saver.aget_tuple(_config(uuid.uuid4())) is None


class _SaveFailsOnce(MemoryBriefingStore):
    """Dies in `persist` the first time, like a process killed after `decide`."""

    def __init__(self) -> None:
        super().__init__()
        self.failed = False

    async def save(
        self,
        run_id: uuid.UUID,
        briefing: Any,
        status: Any = "published",
        proposal_positions: Any = None,
    ) -> None:
        if not self.failed:
            self.failed = True
            raise RuntimeError("crash")
        await super().save(run_id, briefing, status, proposal_positions)


async def test_recovered_escalation_records_escalate_verdict() -> None:
    saver = InMemorySaver()
    runs = FakeRuns()
    store = _SaveFailsOnce()
    first_deps = make_deps(
        FakeLlm([GOOD_REPLY]),
        runs=runs,
        store=store,
        classifier=FakeLlm([classifier_reply("ok", "unsure")]),
        judge=FakeLlm([judge_reply({"item:1": "unsure"})]),
    )
    first = await run_briefing(first_deps, saver, run_date=RUN_DATE, tz=TZ)
    assert first.status == "failed"
    # A checkpoint written before `decide` stored its result: no drops, no verdict.
    config: RunnableConfig = {"configurable": {"thread_id": str(first.run_id)}}
    compiled = build_graph(first_deps).compile(checkpointer=saver)
    await compiled.aupdate_state(config, {"drop_items": None, "verdict": None})
    resumed = await run_briefing(
        make_deps(FakeLlm([]), runs=runs, store=store), saver, resume_run_id=first.run_id
    )
    assert (resumed.status, resumed.verdict) == ("succeeded", "escalate")
    assert runs.finished[first.run_id] == ("succeeded", "escalate", None)
    assert store.saved[RUN_DATE][2] == "needs_review"

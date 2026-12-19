"""Acceptance checks for specs/009-runs.md (RunStore, needs Postgres)."""

import asyncio
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.features.llm.client import LlmUsage
from backend.app.features.runs.repo import RunState, RunStore

pytestmark = pytest.mark.db


async def test_usage_accumulates(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    store = RunStore(db_sessionmaker)
    run_id = await store.create_run(date(2026, 12, 14), "v1")
    await store.add_usage(run_id, LlmUsage(10, 5, Decimal("0.001")), "a")
    await store.add_usage(run_id, LlmUsage(20, 7, Decimal("0.002")), "b")
    await store.add_usage(run_id, LlmUsage(1, 1, Decimal("0")), "a")
    view = await store.get_run(run_id)
    assert view is not None
    assert view.input_tokens == 31
    assert view.output_tokens == 13
    assert view.cost_usd == Decimal("0.003")
    assert view.models == "a,b"
    assert view.prompt_version == "v1"
    assert view.status == "in_progress"


async def test_concurrent_usage_not_lost(
    db_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    store = RunStore(db_sessionmaker)
    run_id = await store.create_run(date(2026, 12, 14), "v1")
    await asyncio.gather(
        *(store.add_usage(run_id, LlmUsage(1, 2, Decimal("0.001")), "a") for _ in range(5))
    )
    view = await store.get_run(run_id)
    assert view is not None
    assert (view.input_tokens, view.output_tokens) == (5, 10)
    assert view.cost_usd == Decimal("0.005")
    assert view.models == "a"


async def test_finish_and_find_latest(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    store = RunStore(db_sessionmaker)
    day = date(2026, 12, 14)
    assert await store.find_run_for_day(day) is None
    first = await store.create_run(day, "v1")
    second = await store.create_run(day, "v1")
    await store.finish_run(first, "failed", None, "llm_error")
    await store.finish_run(second, "succeeded", "allow", None)
    latest = await store.find_run_for_day(day)
    assert latest is not None
    assert latest.id == second
    assert latest.status == "succeeded"
    assert latest.verdict == "allow"
    assert latest.finished_at is not None
    failed = await store.get_run(first)
    assert failed is not None
    assert failed.status == "failed"
    assert failed.error_code == "llm_error"
    assert failed.verdict is None


async def test_get_run_includes_steps_in_order(
    db_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    store = RunStore(db_sessionmaker)
    run_id = await store.create_run(date(2026, 12, 14), "v1")
    t0 = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
    t2, t5 = t0 + timedelta(seconds=2), t0 + timedelta(seconds=5)
    await store.record_step(run_id, "second", "ok", t2, t2, {"n": 1})
    await store.record_step(run_id, "first", "ok", t0, t0, {})
    await store.record_step(run_id, "third", "error", t5, t5, {"error": "X"})
    view = await store.get_run(run_id)
    assert view is not None
    assert [s.name for s in view.steps] == ["first", "second", "third"]
    assert view.steps[1].detail == {"n": 1}
    assert view.steps[2].status == "error"
    assert await store.get_run(uuid.uuid4()) is None


async def test_unknown_run_raises(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    store = RunStore(db_sessionmaker)
    with pytest.raises(LookupError):
        await store.add_usage(uuid.uuid4(), LlmUsage(1, 1, Decimal("0")), "a")
    with pytest.raises(LookupError):
        await store.finish_run(uuid.uuid4(), "failed", None, "x")


async def test_finish_run_overwrites_previous_outcome(
    db_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    store = RunStore(db_sessionmaker)
    run_id = await store.create_run(date(2026, 12, 14), "v1")
    await store.finish_run(run_id, "failed", None, "LlmError")
    await store.finish_run(run_id, "succeeded", "allow", None)
    view = await store.get_run(run_id)
    assert view is not None
    assert (view.status, view.verdict, view.error_code) == ("succeeded", "allow", None)


async def test_run_ids_before(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    store = RunStore(db_sessionmaker)
    cutoff = date(2026, 12, 1)
    day_before = await store.create_run(date(2026, 11, 30), "v1")
    month_old = await store.create_run(date(2026, 10, 31), "v1")  # 30 days before cutoff
    await store.create_run(cutoff, "v1")
    await store.create_run(date(2026, 12, 14), "v1")
    assert sorted(await store.run_ids_before(cutoff)) == sorted([day_before, month_old])
    assert await store.run_ids_before(date(2026, 10, 31)) == []


async def test_run_exists(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    store = RunStore(db_sessionmaker)
    run_id = await store.create_run(date(2026, 12, 14), "v1")
    assert await store.run_exists(run_id) is True
    assert await store.run_exists(uuid.uuid4()) is False


async def test_has_succeeded_run(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    store = RunStore(db_sessionmaker)
    day = date(2026, 12, 14)
    assert await store.has_succeeded_run(day) is False
    first = await store.create_run(day, "v1")
    await store.finish_run(first, "succeeded", "allow", None)
    later = await store.create_run(day, "v1")
    await store.finish_run(later, "failed", None, "llm_error")
    assert await store.has_succeeded_run(day) is True
    assert await store.has_succeeded_run(date(2026, 12, 15)) is False


async def test_reserve_llm_call_counts_and_caps(
    db_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    store = RunStore(db_sessionmaker)
    run_id = await store.create_run(date(2026, 12, 14), "v1")
    cap = Decimal("0.05")
    for _ in range(10):
        assert await store.reserve_llm_call(run_id, 10, cap) == "ok"
    assert await store.reserve_llm_call(run_id, 10, cap) == "budget_calls"
    view = await store.get_run(run_id)
    assert view is not None
    assert view.llm_calls == 10
    assert view.degraded is False
    with pytest.raises(LookupError):
        await store.reserve_llm_call(uuid.uuid4(), 10, cap)


async def test_reserve_refuses_when_cost_spent(
    db_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    store = RunStore(db_sessionmaker)
    run_id = await store.create_run(date(2026, 12, 14), "v1")
    await store.add_usage(run_id, LlmUsage(1, 1, Decimal("0.05")), "a")
    assert await store.reserve_llm_call(run_id, 10, Decimal("0.05")) == "budget_cost"
    view = await store.get_run(run_id)
    assert view is not None
    assert view.llm_calls == 0


async def test_add_usage_returns_cumulative_cost(
    db_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    store = RunStore(db_sessionmaker)
    run_id = await store.create_run(date(2026, 12, 14), "v1")
    assert await store.add_usage(run_id, LlmUsage(1, 1, Decimal("0.001")), "a") == Decimal("0.001")
    assert await store.add_usage(run_id, LlmUsage(1, 1, Decimal("0.002")), "a") == Decimal("0.003")


async def test_run_state(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    store = RunStore(db_sessionmaker)
    run_id = await store.create_run(date(2026, 12, 14), "v1")
    assert await store.run_state(run_id) == RunState("in_progress", None)
    await store.finish_run(run_id, "failed", None, "run_timeout")
    assert await store.run_state(run_id) == RunState("failed", "run_timeout")
    assert await store.run_state(uuid.uuid4()) is None


async def test_get_run_names_last_confirmed_step(
    db_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    store = RunStore(db_sessionmaker)
    run_id = await store.create_run(date(2026, 12, 14), "v1")
    view = await store.get_run(run_id)
    assert view is not None and view.last_confirmed_step is None
    t0 = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
    await store.record_step(run_id, "load_inputs", "ok", t0, t0, {})
    t1, t2 = t0 + timedelta(seconds=1), t0 + timedelta(seconds=2)
    await store.record_step(run_id, "screen", "ok", t1, t1, {})
    await store.record_step(run_id, "generate", "error", t2, t2, {"error": "LlmError"})
    view = await store.get_run(run_id)
    assert view is not None
    assert view.last_confirmed_step == "screen"


async def test_degraded_run_does_not_count_as_done(
    db_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    store = RunStore(db_sessionmaker)
    day = date(2026, 12, 14)
    degraded = await store.create_run(day, "v1")
    await store.mark_degraded(degraded)
    await store.finish_run(degraded, "succeeded", "allow", None)
    view = await store.get_run(degraded)
    assert view is not None and view.degraded is True
    assert await store.has_succeeded_run(day) is False
    full = await store.create_run(day, "v1")
    await store.finish_run(full, "succeeded", "allow", None)
    assert await store.has_succeeded_run(day) is True
    await store.mark_degraded(degraded, False)  # a clean re-run clears a stale flag
    view = await store.get_run(degraded)
    assert view is not None and view.degraded is False
    with pytest.raises(LookupError):
        await store.mark_degraded(uuid.uuid4())


async def test_reopen_run_only_reopens_resumable_failure(
    db_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    store = RunStore(db_sessionmaker)
    day = date(2026, 12, 14)
    timed_out = await store.create_run(day, "v1")
    await store.finish_run(timed_out, "failed", "block", "run_timeout")
    assert await store.reopen_run(timed_out) is True
    view = await store.get_run(timed_out)
    assert view is not None
    assert (view.status, view.error_code, view.finished_at) == ("in_progress", None, None)
    assert view.verdict is None
    assert await store.reopen_run(timed_out) is False  # already in progress

    budget = await store.create_run(day, "v1")
    await store.finish_run(budget, "failed", None, "budget_calls")
    done = await store.create_run(day, "v1")
    await store.finish_run(done, "succeeded", "allow", None)
    assert await store.reopen_run(budget) is False
    assert await store.reopen_run(done) is False
    assert await store.run_state(budget) == RunState("failed", "budget_calls")
    assert await store.run_state(done) == RunState("succeeded", None)
    assert await store.reopen_run(uuid.uuid4()) is False


def test_deliver_steps_never_become_last_confirmed_step() -> None:
    """A post-run `deliver` step (spec 017) is listed, but I3's "last confirmed step" still
    names the last confirmed graph step. No database: `_view` is pure."""
    from backend.app.features.db.models import Run, RunStep
    from backend.app.features.runs.repo import _view

    t0 = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
    run = Run(id=uuid.uuid4(), run_date=date(2026, 12, 14), status="succeeded", started_at=t0)
    steps = [
        RunStep(id=1, name="persist", status="ok", started_at=t0, finished_at=t0, detail={}),
        RunStep(id=2, name="deliver", status="ok", started_at=t0, finished_at=t0, detail={}),
    ]
    view = _view(run, steps)
    assert view.last_confirmed_step == "persist"
    assert [s.name for s in view.steps] == ["persist", "deliver"]
    only_delivery = _view(run, steps[1:])
    assert only_delivery.last_confirmed_step is None

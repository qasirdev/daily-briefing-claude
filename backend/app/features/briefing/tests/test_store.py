"""Acceptance checks for the briefing stores in specs/010-briefing.md."""

import uuid
from datetime import date, timedelta

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.features.briefing.schema import Briefing, Source
from backend.app.features.briefing.store import MemoryBriefingStore, SqlBriefingStore
from backend.app.features.briefing.tests.fakes import RUN_DATE, reply
from backend.app.features.db.models import Briefing as BriefingRow
from backend.app.features.db.models import BriefingItem as BriefingItemRow
from backend.app.features.runs.repo import RunStore

Sessions = async_sessionmaker[AsyncSession]


def _briefing(day: date = RUN_DATE, task_id: str = "t1") -> Briefing:
    return Briefing.model_validate_json(reply(task_id=task_id, day=day))


async def test_memory_store_upserts_by_date() -> None:
    store = MemoryBriefingStore()
    first, second = uuid.uuid4(), uuid.uuid4()
    await store.save(first, _briefing())
    await store.save(second, _briefing(task_id="t2"))
    run_id, saved, status = store.saved[RUN_DATE]
    assert (run_id, status) == (second, "published")
    assert saved.items[1].sources == [Source(kind="task", id="t2")]


@pytest.mark.db
async def test_save_upserts_by_date(db_sessionmaker: Sessions) -> None:
    runs = RunStore(db_sessionmaker)
    store = SqlBriefingStore(db_sessionmaker)
    first = await runs.create_run(RUN_DATE, "v1")
    second = await runs.create_run(RUN_DATE, "v1")
    await store.save(first, _briefing())
    before = await store.latest_for(RUN_DATE)
    await store.save(second, _briefing(task_id="t2"))
    view = await store.latest_for(RUN_DATE)
    assert before is not None and view is not None
    assert view.run_id == second
    assert view.created_at > before.created_at
    assert [item.sources for item in view.items] == [
        [Source(kind="event", id="e1")],
        [Source(kind="task", id="t2")],
    ]
    async with db_sessionmaker() as session:
        assert await session.scalar(select(func.count()).select_from(BriefingItemRow)) == 2


@pytest.mark.db
async def test_save_same_run_twice_is_noop(db_sessionmaker: Sessions) -> None:
    runs = RunStore(db_sessionmaker)
    store = SqlBriefingStore(db_sessionmaker)
    run_id = await runs.create_run(RUN_DATE, "v1")
    await store.save(run_id, _briefing())
    before = await store.latest_for(RUN_DATE)
    await store.save(run_id, _briefing(task_id="t2"))
    after = await store.latest_for(RUN_DATE)
    assert before is not None and after is not None
    assert after == before
    assert after.items[1].sources == [Source(kind="task", id="t1")]


@pytest.mark.db
async def test_latest_for_and_latest(db_sessionmaker: Sessions) -> None:
    runs = RunStore(db_sessionmaker)
    store = SqlBriefingStore(db_sessionmaker)
    assert await store.latest() is None
    assert await store.latest_for(RUN_DATE) is None
    earlier = RUN_DATE - timedelta(days=1)
    first = await runs.create_run(earlier, "v1")
    second = await runs.create_run(RUN_DATE, "v1")
    await store.save(second, _briefing())
    await store.save(first, _briefing(day=earlier))
    latest = await store.latest()
    assert latest is not None
    assert latest.briefing_date == RUN_DATE
    assert latest.run_id == second
    view = await store.latest_for(earlier)
    assert view is not None
    assert view.run_id == first
    assert [(i.position, i.label, i.priority) for i in view.items] == [
        (0, "observed", 1),
        (1, "observed", 2),
    ]
    assert view.items[0].text == "Standup at 09:30"
    assert await store.latest_for(RUN_DATE + timedelta(days=1)) is None


@pytest.mark.db
async def test_save_with_status_and_latest_skips_held(db_sessionmaker: Sessions) -> None:
    runs = RunStore(db_sessionmaker)
    store = SqlBriefingStore(db_sessionmaker)
    earlier = RUN_DATE - timedelta(days=1)
    first = await runs.create_run(earlier, "v1")
    second = await runs.create_run(RUN_DATE, "v1")
    await store.save(first, _briefing(day=earlier))
    await store.save(second, _briefing(), "needs_review")
    held = await store.latest_for(RUN_DATE)
    assert held is not None
    assert (held.status, held.run_id) == ("needs_review", second)
    latest = await store.latest()
    assert latest is not None
    assert (latest.status, latest.briefing_date) == ("published", earlier)


@pytest.mark.db
async def test_replacement_resets_status_and_reviewed_at(db_sessionmaker: Sessions) -> None:
    runs = RunStore(db_sessionmaker)
    store = SqlBriefingStore(db_sessionmaker)
    a = await runs.create_run(RUN_DATE, "v1")
    b = await runs.create_run(RUN_DATE, "v1")
    await store.save(a, _briefing(), "needs_review")
    async with db_sessionmaker() as session:
        await session.execute(
            update(BriefingRow).values(status="discarded", reviewed_at=func.now())
        )
        await session.commit()
    await store.save(b, _briefing(task_id="t2"), "published")
    async with db_sessionmaker() as session:
        row = (await session.execute(select(BriefingRow))).scalar_one()
    assert (row.status, row.reviewed_at, row.run_id) == ("published", None, b)
    view = await store.latest_for(RUN_DATE)
    assert view is not None and view.status == "published"

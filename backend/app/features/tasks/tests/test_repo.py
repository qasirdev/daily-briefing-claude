"""Acceptance checks for specs/005-tasks.md (repository, needs Postgres)."""

import uuid
from datetime import date

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.features.tasks import repo
from backend.app.features.tasks.schemas import TaskIn

pytestmark = pytest.mark.db


async def test_create_list_order(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    async with db_sessionmaker() as session:
        no_date = await repo.create_task(session, TaskIn(title="no date", priority=1))
        late = await repo.create_task(session, TaskIn(title="late", due_date=date(2026, 12, 30)))
        low = await repo.create_task(
            session, TaskIn(title="soon low", due_date=date(2026, 12, 20), priority=3)
        )
        high = await repo.create_task(
            session, TaskIn(title="soon high", due_date=date(2026, 12, 20), priority=1)
        )
        done = await repo.create_task(session, TaskIn(title="done", due_date=date(2026, 1, 1)))
        await repo.set_status(session, done.id, "done")
        tasks = await repo.list_tasks(session)
    assert [t.id for t in tasks] == [high.id, low.id, late.id, no_date.id, done.id]
    assert tasks[-1].status == "done"


async def test_set_status_done_hides_from_open(
    db_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    async with db_sessionmaker() as session:
        task = await repo.create_task(session, TaskIn(title="a"))
        assert [t.id for t in await repo.list_open_tasks(session)] == [task.id]
        updated = await repo.set_status(session, task.id, "done")
        assert updated is not None and updated.status == "done"
        assert await repo.list_open_tasks(session) == []
        assert [t.id for t in await repo.list_tasks(session, "done")] == [task.id]


async def test_update_unknown_returns_none(
    db_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    async with db_sessionmaker() as session:
        assert await repo.update_task(session, uuid.uuid4(), TaskIn(title="a")) is None
        assert await repo.set_status(session, uuid.uuid4(), "done") is None
        assert await repo.delete_task(session, uuid.uuid4()) is False

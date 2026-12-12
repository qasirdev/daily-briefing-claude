from datetime import date

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.features.db.models import Briefing, BriefingItem, Run, Task
from backend.app.features.db.session import libpq_url

Sessions = async_sessionmaker[AsyncSession]


def test_libpq_url() -> None:
    assert libpq_url("postgresql+psycopg://u:p@h:1/d") == "postgresql://u:p@h:1/d"


@pytest.mark.db
async def test_task_roundtrip_and_defaults(db_sessionmaker: Sessions) -> None:
    async with db_sessionmaker() as session:
        session.add(Task(title="Write report"))
        await session.commit()
    async with db_sessionmaker() as session:
        task = (await session.execute(select(Task))).scalar_one()
        assert task.priority == 2
        assert task.status == "open"
        assert task.id.version == 4
        assert task.created_at is not None


@pytest.mark.db
async def test_priority_check_constraint(db_sessionmaker: Sessions) -> None:
    async with db_sessionmaker() as session:
        session.add(Task(title="Bad", priority=4))
        with pytest.raises(IntegrityError):
            await session.commit()


async def _run(session: AsyncSession) -> Run:
    run = Run(run_date=date(2026, 12, 14), status="in_progress")
    session.add(run)
    await session.flush()
    return run


@pytest.mark.db
async def test_one_briefing_per_date(db_sessionmaker: Sessions) -> None:
    async with db_sessionmaker() as session:
        first, second = await _run(session), await _run(session)
        session.add(Briefing(run_id=first.id, briefing_date=date(2026, 12, 14)))
        await session.commit()
        session.add(Briefing(run_id=second.id, briefing_date=date(2026, 12, 14)))
        with pytest.raises(IntegrityError):
            await session.commit()


@pytest.mark.db
async def test_items_cascade_with_briefing(db_sessionmaker: Sessions) -> None:
    async with db_sessionmaker() as session:
        run = await _run(session)
        briefing = Briefing(run_id=run.id, briefing_date=date(2026, 12, 14))
        briefing.items.append(
            BriefingItem(position=1, text="Do it", label="observed", priority=1, sources=["a"])
        )
        session.add(briefing)
        await session.commit()
        await session.delete(briefing)
        await session.commit()
        assert (await session.execute(select(BriefingItem))).scalars().all() == []

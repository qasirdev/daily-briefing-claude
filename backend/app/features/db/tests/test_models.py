import os
import subprocess
import sys
from datetime import date
from typing import Any

import pytest
import sqlalchemy as sa
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import select
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.features.db.models import (
    Base,
    Briefing,
    BriefingItem,
    Run,
    RunStep,
    Task,
    include_app_object,
)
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
        with pytest.raises(IntegrityError, match="ck_tasks_priority"):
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
        with pytest.raises(IntegrityError, match="uq_briefings_briefing_date"):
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
        briefing_id = briefing.id
    async with db_sessionmaker() as session:
        await session.execute(sa.delete(Briefing).where(Briefing.id == briefing_id))
        await session.commit()
    async with db_sessionmaker() as session:
        assert (await session.execute(select(BriefingItem))).scalars().all() == []


@pytest.mark.db
async def test_models_match_migrations(db_sessionmaker: Sessions) -> None:
    def diff(sync_conn: Connection) -> list[Any]:
        # LangGraph checkpoint tables share the database; only the app's tables are compared.
        context = MigrationContext.configure(sync_conn, opts={"include_object": include_app_object})
        result: list[Any] = compare_metadata(context, Base.metadata)
        return result

    async with db_sessionmaker() as session:
        conn = await session.connection()
        assert await conn.run_sync(diff) == []


@pytest.mark.db
async def test_run_counters_default(db_sessionmaker: Sessions) -> None:
    async with db_sessionmaker() as session:
        run = await _run(session)
        await session.commit()
        assert (run.llm_calls, run.degraded) == (0, False)


@pytest.mark.db
async def test_step_status_accepts_timeout_and_unknown(db_sessionmaker: Sessions) -> None:
    async with db_sessionmaker() as session:
        run = await _run(session)
        session.add(RunStep(run_id=run.id, name="generate", status="timeout"))
        session.add(RunStep(run_id=run.id, name="validate", status="unknown"))
        await session.commit()
        session.add(RunStep(run_id=run.id, name="persist", status="bogus"))
        with pytest.raises(IntegrityError, match="ck_run_steps_status"):
            await session.commit()


def _alembic(*args: str) -> None:
    subprocess.run(  # noqa: S603 - fixed argv, no shell
        [sys.executable, "-m", "alembic", *args], check=True, env=os.environ.copy()
    )


@pytest.mark.db
async def test_downgrade_to_0001_and_back(db_sessionmaker: Sessions) -> None:
    async with db_sessionmaker() as session:
        run = await _run(session)
        session.add(RunStep(run_id=run.id, name="generate", status="timeout"))
        await session.commit()
        run_id = run.id
    try:
        _alembic("downgrade", "0001")
        async with db_sessionmaker() as session:
            status = await session.scalar(
                sa.text("SELECT status FROM run_steps WHERE run_id = :id"), {"id": run_id}
            )
            assert status == "error"
    finally:
        _alembic("upgrade", "head")
    async with db_sessionmaker() as session:
        run_after = await session.get(Run, run_id)
        assert run_after is not None
        assert (run_after.llm_calls, run_after.degraded) == (0, False)


def test_include_app_object_skips_foreign_tables() -> None:
    foreign = sa.Table("checkpoints", sa.MetaData(), sa.Column("thread_id", sa.Text))
    assert include_app_object(foreign, "checkpoints", "table", True, None) is False
    column = foreign.c.thread_id
    assert include_app_object(column, "thread_id", "column", True, None) is False
    tasks = Base.metadata.tables["tasks"]
    assert include_app_object(tasks, "tasks", "table", False, None) is True
    assert include_app_object(tasks.c.title, "title", "column", False, None) is True


def test_connect_timeout_on_every_database_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from sqlalchemy.engine import make_url

    from backend.app import cli
    from backend.app.features.briefing import service
    from backend.app.features.config.settings import Settings
    from backend.app.features.db.session import make_engine, with_connect_timeout

    url = "postgresql+psycopg://u:p@h:1/d"
    assert make_engine(url).url.query["connect_timeout"] == "5"
    assert make_url(with_connect_timeout(f"{url}?connect_timeout=2")).query == {
        "connect_timeout": "2"
    }
    settings = Settings(_env_file=None, database_url=url)  # type: ignore[call-arg]

    engine_urls: list[str] = []

    class StopError(Exception):
        pass

    def fake_engine(engine_url: str, **_: Any) -> Any:
        engine_urls.append(engine_url)
        raise StopError

    monkeypatch.setattr(cli, "create_async_engine", fake_engine)

    async def lock() -> None:
        async with cli.run_lock(settings):
            pass

    with pytest.raises(StopError):
        asyncio.run(lock())
    assert make_url(engine_urls[0]).query["connect_timeout"] == "5"

    conninfos: list[str] = []

    @asynccontextmanager
    async def fake_saver(conninfo: str) -> Any:
        conninfos.append(conninfo)
        yield SimpleNamespace(setup=_noop)

    async def _noop() -> None:
        return None

    monkeypatch.setattr(AsyncPostgresSaver, "from_conn_string", fake_saver)

    async def saver() -> None:
        async with service.postgres_checkpointer(settings):
            pass

    asyncio.run(saver())
    assert conninfos[0].startswith("postgresql://")
    assert "connect_timeout=5" in conninfos[0]

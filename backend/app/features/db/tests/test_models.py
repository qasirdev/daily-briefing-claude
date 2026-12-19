import asyncio
import os
import subprocess
import sys
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from sqlalchemy import select
from sqlalchemy.engine import Connection, make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app import cli
from backend.app.features.briefing import service
from backend.app.features.config.settings import Settings
from backend.app.features.db.models import (
    ActionExecution,
    ActionProposal,
    Base,
    Briefing,
    BriefingItem,
    Run,
    RunStep,
    Task,
    include_app_object,
)
from backend.app.features.db.session import libpq_url, make_engine, with_connect_timeout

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


@pytest.mark.db
async def test_run_verdict_accepts_escalate(db_sessionmaker: Sessions) -> None:
    async with db_sessionmaker() as session:
        run = await _run(session)
        run.verdict = "escalate"
        await session.commit()
        run.verdict = "repair"
        with pytest.raises(IntegrityError, match="ck_runs_verdict"):
            await session.commit()


@pytest.mark.db
async def test_briefing_status_check(db_sessionmaker: Sessions) -> None:
    async with db_sessionmaker() as session:
        run = await _run(session)
        briefing = Briefing(run_id=run.id, briefing_date=date(2026, 12, 14))
        session.add(briefing)
        await session.commit()
        assert (briefing.status, briefing.reviewed_at) == ("published", None)
        for status in ("needs_review", "discarded"):
            briefing.status = status
            await session.commit()
        briefing.status = "bogus"
        with pytest.raises(IntegrityError, match="ck_briefings_status"):
            await session.commit()


@pytest.mark.db
async def test_downgrade_removes_held_briefings(db_sessionmaker: Sessions) -> None:
    async with db_sessionmaker() as session:
        held_run, kept_run = await _run(session), await _run(session)
        session.add(
            Briefing(
                run_id=held_run.id,
                briefing_date=date(2026, 12, 14),
                status="needs_review",
                items=[BriefingItem(position=0, text="held", label="observed", priority=1)],
            )
        )
        session.add(
            Briefing(run_id=kept_run.id, briefing_date=date(2026, 12, 15), status="published")
        )
        held_run.verdict = "escalate"
        await session.commit()
        held_id, kept_id = held_run.id, kept_run.id
    try:
        _alembic("downgrade", "0002")
        async with db_sessionmaker() as session:
            ids = (await session.execute(sa.text("SELECT run_id FROM briefings"))).scalars().all()
            assert list(ids) == [kept_id]
            items = await session.scalar(sa.text("SELECT count(*) FROM briefing_items"))
            assert items == 0
            verdict = await session.scalar(
                sa.text("SELECT verdict FROM runs WHERE id = :id"), {"id": held_id}
            )
            assert verdict == "block"
    finally:
        _alembic("upgrade", "head")


def _action_proposal(run_id: Any, **values: Any) -> ActionProposal:
    fields: dict[str, Any] = {
        "run_id": run_id,
        "briefing_date": date(2026, 12, 14),
        "position": 0,
        "kind": "create_task",
        "args": {"title": "Book the room"},
        "reason": "Because",
        "expires_at": datetime(2026, 12, 15, tzinfo=UTC),
    }
    return ActionProposal(**{**fields, **values})


@pytest.mark.db
async def test_proposal_kind_status_position_checks(db_sessionmaker: Sessions) -> None:
    cases = (
        ("kind", "remember", "send_email", "ck_action_proposals_kind"),
        ("status", "expired", "bogus", "ck_action_proposals_status"),
        ("position", 4, 5, "ck_action_proposals_position"),
    )
    for column, allowed, forbidden, constraint in cases:
        async with db_sessionmaker() as session:
            run_id = (await _run(session)).id
            session.add(_action_proposal(run_id, **{column: allowed}))
            await session.commit()  # the boundary value is accepted
        async with db_sessionmaker() as session:
            session.add(_action_proposal(run_id, **{"position": 1, column: forbidden}))
            with pytest.raises(IntegrityError, match=constraint):
                await session.commit()


@pytest.mark.db
async def test_proposal_defaults_and_cascade(db_sessionmaker: Sessions) -> None:
    async with db_sessionmaker() as session:
        run_id = (await _run(session)).id  # read before the rollback expires the run
        proposal = _action_proposal(run_id)
        session.add(proposal)
        await session.commit()
        assert (proposal.status, proposal.sources, proposal.decided_at) == ("proposed", [], None)
        session.add(_action_proposal(run_id))
        with pytest.raises(IntegrityError, match="uq_action_proposals_run_position"):
            await session.commit()
        await session.rollback()
        await session.execute(sa.delete(Run).where(Run.id == run_id))
        await session.commit()
        assert (await session.execute(select(ActionProposal))).scalars().all() == []


@pytest.mark.db
async def test_proposal_server_defaults(db_sessionmaker: Sessions) -> None:
    async with db_sessionmaker() as session:
        run_id = (await _run(session)).id
        await session.execute(
            sa.text(
                "INSERT INTO action_proposals (id, run_id, briefing_date, position, kind, args,"
                " reason, expires_at) VALUES (:id, :run_id, '2026-12-14', 0, 'remember',"
                " '{}'::jsonb, 'r', now())"
            ),
            {"id": uuid.uuid4(), "run_id": run_id},
        )
        await session.commit()
    async with db_sessionmaker() as session:
        row = (
            await session.execute(
                sa.text(
                    "SELECT status, sources, created_at IS NOT NULL AS has_created,"
                    " updated_at IS NOT NULL AS has_updated FROM action_proposals"
                )
            )
        ).one()
    assert (row.status, row.sources, row.has_created, row.has_updated) == (
        "proposed",
        [],
        True,
        True,
    )


@pytest.mark.db
async def test_downgrade_drops_proposals_table(db_sessionmaker: Sessions) -> None:
    async with db_sessionmaker() as session:
        run = await _run(session)
        session.add(_action_proposal(run.id))
        await session.commit()
    try:
        _alembic("downgrade", "0003")
        async with db_sessionmaker() as session:
            exists = await session.scalar(sa.text("SELECT to_regclass('action_proposals')"))
            assert exists is None
    finally:
        _alembic("upgrade", "head")


def _execution(proposal_id: Any, **values: Any) -> ActionExecution:
    fields: dict[str, Any] = {
        "proposal_id": proposal_id,
        "action": "apply",
        "idempotency_key": "a" * 64,
        "status": "executed",
    }
    return ActionExecution(**{**fields, **values})


async def _proposal_id(session: AsyncSession) -> Any:
    run_id = (await _run(session)).id
    proposal = _action_proposal(run_id)
    session.add(proposal)
    await session.commit()
    return proposal.id


@pytest.mark.db
async def test_execution_key_unique(db_sessionmaker: Sessions) -> None:
    async with db_sessionmaker() as session:
        proposal_id = await _proposal_id(session)
        execution = _execution(proposal_id)
        session.add(execution)
        await session.commit()
        assert execution.created_at is not None
        assert execution.finished_at is None
        session.add(_execution(proposal_id, action="undo"))
        with pytest.raises(IntegrityError, match="uq_action_executions_idempotency_key"):
            await session.commit()
        await session.rollback()
        # Deleting the proposal deletes its executions.
        await session.execute(sa.delete(ActionProposal).where(ActionProposal.id == proposal_id))
        await session.commit()
        assert (await session.execute(select(ActionExecution))).scalars().all() == []


@pytest.mark.db
async def test_execution_action_status_checks(db_sessionmaker: Sessions) -> None:
    cases = (
        ("action", "undo", "redo", "ck_action_executions_action"),
        ("status", "undone", "bogus", "ck_action_executions_status"),
    )
    for n, (column, allowed, forbidden, constraint) in enumerate(cases):
        async with db_sessionmaker() as session:
            proposal_id = await _proposal_id(session)
            key = f"{n}" * 64
            session.add(_execution(proposal_id, idempotency_key=key, **{column: allowed}))
            await session.commit()  # the boundary value is accepted
            session.add(_execution(proposal_id, idempotency_key="f" * 64, **{column: forbidden}))
            with pytest.raises(IntegrityError, match=constraint):
                await session.commit()


@pytest.mark.db
async def test_downgrade_drops_executions_table(db_sessionmaker: Sessions) -> None:
    async with db_sessionmaker() as session:
        session.add(_execution(await _proposal_id(session)))
        await session.commit()
    try:
        _alembic("downgrade", "0004")
        async with db_sessionmaker() as session:
            exists = await session.scalar(sa.text("SELECT to_regclass('action_executions')"))
            assert exists is None
            assert await session.scalar(sa.text("SELECT count(*) FROM action_proposals")) == 1
    finally:
        _alembic("upgrade", "head")


@pytest.mark.db
async def test_downgrade_drops_feedback_table(db_sessionmaker: Sessions) -> None:
    async with db_sessionmaker() as session:
        run = await _run(session)
        await session.execute(
            sa.text("INSERT INTO item_feedback (run_id, position, value) VALUES (:r, 0, 'up')"),
            {"r": run.id},
        )
        await session.commit()
    try:
        _alembic("downgrade", "0005")
        async with db_sessionmaker() as session:
            exists = await session.scalar(sa.text("SELECT to_regclass('item_feedback')"))
            assert exists is None
            assert await session.scalar(sa.text("SELECT count(*) FROM runs")) == 1
    finally:
        _alembic("upgrade", "head")


@pytest.mark.db
async def test_downgrade_drops_deliveries_table(db_sessionmaker: Sessions) -> None:
    async with db_sessionmaker() as session:
        run = await _run(session)
        await session.execute(
            sa.text(
                "INSERT INTO deliveries (id, run_id, channel, kind, status)"
                " VALUES (:id, :r, 'slack', 'briefing', 'sent')"
            ),
            {"id": uuid.uuid4(), "r": run.id},
        )
        await session.commit()
    try:
        _alembic("downgrade", "0006")
        async with db_sessionmaker() as session:
            exists = await session.scalar(sa.text("SELECT to_regclass('deliveries')"))
            assert exists is None
            assert await session.scalar(sa.text("SELECT to_regclass('item_feedback')")) is not None
            assert await session.scalar(sa.text("SELECT count(*) FROM runs")) == 1
    finally:
        _alembic("upgrade", "head")


def test_engine_hides_statement_parameters() -> None:
    engine = make_engine("postgresql+psycopg://u:p@h:1/d")
    assert engine.sync_engine.hide_parameters is True


@pytest.mark.db
async def test_statement_error_hides_bound_values(db_sessionmaker: Sessions) -> None:
    marker = "SECRET-MARKER-7f3a"
    async with db_sessionmaker() as session:
        with pytest.raises(sa.exc.DBAPIError) as caught:
            await session.execute(
                sa.text("SELECT * FROM no_such_table WHERE title = :title"), {"title": marker}
            )
    assert marker not in str(caught.value)


def test_include_app_object_skips_foreign_tables() -> None:
    foreign = sa.Table("checkpoints", sa.MetaData(), sa.Column("thread_id", sa.Text))
    assert include_app_object(foreign, "checkpoints", "table", True, None) is False
    column = foreign.c.thread_id
    assert include_app_object(column, "thread_id", "column", True, None) is False
    tasks = Base.metadata.tables["tasks"]
    assert include_app_object(tasks, "tasks", "table", False, None) is True
    assert include_app_object(tasks.c.title, "title", "column", False, None) is True


def test_connect_timeout_on_every_database_connection(monkeypatch: pytest.MonkeyPatch) -> None:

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

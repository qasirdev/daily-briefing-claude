"""Spec 019: the demo seed (the db tests need Postgres and run in CI)."""

import os
import stat
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import empty_checkpoint
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.features.briefing.service import postgres_checkpointer
from backend.app.features.config.settings import Settings
from backend.app.features.db.models import Base, Briefing, BriefingItem, Run, RunStep, Task
from backend.app.features.demo.guard import DEMO_DATABASE_NAME, DemoRefused
from backend.app.features.demo.seed import (
    APP_TABLES,
    DEMO_TASKS,
    PREFERENCES,
    demo_events,
    seed,
)
from backend.app.features.memory.store import PREFERENCES_FILE

Sessions = async_sessionmaker[AsyncSession]
TZ = "Europe/London"
WINTER = date(2027, 1, 11)  # GMT: local == UTC
SUMMER = date(2027, 7, 12)  # BST: local == UTC + 1


def test_seed_truncates_every_app_table() -> None:
    assert set(APP_TABLES) == set(Base.metadata.tables)
    order = {name: i for i, name in enumerate(APP_TABLES)}
    for table in Base.metadata.tables.values():
        for fk in table.foreign_keys:  # a child is listed before its parent
            assert order[table.name] < order[fk.column.table.name], table.name


@pytest.mark.parametrize("today", [WINTER, SUMMER])
def test_seed_keeps_local_wall_clock_across_dst(today: date) -> None:
    zone = ZoneInfo(TZ)
    events = {e.id: e for e in demo_events(today, TZ)}
    standup = events["demo-standup"]
    assert standup.start.astimezone(zone).date() == today
    assert standup.start.astimezone(zone).time() == time(9, 30)
    assert standup.end.astimezone(zone).time() == time(9, 45)
    utc_hour = standup.start.astimezone(UTC).time()
    assert utc_hour == (time(9, 30) if today == WINTER else time(8, 30))
    dentist = events["demo-dentist"].start.astimezone(zone)
    assert (dentist.date(), dentist.time()) == (today, time(14, 0))
    offsite = events["demo-offsite-prep"]
    assert offsite.all_day
    assert offsite.start.astimezone(zone) == datetime.combine(today, time.min, zone)
    assert offsite.end.astimezone(zone) == datetime.combine(
        today + timedelta(days=1), time.min, zone
    )


def _url() -> str:
    return os.environ["TEST_DATABASE_URL"]


def _test_db() -> str:
    """The test database's name: the seed's server-side check must match it."""
    name = make_url(_url()).database
    assert name
    return name


async def _count(maker: Sessions, model: type[Base]) -> int:
    async with maker() as session:
        return int(await session.scalar(select(func.count()).select_from(model)) or 0)


@pytest.mark.db
async def test_seed_is_idempotent_and_shifts_dates_to_today(
    db_sessionmaker: Sessions, tmp_path: Path
) -> None:
    today = date(2027, 7, 12)
    # A real checkpoint row, as a first run leaves; the seed must empty the table.
    settings = Settings(_env_file=None, database_url=_url())  # type: ignore[call-arg]
    async with postgres_checkpointer(settings) as saver:
        config: RunnableConfig = {"configurable": {"thread_id": "left-over", "checkpoint_ns": ""}}
        await saver.aput(config, empty_checkpoint(), {}, {})
    async with db_sessionmaker() as session:
        # At least ours: earlier tests may leave checkpoints (conftest truncates app tables only).
        assert (await session.scalar(text("SELECT count(*) FROM checkpoints")) or 0) >= 1
    async with db_sessionmaker() as session, session.begin():
        session.add(Task(title="left over", priority=2, status="open"))
    for _ in range(2):
        await seed(
            db_sessionmaker, today, memory_dir=tmp_path / "memory", tz=TZ, expected_db=_test_db()
        )
    async with db_sessionmaker() as session:
        tasks = {t.id: t for t in (await session.scalars(select(Task))).all()}
        checkpoints = await session.scalar(text("SELECT count(*) FROM checkpoints"))
    assert checkpoints == 0
    assert set(tasks) == {task_id for task_id, *_ in DEMO_TASKS}
    for task_id, title, _notes, due, priority in DEMO_TASKS:
        task = tasks[task_id]
        assert (task.title, task.priority, task.status) == (title, priority, "open")
        assert task.due_date == (None if due is None else today + timedelta(days=due))
    assert await _count(db_sessionmaker, Run) == 1
    assert await _count(db_sessionmaker, Briefing) == 1
    preferences = tmp_path / "memory" / PREFERENCES_FILE
    assert preferences.read_text(encoding="utf-8") == PREFERENCES
    assert stat.S_IMODE(preferences.stat().st_mode) == 0o600
    assert stat.S_IMODE(preferences.parent.stat().st_mode) == 0o700


@pytest.mark.db
async def test_seed_writes_held_run_for_yesterday(
    db_sessionmaker: Sessions, tmp_path: Path
) -> None:
    today = date(2027, 1, 11)
    await seed(db_sessionmaker, today, memory_dir=tmp_path, tz=TZ, expected_db=_test_db())
    async with db_sessionmaker() as session:
        run = (await session.scalars(select(Run))).one()
        briefing = (await session.scalars(select(Briefing))).one()
        items = (await session.scalars(select(BriefingItem))).all()
        steps = (await session.scalars(select(RunStep).where(RunStep.run_id == run.id))).all()
    yesterday = today - timedelta(days=1)
    assert (run.run_date, run.status, run.verdict) == (yesterday, "succeeded", "escalate")
    assert run.started_at.astimezone(ZoneInfo(TZ)).date() == yesterday
    assert (briefing.run_id, briefing.briefing_date) == (run.id, yesterday)
    assert briefing.status == "needs_review"
    assert sorted(i.position for i in items) == [0, 1]
    assert all(s.startswith("task:") for i in items for s in i.sources)
    decide = [s for s in steps if s.name == "decide"]
    assert decide and decide[0].detail["outcome"] == "escalate"


@pytest.mark.db
async def test_seed_refuses_a_database_other_than_expected_and_truncates_nothing(
    db_sessionmaker: Sessions, tmp_path: Path
) -> None:
    assert _test_db() != DEMO_DATABASE_NAME
    async with db_sessionmaker() as session, session.begin():
        session.add(Task(title="owner task", priority=2, status="open"))
    with pytest.raises(DemoRefused) as caught:
        await seed(db_sessionmaker, date(2027, 1, 11), memory_dir=tmp_path / "memory", tz=TZ)
    assert caught.value.code == "not_demo_database"
    async with db_sessionmaker() as session:
        titles = (await session.scalars(select(Task.title))).all()
    assert titles == ["owner task"]  # nothing truncated, nothing inserted
    assert not (tmp_path / "memory").exists()  # the preferences file is never written

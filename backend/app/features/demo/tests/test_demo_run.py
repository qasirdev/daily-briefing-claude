"""Spec 019: `demo run` publishes today's briefing with proposals, offline (needs Postgres)."""

import os
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app import cli
from backend.app.features.config import settings as settings_module
from backend.app.features.config.settings import Settings
from backend.app.features.db.models import ActionProposal, Briefing, Delivery, Run, RunStep
from backend.app.features.demo.guard import DEMO_DATABASE_NAME, DemoRefused
from backend.app.features.demo.seed import seed

TZ = "Europe/London"


def _no_network(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("demo_run_used_the_network")


def _test_db() -> str:
    name = make_url(os.environ["TEST_DATABASE_URL"]).database
    assert name
    return name


def _settings() -> Settings:
    return Settings(  # type: ignore[call-arg]
        _env_file=None, demo_mode=True, database_url=os.environ["TEST_DATABASE_URL"]
    )


@pytest.mark.db
async def test_demo_run_publishes_with_proposals_offline(
    db_sessionmaker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", _no_network)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", _no_network)
    monkeypatch.setattr(settings_module, "DEMO_MEMORY_DIR", str(tmp_path))
    today = datetime.now(ZoneInfo(TZ)).date()
    await seed(db_sessionmaker, today, memory_dir=tmp_path, tz=TZ, expected_db=_test_db())
    assert await cli._demo_run(_settings(), today, expected_db=_test_db()) == 0
    out = capsys.readouterr().out
    assert "status: succeeded" in out and "verdict: allow" in out
    async with db_sessionmaker() as session:
        run = (await session.scalars(select(Run).where(Run.run_date == today))).one()
        briefing = (await session.scalars(select(Briefing).where(Briefing.run_id == run.id))).one()
        proposals = (
            await session.scalars(select(ActionProposal).where(ActionProposal.run_id == run.id))
        ).all()
        steps = (await session.scalars(select(RunStep).where(RunStep.run_id == run.id))).all()
        deliveries = (await session.scalars(select(Delivery))).all()
    assert (run.status, run.verdict, run.models) == ("succeeded", "allow", "recorded")
    assert briefing.status == "published" and len(briefing.items) == 7
    assert sorted(p.kind for p in proposals) == ["create_task", "remember"]
    assert all(p.status == "proposed" for p in proposals)
    assert {"classify", "judge", "persist"} <= {s.name for s in steps}
    memory = [s for s in steps if s.name == "load_inputs"][0].detail["memory"]
    assert memory == "ok"  # the seeded preferences in the demo memory directory
    assert deliveries == []  # delivery is never called


@pytest.mark.db
async def test_demo_run_refuses_a_database_other_than_expected_before_writing(
    db_sessionmaker: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _test_db() != DEMO_DATABASE_NAME

    def no_deps(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("build_deps_reached")

    monkeypatch.setattr(cli, "build_deps", no_deps)
    today = datetime.now(ZoneInfo(TZ)).date()
    with pytest.raises(DemoRefused) as caught:
        await cli._demo_run(_settings(), today)  # expects briefing_demo
    assert caught.value.code == "not_demo_database"
    async with db_sessionmaker() as session:
        assert await session.scalar(select(func.count()).select_from(Run)) == 0

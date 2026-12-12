"""Shared fixtures. DB tests need TEST_DATABASE_URL and a migrated Postgres."""

import os
import subprocess
import sys
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.features.db.models import Base
from backend.app.features.db.session import make_engine, make_sessionmaker

_migrated = False


def _migrate_once() -> None:
    global _migrated
    if not _migrated:
        subprocess.run(  # noqa: S603 - fixed argv, no shell
            [sys.executable, "-m", "alembic", "upgrade", "head"], check=True, env=os.environ.copy()
        )
        _migrated = True


@pytest.fixture
async def db_sessionmaker() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set")
    _migrate_once()
    engine = make_engine(url)
    try:
        yield make_sessionmaker(engine)
    finally:
        names = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
        async with engine.begin() as conn:
            await conn.execute(text(f"TRUNCATE {names} RESTART IDENTITY CASCADE"))
        await engine.dispose()

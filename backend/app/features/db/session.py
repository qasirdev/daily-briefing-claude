"""Async engine and session helpers."""

import psycopg
import sqlalchemy.exc
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

CONNECT_TIMEOUT_S = 5
# Driver-level errors. SQLAlchemy and psycopg `OperationalError` also cover non-connection
# failures (cancelled query, deadlock), so these can surface as an outage too.
DB_CONNECTION_ERRORS = (
    sqlalchemy.exc.OperationalError,
    sqlalchemy.exc.InterfaceError,
    psycopg.OperationalError,
)


def with_connect_timeout(url: str, seconds: int = CONNECT_TIMEOUT_S) -> str:
    """Add `connect_timeout` to a database URL unless it already has one."""
    parsed = make_url(url)
    if "connect_timeout" in parsed.query:
        return url
    return parsed.update_query_dict({"connect_timeout": str(seconds)}).render_as_string(
        hide_password=False
    )


def make_engine(url: str) -> AsyncEngine:
    return create_async_engine(with_connect_timeout(url), pool_pre_ping=True, hide_parameters=True)


def make_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


def libpq_url(url: str) -> str:
    """Drop the SQLAlchemy driver suffix so libpq clients (LangGraph) accept the URL."""
    return url.replace("postgresql+psycopg://", "postgresql://", 1)

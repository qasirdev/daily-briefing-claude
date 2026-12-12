"""Async engine and session helpers."""

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)


def make_engine(url: str) -> AsyncEngine:
    return create_async_engine(url, pool_pre_ping=True)


def make_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


def libpq_url(url: str) -> str:
    """Drop the SQLAlchemy driver suffix so libpq clients (LangGraph) accept the URL."""
    return url.replace("postgresql+psycopg://", "postgresql://", 1)

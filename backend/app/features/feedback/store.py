"""Item votes: one current thumbs up or down per (run, position) (spec 018).

A vote belongs to a run, so a same-date re-run starts with none and the old run keeps its own.
Nothing here reads or logs item text (standing rule 2).
"""

import uuid
from collections.abc import Sequence
from typing import Literal

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.features.db.models import ItemFeedback

Vote = Literal["up", "down", "clear"]
Sessions = async_sessionmaker[AsyncSession]


async def set_vote(maker: Sessions, run_id: uuid.UUID, position: int, value: Vote) -> None:
    """Upsert `up` or `down`; `clear` deletes the row (idempotent either way)."""
    async with maker() as session:
        if value == "clear":
            await session.execute(
                delete(ItemFeedback).where(
                    ItemFeedback.run_id == run_id, ItemFeedback.position == position
                )
            )
        else:
            row = insert(ItemFeedback).values(run_id=run_id, position=position, value=value)
            await session.execute(
                row.on_conflict_do_update(
                    index_elements=[ItemFeedback.run_id, ItemFeedback.position],
                    set_={"value": row.excluded.value, "updated_at": func.now()},
                )
            )
        await session.commit()


async def votes_for_run(maker: Sessions, run_id: uuid.UUID) -> dict[int, str]:
    async with maker() as session:
        result = await session.execute(
            select(ItemFeedback.position, ItemFeedback.value).where(ItemFeedback.run_id == run_id)
        )
        return {position: value for position, value in result.all()}


async def counts_for_runs(
    maker: Sessions, run_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, tuple[int, int]]:
    """`(up, down)` per run in one query; runs without votes map to `(0, 0)`."""
    counts = {run_id: (0, 0) for run_id in run_ids}
    if not counts:
        return counts
    up = func.count().filter(ItemFeedback.value == "up")
    down = func.count().filter(ItemFeedback.value == "down")
    async with maker() as session:
        result = await session.execute(
            select(ItemFeedback.run_id, up, down)
            .where(ItemFeedback.run_id.in_(list(counts)))
            .group_by(ItemFeedback.run_id)
        )
        for run_id, ups, downs in result.all():
            counts[run_id] = (ups, downs)
    return counts


class SqlFeedback:
    """The store the web pages read through (`app.state.feedback`); tests swap in a fake."""

    def __init__(self, maker: Sessions) -> None:
        self._maker = maker

    async def set_vote(self, run_id: uuid.UUID, position: int, value: Vote) -> None:
        await set_vote(self._maker, run_id, position, value)

    async def votes_for_run(self, run_id: uuid.UUID) -> dict[int, str]:
        return await votes_for_run(self._maker, run_id)

    async def counts_for_runs(
        self, run_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, tuple[int, int]]:
        return await counts_for_runs(self._maker, run_ids)

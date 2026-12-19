"""Acceptance checks for the vote store and its table (specs 003 and 018). Needs Postgres (CI)."""

from datetime import date

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.features.db.models import Briefing, BriefingItem, ItemFeedback
from backend.app.features.feedback.store import counts_for_runs, set_vote, votes_for_run
from backend.app.features.runs.repo import RunStore

Sessions = async_sessionmaker[AsyncSession]
DAY = date(2026, 12, 14)


@pytest.mark.db
async def test_vote_upsert_and_clear(db_sessionmaker: Sessions) -> None:
    run_id = await RunStore(db_sessionmaker).create_run(DAY, "briefing_v1")
    await set_vote(db_sessionmaker, run_id, 0, "up")
    await set_vote(db_sessionmaker, run_id, 1, "down")
    assert await votes_for_run(db_sessionmaker, run_id) == {0: "up", 1: "down"}
    await set_vote(db_sessionmaker, run_id, 0, "down")  # upsert, not a second row
    assert await votes_for_run(db_sessionmaker, run_id) == {0: "down", 1: "down"}
    await set_vote(db_sessionmaker, run_id, 0, "clear")
    await set_vote(db_sessionmaker, run_id, 0, "clear")  # clearing nothing is a no-op
    assert await votes_for_run(db_sessionmaker, run_id) == {1: "down"}
    async with db_sessionmaker() as session:
        await session.execute(text("DELETE FROM runs WHERE id = :id"), {"id": run_id})
        await session.commit()
        assert await session.scalar(text("SELECT count(*) FROM item_feedback")) == 0


@pytest.mark.db
async def test_counts_for_runs_groups_in_one_query(db_sessionmaker: Sessions) -> None:
    runs = RunStore(db_sessionmaker)
    first, second, empty = [await runs.create_run(DAY, "briefing_v1") for _ in range(3)]
    for position, value in ((0, "up"), (1, "up"), (2, "down")):
        await set_vote(db_sessionmaker, first, position, value)  # type: ignore[arg-type]
    await set_vote(db_sessionmaker, second, 0, "down")
    assert await counts_for_runs(db_sessionmaker, [first, second, empty]) == {
        first: (2, 1),
        second: (0, 1),
        empty: (0, 0),
    }
    assert await counts_for_runs(db_sessionmaker, []) == {}


@pytest.mark.db
async def test_feedback_resets_on_same_date_rerun(db_sessionmaker: Sessions) -> None:
    runs = RunStore(db_sessionmaker)
    old, new = await runs.create_run(DAY, "briefing_v1"), await runs.create_run(DAY, "briefing_v1")
    async with db_sessionmaker() as session:
        briefing = Briefing(run_id=old, briefing_date=DAY)
        briefing.items.append(
            BriefingItem(position=0, text="Do it", label="observed", priority=1, sources=["task:a"])
        )
        session.add(briefing)
        await session.commit()
    await set_vote(db_sessionmaker, old, 0, "up")
    async with db_sessionmaker() as session:  # the re-run takes over the date's briefing
        row = (await session.execute(select(Briefing))).scalar_one()
        row.run_id = new
        await session.commit()
    assert await votes_for_run(db_sessionmaker, new) == {}
    assert await votes_for_run(db_sessionmaker, old) == {0: "up"}


@pytest.mark.db
async def test_feedback_check_constraints(db_sessionmaker: Sessions) -> None:
    run_id = await RunStore(db_sessionmaker).create_run(DAY, "briefing_v1")
    for position, value in ((0, "up"), (14, "down")):  # the boundaries are accepted
        async with db_sessionmaker() as session:
            session.add(ItemFeedback(run_id=run_id, position=position, value=value))
            await session.commit()
    # Each forbidden insert has its own session, so later cases still run. Values fit
    # VARCHAR(4): the check constraint, not a length error, must be what rejects them.
    for position, value, constraint in (
        (1, "meh", "ck_item_feedback_value"),
        (1, "", "ck_item_feedback_value"),
        (-1, "up", "ck_item_feedback_position"),
        (15, "up", "ck_item_feedback_position"),
    ):
        async with db_sessionmaker() as session:
            session.add(ItemFeedback(run_id=run_id, position=position, value=value))
            with pytest.raises(IntegrityError, match=constraint) as caught:
                await session.commit()
            assert caught.value.orig.__class__.__name__ == "CheckViolation"
    async with db_sessionmaker() as session:  # (run_id, position) is the key
        session.add(ItemFeedback(run_id=run_id, position=0, value="down"))
        with pytest.raises(IntegrityError, match="item_feedback_pkey") as caught:
            await session.commit()
        assert caught.value.orig.__class__.__name__ == "UniqueViolation"

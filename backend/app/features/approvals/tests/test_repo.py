"""Acceptance checks for stored proposals in specs/014-approvals.md."""

import json
import uuid
from datetime import UTC, date, datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.features.approvals.repo import (
    end_of_day,
    expire_for_run,
    expire_superseded,
    insert_proposals,
    list_for_run,
)
from backend.app.features.briefing.schema import Briefing, Proposal, Source
from backend.app.features.briefing.store import SqlBriefingStore
from backend.app.features.briefing.tests.fakes import RUN_DATE, reply
from backend.app.features.db.models import ActionProposal, Task
from backend.app.features.runs.repo import RunStore

Sessions = async_sessionmaker[AsyncSession]
TZ = "Europe/London"
LONG_AGO = datetime(2026, 12, 1, tzinfo=UTC)
NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


def _proposal(kind: str = "create_task", title: str = "Book the room") -> dict[str, Any]:
    args: dict[str, Any] = {"title": title}
    if kind == "remember":
        args = {"line": title}
    return {
        "kind": kind,
        "args": args,
        "reason": "Because the report needs it",
        "sources": [{"kind": "task", "id": "t1"}],
    }


def _briefing(*proposals: dict[str, Any], day: date = RUN_DATE) -> Briefing:
    data = json.loads(reply(day=day))
    data["proposals"] = list(proposals)
    return Briefing.model_validate(data)


def _proposals(*proposals: dict[str, Any]) -> list[Proposal]:
    return _briefing(*proposals).proposals


async def _statuses(maker: Sessions, run_id: uuid.UUID) -> dict[int, str]:
    async with maker() as session:
        rows = await session.execute(
            select(ActionProposal.position, ActionProposal.status).where(
                ActionProposal.run_id == run_id
            )
        )
        return {position: status for position, status in rows}


def test_end_of_day_is_local_midnight_after_the_date() -> None:
    expected = datetime(2027, 3, 29, 0, 0, tzinfo=ZoneInfo(TZ))
    assert end_of_day(date(2027, 3, 28), TZ) == expected
    assert end_of_day(date(2027, 3, 28), TZ).utcoffset() is not None


@pytest.mark.db
async def test_insert_proposals_idempotent_per_run(db_sessionmaker: Sessions) -> None:
    run_id = await RunStore(db_sessionmaker).create_run(RUN_DATE, "v1")
    proposals = _proposals(_proposal(), _proposal("remember", "Prefer mornings"))
    expires = end_of_day(RUN_DATE, TZ)
    for _ in range(2):
        async with db_sessionmaker() as session:
            await insert_proposals(session, run_id, RUN_DATE, proposals, expires)
            await session.commit()
    async with db_sessionmaker() as session:
        assert await session.scalar(select(func.count()).select_from(ActionProposal)) == 2
    views = await list_for_run(db_sessionmaker, run_id, NOW)
    assert [(v.position, v.kind, v.status) for v in views] == [
        (0, "create_task", "proposed"),
        (1, "remember", "proposed"),
    ]
    assert views[0].args == {"title": "Book the room", "priority": 2}
    assert views[0].sources == [Source(kind="task", id="t1")]
    assert views[0].expires_at == expires


@pytest.mark.db
async def test_replacement_expires_proposed_and_approved_keeps_executed(
    db_sessionmaker: Sessions,
) -> None:
    runs = RunStore(db_sessionmaker)
    store = SqlBriefingStore(db_sessionmaker, tz=TZ)
    first, second = await runs.create_run(RUN_DATE, "v1"), await runs.create_run(RUN_DATE, "v1")
    three = [_proposal(title=f"Task {n}") for n in range(3)]
    await store.save(first, _briefing(*three))
    async with db_sessionmaker() as session:
        for position, status in ((1, "approved"), (2, "executed")):
            await session.execute(
                update(ActionProposal)
                .where(ActionProposal.run_id == first, ActionProposal.position == position)
                .values(status=status)
            )
        await session.commit()
    await store.save(second, _briefing(_proposal(title="Fresh")))
    assert await _statuses(db_sessionmaker, first) == {0: "expired", 1: "expired", 2: "executed"}
    assert await _statuses(db_sessionmaker, second) == {0: "proposed"}


@pytest.mark.db
async def test_expire_helpers_are_scoped_and_never_commit(db_sessionmaker: Sessions) -> None:
    runs = RunStore(db_sessionmaker)
    mine, other = await runs.create_run(RUN_DATE, "v1"), await runs.create_run(RUN_DATE, "v1")
    expires = end_of_day(RUN_DATE, TZ)
    async with db_sessionmaker() as session:
        for run_id in (mine, other):
            await insert_proposals(session, run_id, RUN_DATE, _proposals(_proposal()), expires)
        assert await expire_superseded(session, RUN_DATE, mine) == 1
        assert await expire_for_run(session, mine) == 1
        await session.rollback()
    assert await _statuses(db_sessionmaker, mine) == {}  # nothing was committed


@pytest.mark.db
async def test_save_stores_original_positions(db_sessionmaker: Sessions) -> None:
    run_id = await RunStore(db_sessionmaker).create_run(RUN_DATE, "v1")
    store = SqlBriefingStore(db_sessionmaker, tz=TZ)
    await store.save(run_id, _briefing(_proposal("remember", "Prefer mornings")), "published", [1])
    assert await _statuses(db_sessionmaker, run_id) == {1: "proposed"}


@pytest.mark.db
async def test_discard_expires_proposals(db_sessionmaker: Sessions) -> None:
    runs = RunStore(db_sessionmaker)
    store = SqlBriefingStore(db_sessionmaker, tz=TZ)
    run_id = await runs.create_run(RUN_DATE, "v1")
    await store.save(run_id, _briefing(_proposal(), _proposal(title="Two")), "needs_review")
    held = await store.latest_for(RUN_DATE)
    assert held is not None
    assert await store.review(held.id, run_id, "discard", RUN_DATE) == "changed"
    assert await _statuses(db_sessionmaker, run_id) == {0: "expired", 1: "expired"}


@pytest.mark.db
async def test_publish_leaves_proposals_proposed(db_sessionmaker: Sessions) -> None:
    runs = RunStore(db_sessionmaker)
    store = SqlBriefingStore(db_sessionmaker, tz=TZ)
    run_id = await runs.create_run(RUN_DATE, "v1")
    await store.save(run_id, _briefing(_proposal()), "needs_review")
    held = await store.latest_for(RUN_DATE)
    assert held is not None
    assert await store.review(held.id, run_id, "publish", RUN_DATE) == "changed"
    assert await _statuses(db_sessionmaker, run_id) == {0: "proposed"}


@pytest.mark.db
async def test_expiry_is_end_of_day_in_briefing_tz(db_sessionmaker: Sessions) -> None:
    day = date(2027, 3, 28)  # the clocks go forward at 01:00 that night
    assert end_of_day(day, TZ) == datetime(2027, 3, 29, 0, 0, tzinfo=ZoneInfo(TZ))
    run_id = await RunStore(db_sessionmaker).create_run(day, "v1")
    await SqlBriefingStore(db_sessionmaker, tz=TZ).save(run_id, _briefing(_proposal(), day=day))
    before = datetime(2027, 3, 28, 22, 59, tzinfo=UTC)
    after = datetime(2027, 3, 28, 23, 0, tzinfo=UTC)
    assert (await list_for_run(db_sessionmaker, run_id, before))[0].effective_status == "proposed"
    view = (await list_for_run(db_sessionmaker, run_id, after))[0]
    assert (view.status, view.effective_status) == ("proposed", "expired")


@pytest.mark.db
async def test_effective_status_leaves_final_states_alone(db_sessionmaker: Sessions) -> None:
    run_id = await RunStore(db_sessionmaker).create_run(RUN_DATE, "v1")
    async with db_sessionmaker() as session:
        await insert_proposals(session, run_id, RUN_DATE, _proposals(_proposal()), LONG_AGO)
        await session.execute(update(ActionProposal).values(status="executed"))
        await session.commit()
    assert (await list_for_run(db_sessionmaker, run_id, NOW))[0].effective_status == "executed"


@pytest.mark.db
async def test_proposals_never_execute_without_approval(db_sessionmaker: Sessions) -> None:
    run_id = await RunStore(db_sessionmaker).create_run(RUN_DATE, "v1")
    store = SqlBriefingStore(db_sessionmaker, tz=TZ)
    await store.save(run_id, _briefing(_proposal("create_task", "Book the room")))
    async with db_sessionmaker() as session:
        assert (await session.scalars(select(Task))).all() == []
    assert await _statuses(db_sessionmaker, run_id) == {0: "proposed"}

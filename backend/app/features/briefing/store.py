"""Briefing persistence: one briefing per date, replaced by a later run (spec 010).

Nothing here logs briefing text (standing rule 2).
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal, Protocol

from sqlalchemy import Select, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.features.approvals.repo import (
    end_of_day,
    expire_for_run,
    expire_superseded,
    insert_proposals,
)
from backend.app.features.briefing.schema import Briefing, Source
from backend.app.features.db.models import Briefing as BriefingRow
from backend.app.features.db.models import BriefingItem as BriefingItemRow
from backend.app.features.db.models import Run

BriefingStatus = Literal["published", "needs_review", "discarded"]
ReviewAction = Literal["publish", "discard"]
ReviewOutcome = Literal["changed", "already_reviewed", "replaced", "expired", "not_found"]
_REVIEW_STATUS: dict[ReviewAction, BriefingStatus] = {
    "publish": "published",
    "discard": "discarded",
}


class BriefingStore(Protocol):
    async def save(
        self,
        run_id: uuid.UUID,
        briefing: Briefing,
        status: BriefingStatus = "published",
        proposal_positions: Sequence[int] | None = None,
    ) -> None:
        """`proposal_positions[i]` is the original reply index of `briefing.proposals[i]`
        (default 0, 1, ...): drops never renumber the survivors."""
        ...


@dataclass(frozen=True)
class BriefingItemView:
    position: int
    text: str
    label: str
    priority: int
    sources: list[Source]


@dataclass(frozen=True)
class BriefingView:
    id: uuid.UUID
    run_id: uuid.UUID
    briefing_date: date
    created_at: datetime
    items: list[BriefingItemView]
    degraded: bool  # the run read some inputs as empty (`runs.degraded`)
    status: str  # published | needs_review | discarded


def _source_key(source: Source) -> str:
    return f"{source.kind}:{source.id}"


def _source(key: str) -> Source:
    kind, _, source_id = key.partition(":")
    return Source.model_validate({"kind": kind, "id": source_id})


def _view(row: BriefingRow, degraded: bool) -> BriefingView:
    return BriefingView(
        id=row.id,
        run_id=row.run_id,
        briefing_date=row.briefing_date,
        created_at=row.created_at,
        items=[
            BriefingItemView(
                position=item.position,
                text=item.text,
                label=item.label,
                priority=item.priority,
                sources=[_source(key) for key in item.sources],
            )
            for item in row.items
        ],
        degraded=degraded,
        status=row.status,
    )


def _with_degraded() -> Select[BriefingRow, bool]:
    return select(BriefingRow, Run.degraded).join(Run, Run.id == BriefingRow.run_id)


class SqlBriefingStore:
    """Wraps a sessionmaker; every method uses one short session."""

    def __init__(
        self, sessionmaker: async_sessionmaker[AsyncSession], *, tz: str = "Europe/London"
    ) -> None:
        self._sessionmaker = sessionmaker
        self._tz = tz

    async def save(
        self,
        run_id: uuid.UUID,
        briefing: Briefing,
        status: BriefingStatus = "published",
        proposal_positions: Sequence[int] | None = None,
    ) -> None:
        row = insert(BriefingRow).values(
            id=uuid.uuid4(), run_id=run_id, briefing_date=briefing.date, status=status
        )
        # A different run for the same date takes the row over, with its own status and no
        # review time; the same run is a no-op.
        upsert = row.on_conflict_do_update(
            constraint="uq_briefings_briefing_date",
            set_={
                "run_id": row.excluded.run_id,
                "created_at": func.now(),
                "status": row.excluded.status,
                "reviewed_at": None,
            },
            where=BriefingRow.run_id != row.excluded.run_id,
        ).returning(BriefingRow.id)
        async with self._sessionmaker() as session:
            briefing_id = await session.scalar(upsert)
            if briefing_id is None:
                await session.rollback()
                return
            await session.execute(
                delete(BriefingItemRow).where(BriefingItemRow.briefing_id == briefing_id)
            )
            session.add_all(
                BriefingItemRow(
                    briefing_id=briefing_id,
                    position=position,
                    text=item.text,
                    label=item.label,
                    priority=item.priority,
                    sources=[_source_key(s) for s in item.sources],
                )
                for position, item in enumerate(briefing.items)
            )
            # Same transaction: the proposals of the briefing this one replaces expire with it.
            await insert_proposals(
                session,
                run_id,
                briefing.date,
                briefing.proposals,
                end_of_day(briefing.date, self._tz),
                positions=proposal_positions,
            )
            await expire_superseded(session, briefing.date, run_id)
            await session.commit()

    async def review(
        self, briefing_id: uuid.UUID, run_id: uuid.UUID, action: ReviewAction, today: date
    ) -> ReviewOutcome:
        """Publish or discard a held briefing, only if it is still this run's, held and today's."""
        change = (
            update(BriefingRow)
            .where(
                BriefingRow.id == briefing_id,
                BriefingRow.run_id == run_id,
                BriefingRow.briefing_date == today,
                BriefingRow.status == "needs_review",
            )
            .values(status=_REVIEW_STATUS[action], reviewed_at=func.now())
            .returning(BriefingRow.id)
        )
        async with self._sessionmaker() as session:
            if await session.scalar(change) is not None:
                if action == "discard":
                    await expire_for_run(session, run_id)
                await session.commit()
                return "changed"
            await session.rollback()
            current = (
                await session.execute(
                    select(BriefingRow.run_id, BriefingRow.briefing_date).where(
                        BriefingRow.id == briefing_id
                    )
                )
            ).one_or_none()
        if current is None:
            return "not_found"
        if current.run_id != run_id:
            return "replaced"
        if current.briefing_date != today:
            return "expired"
        # Same run but no longer held covers both "reviewed already" and "never held"
        # (published straight away): either way it is a 409 and nothing changed.
        return "already_reviewed"

    async def latest_for(self, day: date) -> BriefingView | None:
        async with self._sessionmaker() as session:
            found = (
                await session.execute(_with_degraded().where(BriefingRow.briefing_date == day))
            ).one_or_none()
            return _view(found[0], found[1]) if found is not None else None

    async def latest(self) -> BriefingView | None:
        """The newest published briefing; held and discarded ones are not shown."""
        async with self._sessionmaker() as session:
            found = (
                await session.execute(
                    _with_degraded()
                    .where(BriefingRow.status == "published")
                    .order_by(BriefingRow.briefing_date.desc())
                    .limit(1)
                )
            ).first()
            return _view(found[0], found[1]) if found is not None else None


class MemoryBriefingStore:
    """In-memory store for tests and evals, with the same upsert rules."""

    def __init__(self) -> None:
        self.saved: dict[date, tuple[uuid.UUID, Briefing, BriefingStatus]] = {}
        # Original reply positions of the saved briefing's proposals, one per proposal.
        self.proposal_positions: dict[date, list[int]] = {}

    async def save(
        self,
        run_id: uuid.UUID,
        briefing: Briefing,
        status: BriefingStatus = "published",
        proposal_positions: Sequence[int] | None = None,
    ) -> None:
        current = self.saved.get(briefing.date)
        if current is not None and current[0] == run_id:
            return
        self.saved[briefing.date] = (run_id, briefing.model_copy(deep=True), status)
        self.proposal_positions[briefing.date] = (
            list(range(len(briefing.proposals)))
            if proposal_positions is None
            else list(proposal_positions)
        )

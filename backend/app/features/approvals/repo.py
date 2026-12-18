"""Stored action proposals: insert, expire and read (spec 014).

Nothing here executes a proposal, and nothing logs a reason or args (standing rule 2).
Writers take a session and never commit: the caller owns the transaction.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.features.briefing.schema import Proposal, Source, canonical_args
from backend.app.features.db.models import ActionExecution, ActionProposal

ProposalStatus = Literal[
    "proposed", "approved", "executed", "failed", "unknown", "rejected", "expired"
]
_LIVE = ("proposed", "approved")


@dataclass(frozen=True)
class ProposalView:
    id: uuid.UUID
    run_id: uuid.UUID
    position: int
    kind: str
    args: dict[str, Any]
    reason: str
    sources: list[Source]
    status: str
    effective_status: str  # `expired` once `expires_at` has passed on a live proposal
    error_code: str | None
    expires_at: datetime
    created_at: datetime
    decided_at: datetime | None


@dataclass(frozen=True)
class ExecutionEntry:
    action: str  # apply | undo
    status: str
    error_code: str | None
    created_at: datetime
    finished_at: datetime | None


@dataclass(frozen=True)
class AuditEntry:
    """Ids, states, codes and timestamps of one proposal: never its reason or args."""

    proposal_id: uuid.UUID
    kind: str
    status: str
    error_code: str | None
    created_at: datetime
    decided_at: datetime | None
    executions: list[ExecutionEntry]


def end_of_day(day: date, tz: str) -> datetime:
    """Local midnight starting the day after `day`, timezone-aware."""
    return datetime.combine(day + timedelta(days=1), time.min, tzinfo=ZoneInfo(tz))


def _source_key(source: Source) -> str:
    return f"{source.kind}:{source.id}"


def _source(key: str) -> Source:
    kind, _, source_id = key.partition(":")
    return Source.model_validate({"kind": kind, "id": source_id})


async def insert_proposals(
    session: AsyncSession,
    run_id: uuid.UUID,
    briefing_date: date,
    proposals: Sequence[Proposal],
    expires_at: datetime,
    *,
    positions: Sequence[int] | None = None,
) -> None:
    """Store proposals as `proposed`. `positions` are their original indexes in the model's
    reply (default: 0, 1, ...); a row that already exists for (run, position) is kept."""
    if not proposals:
        return
    slots = list(range(len(proposals))) if positions is None else list(positions)
    if len(slots) != len(proposals):
        raise ValueError("one position per proposal")
    rows = [
        {
            "id": uuid.uuid4(),
            "run_id": run_id,
            "briefing_date": briefing_date,
            "position": position,
            "kind": proposal.kind,
            "args": canonical_args(proposal),
            "reason": proposal.reason,
            "sources": [_source_key(s) for s in proposal.sources],
            "expires_at": expires_at,
        }
        for position, proposal in zip(slots, proposals, strict=True)
    ]
    await session.execute(
        insert(ActionProposal)
        .values(rows)
        .on_conflict_do_nothing(index_elements=["run_id", "position"])
    )


async def expire_superseded(
    session: AsyncSession, briefing_date: date, keep_run_id: uuid.UUID
) -> int:
    """Expire the live proposals of every other run for that date."""
    result = await session.execute(
        update(ActionProposal)
        .where(
            ActionProposal.briefing_date == briefing_date,
            ActionProposal.run_id != keep_run_id,
            ActionProposal.status.in_(_LIVE),
        )
        .values(status="expired")
    )
    return int(result.rowcount)  # type: ignore[attr-defined]


async def expire_for_run(session: AsyncSession, run_id: uuid.UUID) -> int:
    """Expire the run's `proposed` proposals (a discarded briefing)."""
    result = await session.execute(
        update(ActionProposal)
        .where(ActionProposal.run_id == run_id, ActionProposal.status == "proposed")
        .values(status="expired")
    )
    return int(result.rowcount)  # type: ignore[attr-defined]


async def list_for_run(
    maker: async_sessionmaker[AsyncSession], run_id: uuid.UUID, now: datetime
) -> list[ProposalView]:
    async with maker() as session:
        rows = (
            await session.scalars(
                select(ActionProposal)
                .where(ActionProposal.run_id == run_id)
                .order_by(ActionProposal.position)
            )
        ).all()
    return [
        ProposalView(
            id=r.id,
            run_id=r.run_id,
            position=r.position,
            kind=r.kind,
            args=dict(r.args),
            reason=r.reason,
            sources=[_source(key) for key in r.sources],
            status=r.status,
            effective_status="expired" if r.status in _LIVE and now >= r.expires_at else r.status,
            error_code=r.error_code,
            expires_at=r.expires_at,
            created_at=r.created_at,
            decided_at=r.decided_at,
        )
        for r in rows
    ]


async def audit_for_run(
    maker: async_sessionmaker[AsyncSession], run_id: uuid.UUID
) -> list[AuditEntry]:
    """Every proposal of the run with its apply and undo rows (the run page's audit trail)."""
    async with maker() as session:
        proposals = (
            await session.execute(
                select(
                    ActionProposal.id,
                    ActionProposal.kind,
                    ActionProposal.status,
                    ActionProposal.error_code,
                    ActionProposal.created_at,
                    ActionProposal.decided_at,
                )
                .where(ActionProposal.run_id == run_id)
                .order_by(ActionProposal.position)
            )
        ).all()
        executions = (
            await session.execute(
                select(
                    ActionExecution.proposal_id,
                    ActionExecution.action,
                    ActionExecution.status,
                    ActionExecution.error_code,
                    ActionExecution.created_at,
                    ActionExecution.finished_at,
                )
                .join(ActionProposal, ActionProposal.id == ActionExecution.proposal_id)
                .where(ActionProposal.run_id == run_id)
                .order_by(ActionExecution.created_at, ActionExecution.action)
            )
        ).all()
    by_proposal: dict[uuid.UUID, list[ExecutionEntry]] = {}
    for e in executions:
        by_proposal.setdefault(e.proposal_id, []).append(
            ExecutionEntry(e.action, e.status, e.error_code, e.created_at, e.finished_at)
        )
    return [
        AuditEntry(
            proposal_id=p.id,
            kind=p.kind,
            status=p.status,
            error_code=p.error_code,
            created_at=p.created_at,
            decided_at=p.decided_at,
            executions=by_proposal.get(p.id, []),
        )
        for p in proposals
    ]

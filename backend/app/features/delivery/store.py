"""The `deliveries` table: claim, re-lock and settle one row (spec 017, carry C2).

A row is keyed (run_id, channel, kind) and moves `pending -> sent | failed | unknown`.
The claim (`attempts + 1`, still `pending`) is committed before the send. The sender then
re-locks the row with `FOR UPDATE SKIP LOCKED` and holds that lock for the whole send, so a
row another sender holds is skipped as in flight. An unlocked `pending` row with
`attempts > 0` means its sender crashed after claiming: it becomes `unknown` and is never
sent again by itself. `reconcile_orphans` settles every such row at app start and before
the CLI delivers, never when a run page opens; `claim` settles one when the same row is
delivered again. Only ids, codes and counts are stored (standing rule 2).
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.features.db.models import Delivery

Sessions = async_sessionmaker[AsyncSession]
RETRYABLE = ("failed", "unknown")
SENDER_LOST = "sender_lost"


def is_retryable(status: str, attempts: int) -> bool:
    """`failed`, `unknown`, or a claimed `pending` row (only retried if no sender holds it)."""
    return status in RETRYABLE or (status == "pending" and attempts > 0)


@dataclass(frozen=True)
class DeliveryView:
    """One row as the run page shows it: codes and times, never message text."""

    id: uuid.UUID
    run_id: uuid.UUID
    channel: str
    kind: str
    status: str
    attempts: int
    error_code: str | None
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None

    @property
    def can_retry(self) -> bool:
        return is_retryable(self.status, self.attempts)

    @property
    def may_have_sent(self) -> bool:
        """The message may already be out, so a Retry could send it twice."""
        return self.status == "unknown" or (self.status == "pending" and self.attempts > 0)


@dataclass(frozen=True)
class Claim:
    """What phase 1 decided. `claimed` means this caller must now send the row."""

    outcome: Literal["claimed", "in_flight", "settled", "reconciled"]
    delivery_id: uuid.UUID | None = None
    status: str | None = None
    code: str | None = None
    attempts: int = 0


def _view(row: Delivery) -> DeliveryView:
    return DeliveryView(
        id=row.id,
        run_id=row.run_id,
        channel=row.channel,
        kind=row.kind,
        status=row.status,
        attempts=row.attempts,
        error_code=row.error_code,
        created_at=row.created_at,
        updated_at=row.updated_at,
        finished_at=row.finished_at,
    )


async def claim(
    maker: Sessions, run_id: uuid.UUID, channel: str, kind: str, now: datetime
) -> Claim:
    """Phase 1: create the row if missing, then claim, reconcile or report it."""
    async with maker() as session:
        await session.execute(
            insert(Delivery)
            .values(
                id=uuid.uuid4(),
                run_id=run_id,
                channel=channel,
                kind=kind,
                status="pending",
                attempts=0,
            )
            .on_conflict_do_nothing(constraint="uq_deliveries_run_channel_kind")
        )
        row = await session.scalar(
            select(Delivery)
            .where(Delivery.run_id == run_id, Delivery.channel == channel, Delivery.kind == kind)
            .with_for_update(skip_locked=True)
        )
        if row is None:  # another sender holds the row lock: it is sending right now
            await session.rollback()
            return Claim("in_flight")
        delivery_id, status, attempts = row.id, row.status, row.attempts
        if status == "pending" and attempts == 0:
            row.attempts = 1
            await session.commit()
            return Claim("claimed", delivery_id, "pending", None, 1)
        if status == "pending":  # unlocked and claimed before: its sender crashed
            row.status, row.error_code, row.finished_at = "unknown", SENDER_LOST, now
            await session.commit()
            return Claim("reconciled", delivery_id, "unknown", SENDER_LOST, attempts)
        code = row.error_code
        await session.rollback()
        return Claim("settled", delivery_id, status, code, attempts)


async def reconcile_orphans(maker: Sessions, now: datetime | None = None) -> int:
    """Settle every `pending` row whose sender is gone: claimed (`attempts > 0`) and not
    locked. `SKIP LOCKED` leaves rows a live sender holds alone. Returns how many it settled.
    """
    settled_at = now or datetime.now(UTC)
    async with maker() as session:
        orphans = (
            await session.scalars(
                select(Delivery)
                .where(Delivery.status == "pending", Delivery.attempts > 0)
                .with_for_update(skip_locked=True)
            )
        ).all()
        for row in orphans:
            row.status, row.error_code, row.finished_at = "unknown", SENDER_LOST, settled_at
        await session.commit()
        return len(orphans)


async def lock_pending(session: AsyncSession, delivery_id: uuid.UUID) -> Delivery | None:
    """Phase 2: re-lock the claimed row for the send. None when another sender holds it."""
    row: Delivery | None = await session.scalar(
        select(Delivery).where(Delivery.id == delivery_id).with_for_update(skip_locked=True)
    )
    return row


async def get(maker: Sessions, delivery_id: uuid.UUID) -> DeliveryView | None:
    async with maker() as session:
        row = await session.get(Delivery, delivery_id)
        return _view(row) if row is not None else None


async def reclaim_for_retry(
    maker: Sessions, delivery_id: uuid.UUID
) -> Literal["claimed", "not_found", "in_flight", "not_retryable"]:
    """The explicit Retry: a `failed`, `unknown` or orphaned `pending` row (claimed, and the
    lock below proves no sender holds it) back to `pending` with `attempts + 1`, committed
    before the send (the same claim the automatic path makes)."""
    async with maker() as session:
        row = await session.scalar(
            select(Delivery).where(Delivery.id == delivery_id).with_for_update(skip_locked=True)
        )
        if row is None:
            found = await session.scalar(select(Delivery.id).where(Delivery.id == delivery_id))
            await session.rollback()
            return "not_found" if found is None else "in_flight"
        if not is_retryable(row.status, row.attempts):
            await session.rollback()
            return "not_retryable"
        row.status, row.error_code, row.finished_at = "pending", None, None
        row.attempts = row.attempts + 1
        await session.commit()
        return "claimed"


async def for_run(maker: Sessions, run_id: uuid.UUID) -> list[DeliveryView]:
    async with maker() as session:
        found = await session.scalars(
            select(Delivery)
            .where(Delivery.run_id == run_id)
            .order_by(Delivery.created_at, Delivery.channel, Delivery.kind)
        )
        return [_view(row) for row in found.all()]


async def summaries(maker: Sessions, run_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, str]:
    """`channel kind status` for every row, grouped per run, in one query."""
    if not run_ids:
        return {}
    async with maker() as session:
        found = await session.execute(
            select(Delivery.run_id, Delivery.channel, Delivery.kind, Delivery.status)
            .where(Delivery.run_id.in_(list(run_ids)))
            .order_by(Delivery.run_id, Delivery.channel, Delivery.kind)
        )
        parts: dict[uuid.UUID, list[str]] = {}
        for run_id, channel, kind, status in found.all():
            parts.setdefault(run_id, []).append(f"{channel} {kind} {status}")
    return {run_id: ", ".join(items) for run_id, items in parts.items()}

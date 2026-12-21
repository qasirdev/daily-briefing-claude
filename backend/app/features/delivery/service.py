"""Deliver a run's briefing (or a held briefing's notice) to the configured channels (spec 017).

`deliver_for_run` is idempotent per (run, channel, kind) row and never raises to its caller:
a failed delivery never changes the briefing, the run status or the verdict. A send is
retried at most twice, only while the message was not handed over; after the handover a
failure is `unknown` and only an explicit human Retry sends it again. Step details and logs
hold codes only (`delivery:<channel>:<status>`), never message text (standing rule 2).
"""

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import select

from backend.app.features.briefing.store import BriefingView, SqlBriefingStore
from backend.app.features.db.models import Delivery, Run
from backend.app.features.db.session import DB_CONNECTION_ERRORS
from backend.app.features.delivery import store
from backend.app.features.delivery.channels import Channel, DeliveryError
from backend.app.features.delivery.render import Kind, render_email, render_slack
from backend.app.features.delivery.store import (
    SENDER_LOST,
    DeliveryView,
    Sessions,
    is_retryable,
)
from backend.app.features.runs.repo import RunStore
from backend.app.features.runs.tracing import StepStatus

__all__ = ["DeliveryResult", "DeliveryService", "DeliveryView", "deliver_for_run"]

MAX_ATTEMPTS = 3  # the first send plus at most 2 retries
BACKOFF_S = (1.0, 2.0)
REQUIRED_STATUS: dict[str, str] = {"briefing": "published", "notice": "needs_review"}
STEP_STATUS: dict[str, StepStatus] = {"sent": "ok", "failed": "error", "unknown": "unknown"}

Sleep = Callable[[float], Awaitable[None]]
Clock = Callable[[], datetime]
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class DeliveryResult:
    """`status`: sent | failed | unknown (the row's state), in_flight (another sender holds
    the row), replaced (a later run owns the date), skipped (the briefing is not in the state
    this kind needs). `repeat`: the row was already settled, so nothing was sent now."""

    channel: str
    kind: str
    status: str
    code: str | None = None
    attempts: int = 0
    delivery_id: uuid.UUID | None = None
    repeat: bool = False


def _utc_now() -> datetime:
    return datetime.now(UTC)


def render_for(channel: Channel, view: BriefingView, kind: Kind) -> Any:
    return render_email(view, kind) if channel.name == "email" else render_slack(view, kind)


async def send_with_retries(
    channel: Channel, payload: Any, sleep: Sleep
) -> tuple[str, str | None, int]:
    """(status, code, tries). Retries only a retriable failure from before the handover,
    after 1 s then 2 s (or the server's capped Retry-After)."""
    tries = 0
    while True:
        tries += 1
        try:
            await channel.send(payload)
            return "sent", None, tries
        except DeliveryError as err:
            if err.handed_over:
                return "unknown", err.code, tries
            if not err.retriable or tries >= MAX_ATTEMPTS:
                return "failed", err.code, tries
            delay = err.retry_after if err.retry_after is not None else BACKOFF_S[tries - 1]
        except Exception:  # a bug or unexpected error inside the channel: it may have sent
            log.warning("delivery_send_error")
            return "unknown", "send_error", tries
        await sleep(delay)


async def send_claimed(
    maker: Sessions,
    delivery_id: uuid.UUID,
    channel: Channel,
    payload: Any,
    *,
    sleep: Sleep = asyncio.sleep,
    now: Clock = _utc_now,
) -> DeliveryResult:
    """Phase 2: re-lock the claimed row (`FOR UPDATE SKIP LOCKED`), hold the lock for the
    whole send, then record the outcome. A row that is no longer `pending` (reconciled by
    another process) is not sent."""
    kind = ""
    outcome: tuple[str, str | None] | None = None
    try:
        async with maker() as session:
            row = await store.lock_pending(session, delivery_id)
            if row is None:
                held = await session.scalar(select(Delivery.kind).where(Delivery.id == delivery_id))
                await session.rollback()
                return DeliveryResult(channel.name, held or "", "in_flight", None, 0, delivery_id)
            kind, status, attempts = row.kind, row.status, row.attempts
            if status != "pending":
                settled = DeliveryResult(
                    row.channel, kind, status, row.error_code, attempts, delivery_id, repeat=True
                )
                await session.rollback()
                return settled
            sent, code, tries = await send_with_retries(channel, payload, sleep)
            outcome = (sent, code)
            attempts += tries - 1  # the claim already counted the first try
            row.status, row.error_code, row.attempts, row.finished_at = sent, code, attempts, now()
            await session.commit()  # releases the row lock
            return DeliveryResult(channel.name, kind, sent, code, attempts, delivery_id)
    except DB_CONNECTION_ERRORS:
        # The row stays `pending` with attempts > 0, so it is reconciled to `unknown` later.
        if outcome is None:
            return DeliveryResult(channel.name, kind, "failed", "db_unavailable", 0, delivery_id)
        return DeliveryResult(channel.name, kind, "unknown", "commit_unknown", 0, delivery_id)


async def _current_view(
    maker: Sessions, run_id: uuid.UUID
) -> tuple[Literal["none", "replaced", "current"], BriefingView | None]:
    """`none`: nothing to deliver (unknown or blocked run, no briefing). `replaced`: a later
    run of the same date owns the briefing. `current`: this run's briefing."""
    async with maker() as session:
        run = (
            await session.execute(select(Run.run_date, Run.verdict).where(Run.id == run_id))
        ).one_or_none()
    if run is None or run.verdict == "block":
        return "none", None
    view = await SqlBriefingStore(maker).latest_for(run.run_date)
    if view is None:
        return "none", None
    if view.run_id != run_id:
        return "replaced", None
    return "current", view


async def _record_step(
    maker: Sessions, run_id: uuid.UUID, result: DeliveryResult, started: datetime, now: Clock
) -> None:
    detail: dict[str, int | str | float] = {
        "code": f"delivery:{result.channel}:{result.status}",
        "kind": result.kind,
        "attempts": result.attempts,
    }
    if result.code:
        detail["error"] = result.code
    try:
        await RunStore(maker).record_step(
            run_id, "deliver", STEP_STATUS.get(result.status, "ok"), started, now(), detail
        )
    except Exception:  # best effort: the deliveries row is the record that matters
        log.warning("delivery_step_not_recorded")


async def _deliver_one(
    maker: Sessions,
    run_id: uuid.UUID,
    channel: Channel,
    view: BriefingView,
    kind: Kind,
    now: Clock,
    sleep: Sleep,
) -> DeliveryResult:
    try:  # before the claim: a render error must not leave a claimed row nothing was sent for
        payload = render_for(channel, view, kind)
    except Exception:
        log.warning("delivery_render_error")
        return DeliveryResult(channel.name, kind, "failed", "render_error")
    try:
        claimed = await store.claim(maker, run_id, channel.name, kind, now())
    except DB_CONNECTION_ERRORS:
        return DeliveryResult(channel.name, kind, "failed", "db_unavailable")
    if claimed.outcome == "in_flight":
        return DeliveryResult(channel.name, kind, "in_flight")
    if claimed.outcome == "reconciled":
        return DeliveryResult(
            channel.name, kind, "unknown", SENDER_LOST, claimed.attempts, claimed.delivery_id
        )
    if claimed.outcome == "settled" or claimed.delivery_id is None:
        return DeliveryResult(
            channel.name,
            kind,
            claimed.status or "unknown",
            claimed.code,
            claimed.attempts,
            claimed.delivery_id,
            repeat=True,
        )
    return await send_claimed(maker, claimed.delivery_id, channel, payload, sleep=sleep, now=now)


async def deliver_for_run(
    maker: Sessions,
    run_id: uuid.UUID,
    channels: Sequence[Channel],
    *,
    kind: Kind,
    now: Clock = _utc_now,
    sleep: Sleep = asyncio.sleep,
) -> list[DeliveryResult]:
    """Deliver `kind` for this run to each channel, in order. Never raises."""
    if not channels:
        return []
    try:
        state, view = await _current_view(maker, run_id)
    except DB_CONNECTION_ERRORS:
        log.warning("delivery_db_unavailable")
        return [DeliveryResult(c.name, kind, "failed", "db_unavailable") for c in channels]
    except Exception:
        log.warning("delivery_error")
        return [DeliveryResult(c.name, kind, "failed", "internal_error") for c in channels]
    if state == "none":
        return []
    results: list[DeliveryResult] = []
    for channel in channels:
        started = now()
        if state == "replaced" or view is None:
            result = DeliveryResult(channel.name, kind, "replaced")
        elif view.status != REQUIRED_STATUS[kind]:
            result = DeliveryResult(channel.name, kind, "skipped")
        else:
            try:
                result = await _deliver_one(maker, run_id, channel, view, kind, now, sleep)
            except Exception:  # a claim may be committed and a send may have happened
                log.warning("delivery_error")
                result = DeliveryResult(channel.name, kind, "unknown", "internal_error")
        await _record_step(maker, run_id, result, started, now)
        results.append(result)
    return results


@dataclass(frozen=True)
class RetryStart:
    """The Retry route's synchronous half. `claimed`: the row is `pending` again and
    `finish_retry` sends `payload` in the background."""

    outcome: Literal[
        "claimed", "not_found", "in_flight", "not_retryable", "replaced", "not_configured"
    ]
    run_id: uuid.UUID | None = None
    delivery_id: uuid.UUID | None = None
    channel: Channel | None = None
    payload: Any = None


class DeliveryService:
    """What the web process uses (`app.state.deliveries`): Publish, Retry and the run pages."""

    def __init__(
        self,
        maker: Sessions,
        channels: Sequence[Channel],
        *,
        sleep: Sleep = asyncio.sleep,
        now: Clock = _utc_now,
    ) -> None:
        self._maker = maker
        self._channels = list(channels)
        self._sleep = sleep
        self._now = now

    @property
    def enabled(self) -> bool:
        return bool(self._channels)

    async def deliver(self, run_id: uuid.UUID, kind: Kind) -> list[DeliveryResult]:
        return await deliver_for_run(
            self._maker, run_id, self._channels, kind=kind, now=self._now, sleep=self._sleep
        )

    async def reconcile_orphans(self) -> int:
        """Settle `pending` rows whose sender crashed (`unknown`, `sender_lost`)."""
        return await store.reconcile_orphans(self._maker, self._now())

    async def for_run(self, run_id: uuid.UUID) -> list[DeliveryView]:
        return await store.for_run(self._maker, run_id)

    async def summaries(self, run_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, str]:
        return await store.summaries(self._maker, run_ids)

    async def start_retry(self, delivery_id: uuid.UUID) -> RetryStart:
        """An explicit human resend, so an `unknown` or orphaned `pending` row may be sent
        again (spec 017). A `pending` row a live sender holds is refused as in flight."""
        row = await store.get(self._maker, delivery_id)
        if row is None:
            return RetryStart("not_found")
        if not is_retryable(row.status, row.attempts):
            return RetryStart("not_retryable", row.run_id)
        channel = next((c for c in self._channels if c.name == row.channel), None)
        if channel is None:
            return RetryStart("not_configured", row.run_id)
        kind: Kind = "notice" if row.kind == "notice" else "briefing"
        state, view = await _current_view(self._maker, row.run_id)
        if state != "current" or view is None or view.status != REQUIRED_STATUS[kind]:
            return RetryStart("replaced", row.run_id)
        # Render before the reclaim, as the automatic path does: a render error claims nothing.
        payload = render_for(channel, view, kind)
        reclaimed = await store.reclaim_for_retry(self._maker, delivery_id)
        if reclaimed != "claimed":
            return RetryStart(reclaimed, row.run_id)
        return RetryStart("claimed", row.run_id, delivery_id, channel, payload)

    async def finish_retry(self, start: RetryStart) -> None:
        """The background half: send and record. Never raises."""
        if start.delivery_id is None or start.channel is None or start.run_id is None:
            return
        began = self._now()
        try:
            result = await send_claimed(
                self._maker,
                start.delivery_id,
                start.channel,
                start.payload,
                sleep=self._sleep,
                now=self._now,
            )
        except Exception:
            log.warning("delivery_error")
            return
        await _record_step(self._maker, start.run_id, result, began, self._now)

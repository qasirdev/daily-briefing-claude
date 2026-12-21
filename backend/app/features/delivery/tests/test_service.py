"""Acceptance checks for delivery reliability (spec 017; spec 016 rows I1, I2, I9).

db tests need Postgres (CI). Channels are fakes: nothing is ever really sent.
"""

import asyncio
import uuid
from datetime import date
from email.message import EmailMessage
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.features.briefing.schema import Briefing, BriefingItem, Source
from backend.app.features.briefing.store import BriefingStatus, SqlBriefingStore
from backend.app.features.db.models import Delivery
from backend.app.features.db.models import Run as RunRow
from backend.app.features.delivery.channels import DeliveryError
from backend.app.features.delivery.render import Kind
from backend.app.features.delivery.service import (
    DeliveryResult,
    deliver_for_run,
    send_claimed,
    send_with_retries,
)
from backend.app.features.delivery.store import reconcile_orphans
from backend.app.features.runs.repo import RunStore

Sessions = async_sessionmaker[AsyncSession]
DAY = date(2026, 12, 14)
TASK_ID = str(uuid.uuid4())
ITEM_TEXT = "Finish the quarterly report"


class FakeChannel:
    """Records every attempt; raises the queued errors first, then accepts."""

    def __init__(
        self, name: str, errors: list[Exception] | None = None, gate: asyncio.Event | None = None
    ) -> None:
        self.name = name
        self.errors = list(errors or [])
        self.gate = gate
        self.entered = asyncio.Event()
        self.attempts: list[Any] = []
        self.delivered: list[Any] = []

    async def send(self, payload: Any) -> None:
        self.attempts.append(payload)
        self.entered.set()
        if self.gate is not None:
            await self.gate.wait()
        if self.errors:
            raise self.errors.pop(0)
        self.delivered.append(payload)


class Sleeps:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


def not_handed(code: str = "slack_http_503", retriable: bool = True) -> DeliveryError:
    return DeliveryError(code, handed_over=False, retriable=retriable)


def handed(code: str = "slack_after_handover") -> DeliveryError:
    return DeliveryError(code, handed_over=True)


async def seed(
    maker: Sessions,
    status: BriefingStatus = "published",
    verdict: str = "allow",
    day: date = DAY,
) -> uuid.UUID:
    """A finished run that saved a one-item briefing with `status`."""
    runs = RunStore(maker)
    run_id = await runs.create_run(day, "briefing_v1")
    briefing = Briefing(
        date=day,
        items=[
            BriefingItem(
                text=ITEM_TEXT,
                label="observed",
                sources=[Source(kind="task", id=TASK_ID)],
                priority=1,
            )
        ],
    )
    await SqlBriefingStore(maker).save(run_id, briefing, status)
    await runs.finish_run(run_id, "succeeded", verdict, None)  # type: ignore[arg-type]
    return run_id


async def rows(maker: Sessions, run_id: uuid.UUID) -> list[tuple[str, str, str, int, str | None]]:
    async with maker() as session:
        found = await session.execute(
            select(
                Delivery.channel,
                Delivery.kind,
                Delivery.status,
                Delivery.attempts,
                Delivery.error_code,
            )
            .where(Delivery.run_id == run_id)
            .order_by(Delivery.channel, Delivery.kind)
        )
        return [tuple(row) for row in found.all()]  # type: ignore[misc]


async def add_row(
    maker: Sessions, run_id: uuid.UUID, channel: str, status: str, attempts: int
) -> uuid.UUID:
    async with maker() as session:
        row = Delivery(
            run_id=run_id, channel=channel, kind="briefing", status=status, attempts=attempts
        )
        session.add(row)
        await session.commit()
        return row.id


async def step_codes(maker: Sessions, run_id: uuid.UUID) -> list[str]:
    run = await RunStore(maker).get_run(run_id)
    assert run is not None
    return [str(step.detail["code"]) for step in run.steps if step.name == "deliver"]


@pytest.mark.db
async def test_published_run_delivers_once_per_channel(db_sessionmaker: Sessions) -> None:
    run_id = await seed(db_sessionmaker)
    email, slack = FakeChannel("email"), FakeChannel("slack")
    first = await deliver_for_run(db_sessionmaker, run_id, [email, slack], kind="briefing")
    assert [(r.channel, r.status, r.attempts, r.repeat) for r in first] == [
        ("email", "sent", 1, False),
        ("slack", "sent", 1, False),
    ]
    assert isinstance(email.delivered[0], EmailMessage)
    assert email.delivered[0]["Subject"] == "Daily briefing 2026-12-14"
    assert ITEM_TEXT in slack.delivered[0]["text"]
    again = await deliver_for_run(db_sessionmaker, run_id, [email, slack], kind="briefing")
    assert [(r.status, r.repeat) for r in again] == [("sent", True), ("sent", True)]
    assert (len(email.attempts), len(slack.attempts)) == (1, 1)  # idempotent per row
    assert await rows(db_sessionmaker, run_id) == [
        ("email", "briefing", "sent", 1, None),
        ("slack", "briefing", "sent", 1, None),
    ]
    codes = await step_codes(db_sessionmaker, run_id)
    assert codes[:2] == ["delivery:email:sent", "delivery:slack:sent"]
    assert all(ITEM_TEXT not in code for code in codes)


@pytest.mark.db
async def test_held_run_sends_notice_then_briefing_on_publish(db_sessionmaker: Sessions) -> None:
    run_id = await seed(db_sessionmaker, "needs_review", "escalate")
    slack = FakeChannel("slack")
    notice = await deliver_for_run(db_sessionmaker, run_id, [slack], kind="notice")
    assert [r.status for r in notice] == ["sent"]
    assert slack.delivered[0]["text"].startswith("1 briefing held for review on 2026-12-14.")
    assert ITEM_TEXT not in slack.delivered[0]["text"]
    early = await deliver_for_run(db_sessionmaker, run_id, [slack], kind="briefing")
    assert [r.status for r in early] == ["skipped"]  # still held: no briefing goes out
    view = await SqlBriefingStore(db_sessionmaker).latest_for(DAY)
    assert view is not None
    assert await SqlBriefingStore(db_sessionmaker).review(view.id, run_id, "publish", DAY) == (
        "changed"
    )
    published = await deliver_for_run(db_sessionmaker, run_id, [slack], kind="briefing")
    assert [r.status for r in published] == ["sent"]
    assert ITEM_TEXT in slack.delivered[1]["text"]
    assert len(slack.attempts) == 2
    assert await rows(db_sessionmaker, run_id) == [
        ("slack", "briefing", "sent", 1, None),
        ("slack", "notice", "sent", 1, None),
    ]


@pytest.mark.db
async def test_blocked_run_sends_nothing(db_sessionmaker: Sessions) -> None:
    runs = RunStore(db_sessionmaker)
    run_id = await runs.create_run(DAY, "briefing_v1")
    await runs.finish_run(run_id, "failed", "block", "blocked")
    slack = FakeChannel("slack")
    kinds: tuple[Kind, ...] = ("briefing", "notice")
    for kind in kinds:
        assert await deliver_for_run(db_sessionmaker, run_id, [slack], kind=kind) == []
    assert slack.attempts == []
    assert await rows(db_sessionmaker, run_id) == []
    assert await step_codes(db_sessionmaker, run_id) == []
    # A blocked re-run of a date another run already published sends nothing either.
    published = await seed(db_sessionmaker, day=date(2026, 12, 15))
    blocked = await runs.create_run(date(2026, 12, 15), "briefing_v1")
    await runs.finish_run(blocked, "failed", "block", "blocked")
    assert await deliver_for_run(db_sessionmaker, blocked, [slack], kind="briefing") == []
    assert slack.attempts == [] and await rows(db_sessionmaker, published) == []


@pytest.mark.db
async def test_failure_before_handover_retries_then_failed(db_sessionmaker: Sessions) -> None:
    run_id = await seed(db_sessionmaker)
    sleeps = Sleeps()
    slack = FakeChannel("slack", [not_handed(), not_handed(), not_handed()])
    email = FakeChannel("email", [not_handed("smtp_connect"), not_handed("smtp_connect")])
    results = await deliver_for_run(
        db_sessionmaker, run_id, [email, slack], kind="briefing", sleep=sleeps
    )
    assert [(r.channel, r.status, r.attempts, r.code) for r in results] == [
        ("email", "sent", 3, None),
        ("slack", "failed", 3, "slack_http_503"),
    ]
    assert sleeps.calls == [1.0, 2.0, 1.0, 2.0]
    assert (len(email.attempts), len(slack.attempts)) == (3, 3)  # at most 2 retries
    assert await rows(db_sessionmaker, run_id) == [
        ("email", "briefing", "sent", 3, None),
        ("slack", "briefing", "failed", 3, "slack_http_503"),
    ]
    assert "delivery:slack:failed" in await step_codes(db_sessionmaker, run_id)
    # A failed row is not resent automatically: Retry on the run page is the way back.
    again = await deliver_for_run(db_sessionmaker, run_id, [slack], kind="briefing")
    assert [(r.status, r.repeat) for r in again] == [("failed", True)]
    assert len(slack.attempts) == 3


@pytest.mark.db
async def test_timeout_after_handover_is_unknown_not_retried(db_sessionmaker: Sessions) -> None:
    run_id = await seed(db_sessionmaker)
    sleeps = Sleeps()
    slack = FakeChannel("slack", [handed()])
    results = await deliver_for_run(db_sessionmaker, run_id, [slack], kind="briefing", sleep=sleeps)
    assert [(r.status, r.code, r.attempts) for r in results] == [
        ("unknown", "slack_after_handover", 1)
    ]
    assert len(slack.attempts) == 1 and sleeps.calls == []
    again = await deliver_for_run(db_sessionmaker, run_id, [slack], kind="briefing")
    assert [(r.status, r.repeat) for r in again] == [("unknown", True)]
    assert len(slack.attempts) == 1
    assert await rows(db_sessionmaker, run_id) == [
        ("slack", "briefing", "unknown", 1, "slack_after_handover")
    ]


@pytest.mark.db
async def test_deliver_skips_sent_and_unknown_rows(db_sessionmaker: Sessions) -> None:
    run_id = await seed(db_sessionmaker)
    await add_row(db_sessionmaker, run_id, "email", "sent", 1)
    await add_row(db_sessionmaker, run_id, "slack", "unknown", 2)
    email, slack = FakeChannel("email"), FakeChannel("slack")
    results = await deliver_for_run(db_sessionmaker, run_id, [email, slack], kind="briefing")
    assert [(r.channel, r.status, r.repeat) for r in results] == [
        ("email", "sent", True),
        ("slack", "unknown", True),
    ]
    assert email.attempts == [] and slack.attempts == []
    assert await rows(db_sessionmaker, run_id) == [
        ("email", "briefing", "sent", 1, None),
        ("slack", "briefing", "unknown", 2, None),
    ]


class BrokenChannel:
    name = "email"

    async def send(self, payload: Any) -> None:
        raise RuntimeError("a bug in a channel")


@pytest.mark.db
async def test_delivery_failure_leaves_briefing_and_verdict_unchanged(
    db_sessionmaker: Sessions,
) -> None:
    run_id = await seed(db_sessionmaker)
    store = SqlBriefingStore(db_sessionmaker)
    before = await store.latest_for(DAY)
    failing = [BrokenChannel(), FakeChannel("slack", [not_handed("slack_http_404", False)])]
    results = await deliver_for_run(db_sessionmaker, run_id, failing, kind="briefing")  # type: ignore[arg-type]
    assert [(r.channel, r.status, r.code) for r in results] == [
        ("email", "unknown", "send_error"),
        ("slack", "failed", "slack_http_404"),
    ]
    after = await store.latest_for(DAY)
    assert after == before  # same row, status, items and text
    async with db_sessionmaker() as session:
        run = await session.get(RunRow, run_id)
        assert run is not None
        assert (run.status, run.verdict, run.error_code) == ("succeeded", "allow", None)
    run_view = await RunStore(db_sessionmaker).get_run(run_id)
    assert run_view is not None
    assert [s.status for s in run_view.steps if s.name == "deliver"] == ["unknown", "error"]


@pytest.mark.db
async def test_stale_pending_row_becomes_unknown_not_resent(db_sessionmaker: Sessions) -> None:
    run_id = await seed(db_sessionmaker)
    await add_row(db_sessionmaker, run_id, "email", "pending", 1)  # its sender crashed
    await add_row(db_sessionmaker, run_id, "slack", "pending", 0)  # created, never claimed
    email, slack = FakeChannel("email"), FakeChannel("slack")
    results = await deliver_for_run(db_sessionmaker, run_id, [email, slack], kind="briefing")
    assert [(r.channel, r.status, r.code) for r in results] == [
        ("email", "unknown", "sender_lost"),
        ("slack", "sent", None),
    ]
    assert email.attempts == []
    assert await rows(db_sessionmaker, run_id) == [
        ("email", "briefing", "unknown", 1, "sender_lost"),
        ("slack", "briefing", "sent", 1, None),
    ]
    # A sender that re-locks its claimed row and finds it settled by another process sends
    # nothing.
    async with db_sessionmaker() as session:
        email_id = await session.scalar(
            select(Delivery.id).where(Delivery.run_id == run_id, Delivery.channel == "email")
        )
    assert email_id is not None
    late = await send_claimed(db_sessionmaker, email_id, email, {"text": "x"})
    assert (late.status, late.repeat) == ("unknown", True)
    assert email.attempts == []


@pytest.mark.db
async def test_concurrent_delivery_skips_locked_row(db_sessionmaker: Sessions) -> None:
    run_id = await seed(db_sessionmaker)
    gate = asyncio.Event()
    first = FakeChannel("slack", gate=gate)
    second = FakeChannel("slack")
    task = asyncio.create_task(deliver_for_run(db_sessionmaker, run_id, [first], kind="briefing"))
    try:
        await asyncio.wait_for(first.entered.wait(), timeout=10)
        # The first sender holds the row lock for its whole send.
        assert await rows(db_sessionmaker, run_id) == [("slack", "briefing", "pending", 1, None)]
        skipped = await asyncio.wait_for(
            deliver_for_run(db_sessionmaker, run_id, [second], kind="briefing"), timeout=10
        )
        assert [(r.status, r.code) for r in skipped] == [("in_flight", None)]
        assert second.attempts == []
    finally:
        gate.set()
    done = await asyncio.wait_for(task, timeout=10)
    assert [r.status for r in done] == ["sent"]
    assert await rows(db_sessionmaker, run_id) == [("slack", "briefing", "sent", 1, None)]
    assert "delivery:slack:in_flight" in await step_codes(db_sessionmaker, run_id)


@pytest.mark.db
async def test_replaced_run_is_not_delivered(db_sessionmaker: Sessions) -> None:
    old = await seed(db_sessionmaker)
    new = await seed(db_sessionmaker)  # a same-date re-run takes the briefing over
    slack = FakeChannel("slack")
    results = await deliver_for_run(db_sessionmaker, old, [slack], kind="briefing")
    assert [(r.channel, r.status) for r in results] == [("slack", "replaced")]
    assert slack.attempts == []
    assert await rows(db_sessionmaker, old) == []
    assert await step_codes(db_sessionmaker, old) == ["delivery:slack:replaced"]
    current = await deliver_for_run(db_sessionmaker, new, [slack], kind="briefing")
    assert [r.status for r in current] == ["sent"]


@pytest.mark.db
async def test_render_failure_claims_nothing(
    db_sessionmaker: Sessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Render runs before the claim, so a render error leaves no row to become `unknown`."""
    from backend.app.features.delivery import service

    run_id = await seed(db_sessionmaker)

    def broken_render(*args: Any) -> Any:
        raise ValueError("render bug")

    monkeypatch.setattr(service, "render_for", broken_render)
    slack = FakeChannel("slack")
    results = await deliver_for_run(db_sessionmaker, run_id, [slack], kind="briefing")
    assert [(r.status, r.code) for r in results] == [("failed", "render_error")]
    assert slack.attempts == []
    assert await rows(db_sessionmaker, run_id) == []
    assert await step_codes(db_sessionmaker, run_id) == ["delivery:slack:failed"]


@pytest.mark.db
async def test_retry_render_failure_claims_nothing(
    db_sessionmaker: Sessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Retry renders before its reclaim, so a render error leaves the row as it was."""
    from backend.app.features.delivery import service

    run_id = await seed(db_sessionmaker)
    row_id = await add_row(db_sessionmaker, run_id, "slack", "failed", 3)

    def broken_render(*args: Any) -> Any:
        raise ValueError("render bug")

    monkeypatch.setattr(service, "render_for", broken_render)
    slack = FakeChannel("slack")
    deliveries = service.DeliveryService(db_sessionmaker, [slack], sleep=Sleeps())
    with pytest.raises(ValueError):
        await deliveries.start_retry(row_id)
    assert slack.attempts == []
    assert await rows(db_sessionmaker, run_id) == [("slack", "briefing", "failed", 3, None)]


@pytest.mark.db
async def test_reconcile_orphans_settles_only_unheld_claimed_rows(
    db_sessionmaker: Sessions,
) -> None:
    run_id = await seed(db_sessionmaker)
    orphan = await add_row(db_sessionmaker, run_id, "email", "pending", 1)
    held = await add_row(db_sessionmaker, run_id, "slack", "pending", 1)
    other = await seed(db_sessionmaker, day=date(2026, 12, 15))
    await add_row(db_sessionmaker, other, "email", "sent", 1)
    await add_row(db_sessionmaker, other, "slack", "failed", 3)
    async with db_sessionmaker() as holder:  # a live sender holds this row's lock
        await holder.execute(select(Delivery.id).where(Delivery.id == held).with_for_update())
        settled = await asyncio.wait_for(reconcile_orphans(db_sessionmaker), timeout=10)
        await holder.rollback()
    assert settled == 1
    assert await rows(db_sessionmaker, run_id) == [
        ("email", "briefing", "unknown", 1, "sender_lost"),
        ("slack", "briefing", "pending", 1, None),
    ]
    assert await rows(db_sessionmaker, other) == [
        ("email", "briefing", "sent", 1, None),
        ("slack", "briefing", "failed", 3, None),
    ]
    async with db_sessionmaker() as session:
        finished = await session.scalar(select(Delivery.finished_at).where(Delivery.id == orphan))
    assert finished is not None
    assert await reconcile_orphans(db_sessionmaker) == 1  # the held row, now unheld
    assert await reconcile_orphans(db_sessionmaker) == 0


@pytest.mark.db
async def test_deliveries_check_constraints(db_sessionmaker: Sessions) -> None:
    run_id = await RunStore(db_sessionmaker).create_run(DAY, "briefing_v1")
    allowed = (("email", "notice", "sent", 0), ("slack", "briefing", "unknown", 7))
    for channel, kind, status, attempts in allowed:  # boundary values are accepted
        async with db_sessionmaker() as session:
            session.add(
                Delivery(
                    run_id=run_id, channel=channel, kind=kind, status=status, attempts=attempts
                )
            )
            await session.commit()
    # Each forbidden insert has its own session, so every case runs. Values fit VARCHAR(10):
    # the check constraint, not a length error, must be what rejects them.
    forbidden = (
        ("fax", "notice", "pending", 0, "ck_deliveries_channel"),
        ("", "notice", "pending", 0, "ck_deliveries_channel"),
        ("email", "digest", "pending", 0, "ck_deliveries_kind"),
        ("email", "briefing", "bogus", 0, "ck_deliveries_status"),
        ("email", "briefing", "pending", -1, "ck_deliveries_attempts"),
    )
    for channel, kind, status, attempts, constraint in forbidden:
        async with db_sessionmaker() as session:
            session.add(
                Delivery(
                    run_id=run_id, channel=channel, kind=kind, status=status, attempts=attempts
                )
            )
            with pytest.raises(IntegrityError, match=constraint) as caught:
                await session.commit()
            assert caught.value.orig.__class__.__name__ == "CheckViolation"
    async with db_sessionmaker() as session:  # (run_id, channel, kind) is unique
        session.add(Delivery(run_id=run_id, channel="email", kind="notice", status="pending"))
        with pytest.raises(IntegrityError, match="uq_deliveries_run_channel_kind") as caught:
            await session.commit()
        assert caught.value.orig.__class__.__name__ == "UniqueViolation"
    async with db_sessionmaker() as session:  # server defaults, and deleting the run cascades
        await session.execute(
            text(
                "INSERT INTO deliveries (id, run_id, channel, kind, status)"
                " VALUES (:id, :run, 'email', 'briefing', 'pending')"
            ),
            {"id": uuid.uuid4(), "run": run_id},
        )
        await session.commit()
        found = (
            await session.execute(
                text(
                    "SELECT attempts, created_at IS NOT NULL AS c, updated_at IS NOT NULL AS u,"
                    " finished_at FROM deliveries WHERE kind = 'briefing' AND channel = 'email'"
                )
            )
        ).one()
        assert (found.attempts, found.c, found.u, found.finished_at) == (0, True, True, None)
        await session.execute(text("DELETE FROM runs WHERE id = :id"), {"id": run_id})
        await session.commit()
        assert await session.scalar(text("SELECT count(*) FROM deliveries")) == 0


async def test_retry_policy_is_bounded_and_stops_at_handover() -> None:
    """The retry loop itself, without a database: 3 attempts at most, backoff 1 s then 2 s."""
    sleeps = Sleeps()
    ok_after_two = FakeChannel("slack", [not_handed(), not_handed()])
    assert await send_with_retries(ok_after_two, {}, sleeps) == ("sent", None, 3)
    assert sleeps.calls == [1.0, 2.0]
    sleeps.calls.clear()
    assert await send_with_retries(FakeChannel("slack", [handed()]), {}, sleeps) == (
        "unknown",
        "slack_after_handover",
        1,
    )
    terminal = FakeChannel("email", [not_handed("smtp_recipient_refused", retriable=False)])
    assert await send_with_retries(terminal, {}, sleeps) == (
        "failed",
        "smtp_recipient_refused",
        1,
    )
    assert sleeps.calls == []
    limited = DeliveryError("slack_http_429", handed_over=False, retry_after=7.0)
    assert await send_with_retries(FakeChannel("slack", [limited]), {}, sleeps) == (
        "sent",
        None,
        2,
    )
    assert sleeps.calls == [7.0]  # Retry-After, already capped at 10 s by the channel
    sleeps.calls.clear()
    assert await send_with_retries(BrokenChannel(), {}, sleeps) == ("unknown", "send_error", 1)


async def test_deliver_for_run_never_raises() -> None:
    def down() -> Any:
        raise OperationalError("SELECT", None, ConnectionError("down"))

    def broken() -> Any:
        raise RuntimeError("bug")

    slack = FakeChannel("slack")
    results = await deliver_for_run(down, uuid.uuid4(), [slack], kind="briefing")  # type: ignore[arg-type]
    assert results == [DeliveryResult("slack", "briefing", "failed", "db_unavailable")]
    results = await deliver_for_run(broken, uuid.uuid4(), [slack], kind="briefing")  # type: ignore[arg-type]
    assert results == [DeliveryResult("slack", "briefing", "failed", "internal_error")]
    assert await deliver_for_run(down, uuid.uuid4(), [], kind="briefing") == []  # type: ignore[arg-type]
    assert slack.attempts == []

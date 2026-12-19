"""Retry route, run-page deliveries and web Publish delivery (specs 011, 017).

db tests need Postgres (CI). Channels are fakes: nothing is ever really sent.
"""

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.features.briefing.schema import Source
from backend.app.features.briefing.store import BriefingItemView, BriefingView, ReviewOutcome
from backend.app.features.delivery.service import DeliveryService, DeliveryView
from backend.app.features.delivery.tests.test_service import (
    FakeChannel,
    Sleeps,
    add_row,
    rows,
    seed,
)
from backend.app.features.runs.repo import RunSummary, RunView
from backend.app.features.web.app import create_app
from backend.app.features.web.testing import SAME_ORIGIN, TOKEN, login, make_settings

Sessions = async_sessionmaker[AsyncSession]
NOW = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
RUN_ID = uuid.uuid4()
WARNING = "This message may already have been delivered; retrying can send it twice."


@pytest.fixture
async def db_app(
    db_sessionmaker: Sessions,
) -> AsyncIterator[tuple[httpx.AsyncClient, FakeChannel]]:
    app = create_app(make_settings(), db_sessionmaker)
    slack = FakeChannel("slack")
    app.state.deliveries = DeliveryService(db_sessionmaker, [slack], sleep=Sleeps())
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.post("/login", data={"token": TOKEN}, headers=SAME_ORIGIN)
        assert response.status_code == 303
        yield client, slack


async def retry(client: httpx.AsyncClient, delivery_id: uuid.UUID | str) -> httpx.Response:
    return await client.post(f"/deliveries/{delivery_id}/retry", headers=SAME_ORIGIN)


@pytest.mark.db
async def test_retry_route_only_for_failed_or_unknown(
    db_app: tuple[httpx.AsyncClient, FakeChannel], db_sessionmaker: Sessions
) -> None:
    client, slack = db_app
    cases = (("failed", 3, 303), ("unknown", 1, 303), ("sent", 1, 409), ("pending", 1, 409))
    for n, (status, attempts, expected) in enumerate(cases):
        run_id = await seed(db_sessionmaker, day=date(2026, 12, 14 + n))
        row_id = await add_row(db_sessionmaker, run_id, "slack", status, attempts)
        sent_before = len(slack.delivered)
        response = await retry(client, row_id)
        assert response.status_code == expected, status
        if expected == 303:
            assert response.headers["location"] == f"/runs/{run_id}#deliveries"
            assert len(slack.delivered) == sent_before + 1  # an explicit human resend
            assert await rows(db_sessionmaker, run_id) == [
                ("slack", "briefing", "sent", attempts + 1, None)
            ]
        else:
            assert "Only a failed or unknown delivery can be retried." in response.text
            assert len(slack.delivered) == sent_before
            assert await rows(db_sessionmaker, run_id) == [
                ("slack", "briefing", status, attempts, None)
            ]
    # A replaced run's delivery and a channel that is no longer configured are refused too.
    old = await seed(db_sessionmaker, day=date(2026, 12, 20))
    old_row = await add_row(db_sessionmaker, old, "slack", "failed", 3)
    await seed(db_sessionmaker, day=date(2026, 12, 20))
    response = await retry(client, old_row)
    assert response.status_code == 409 and "can no longer be delivered" in response.text
    other = await seed(db_sessionmaker, day=date(2026, 12, 21))
    email_row = await add_row(db_sessionmaker, other, "email", "failed", 1)
    response = await retry(client, email_row)
    assert response.status_code == 409 and "not configured" in response.text
    assert await rows(db_sessionmaker, old) == [("slack", "briefing", "failed", 3, None)]
    assert await rows(db_sessionmaker, other) == [("email", "briefing", "failed", 1, None)]
    for missing in (uuid.uuid4(), "not-a-uuid"):
        response = await retry(client, missing)
        assert response.status_code == 404
        assert "text/html" in response.headers["content-type"]


def test_retry_requires_login_and_same_origin() -> None:
    app = create_app(make_settings(), None)
    anon = TestClient(app, follow_redirects=False)
    target = f"/deliveries/{uuid.uuid4()}/retry"
    response = anon.post(target, headers=SAME_ORIGIN)
    assert response.status_code == 303 and response.headers["location"] == "/login"
    client = TestClient(app, follow_redirects=False)
    login(client)
    assert client.post(target).status_code == 403
    assert client.post(target, headers={"Origin": "http://evil.example"}).status_code == 403


def run_view() -> RunView:
    return RunView(
        id=RUN_ID,
        run_date=NOW.date(),
        status="succeeded",
        started_at=NOW,
        finished_at=NOW,
        models="m",
        prompt_version="briefing_v1",
        input_tokens=1,
        output_tokens=1,
        cost_usd=Decimal("0.01"),
        verdict="allow",
        error_code=None,
        llm_calls=1,
        degraded=False,
        steps=[],
        last_confirmed_step=None,
    )


def delivery(status: str, channel: str = "slack", code: str | None = None) -> DeliveryView:
    return DeliveryView(
        id=uuid.uuid4(),
        run_id=RUN_ID,
        channel=channel,
        kind="briefing",
        status=status,
        attempts=1,
        error_code=code,
        created_at=NOW,
        updated_at=NOW,
        finished_at=NOW if status != "pending" else None,
    )


class FakeRuns:
    async def get_run(self, run_id: uuid.UUID) -> RunView | None:
        return run_view() if run_id == RUN_ID else None

    async def list_runs(
        self, before: datetime | None, *, before_id: uuid.UUID | None = None, limit: int = 20
    ) -> list[RunSummary]:
        return [RunSummary(RUN_ID, NOW.date(), "succeeded", "allow", Decimal("0.01"), 1, NOW, NOW)]


class FakeDeliveries:
    def __init__(self, listed: list[DeliveryView]) -> None:
        self.listed = listed
        self.delivered: list[tuple[uuid.UUID, str]] = []
        self.enabled = True

    async def for_run(self, run_id: uuid.UUID) -> list[DeliveryView]:
        return self.listed

    async def summaries(self, run_ids: Any) -> dict[uuid.UUID, str]:
        return {run_id: "email sent, slack unknown" for run_id in run_ids}

    async def deliver(self, run_id: uuid.UUID, kind: str) -> list[Any]:
        self.delivered.append((run_id, kind))
        return []


def page_client(deliveries: FakeDeliveries) -> TestClient:
    app = create_app(make_settings(), None)
    app.state.run_store = FakeRuns()
    app.state.deliveries = deliveries
    client = TestClient(app, follow_redirects=False)
    login(client)
    return client


def test_run_page_lists_deliveries_with_retry_and_warning() -> None:
    listed = [
        delivery("sent", "email"),
        delivery("failed", code="slack_http_503"),
        delivery("unknown", code="slack_after_handover"),
    ]
    page = page_client(FakeDeliveries(listed)).get(f"/runs/{RUN_ID}").text
    assert 'id="deliveries"' in page
    assert "slack_http_503" in page and "slack_after_handover" in page
    assert f'action="/deliveries/{listed[0].id}/retry"' not in page  # sent: no Retry
    assert f'action="/deliveries/{listed[1].id}/retry"' in page
    assert f'action="/deliveries/{listed[2].id}/retry"' in page
    assert page.count(WARNING) == 1  # only the unknown row warns
    empty = page_client(FakeDeliveries([])).get(f"/runs/{RUN_ID}").text
    assert "No deliveries." in empty and WARNING not in empty


def test_runs_page_shows_delivery_summary() -> None:
    page = page_client(FakeDeliveries([])).get("/runs").text
    assert ">Delivery</th>" in page
    assert "email sent, slack unknown" in page


class FakeBriefings:
    def __init__(self, outcome: ReviewOutcome) -> None:
        self.outcome = outcome
        view = BriefingView(
            uuid.uuid4(),
            RUN_ID,
            NOW.date(),
            NOW,
            [BriefingItemView(0, "x", "observed", 1, [Source(kind="task", id="t1")])],
            False,
            "needs_review",
        )
        self.view = view

    async def latest_for(self, day: date) -> BriefingView | None:
        return self.view

    async def latest(self) -> BriefingView | None:
        return self.view

    async def review(self, *args: Any) -> ReviewOutcome:
        return self.outcome


def test_publish_schedules_briefing_delivery() -> None:
    deliveries = FakeDeliveries([])
    client = page_client(deliveries)
    app = client.app
    app.state.briefing_store = FakeBriefings("changed")  # type: ignore[attr-defined]
    target = f"/briefings/{uuid.uuid4()}/review"
    published = client.post(
        target, data={"run_id": str(RUN_ID), "action": "publish"}, headers=SAME_ORIGIN
    )
    assert published.status_code == 303
    assert deliveries.delivered == [(RUN_ID, "briefing")]
    discarded = client.post(
        target, data={"run_id": str(RUN_ID), "action": "discard"}, headers=SAME_ORIGIN
    )
    assert discarded.status_code == 303
    app.state.briefing_store = FakeBriefings("already_reviewed")  # type: ignore[attr-defined]
    refused = client.post(
        target, data={"run_id": str(RUN_ID), "action": "publish"}, headers=SAME_ORIGIN
    )
    assert refused.status_code == 409
    assert deliveries.delivered == [(RUN_ID, "briefing")]  # discard and 409 deliver nothing
    deliveries.enabled = False
    app.state.briefing_store = FakeBriefings("changed")  # type: ignore[attr-defined]
    client.post(target, data={"run_id": str(RUN_ID), "action": "publish"}, headers=SAME_ORIGIN)
    assert deliveries.delivered == [(RUN_ID, "briefing")]  # delivery off: nothing scheduled


@pytest.mark.db
async def test_web_publish_delivers_the_briefing(db_sessionmaker: Sessions) -> None:
    """End to end: a held run's Publish delivers the briefing after the 303 (background)."""
    run_id = await seed(db_sessionmaker, "needs_review", "escalate", day=_today())
    app = create_app(make_settings(), db_sessionmaker)
    slack = FakeChannel("slack")
    app.state.deliveries = DeliveryService(db_sessionmaker, [slack], sleep=Sleeps())
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        await client.post("/login", data={"token": TOKEN}, headers=SAME_ORIGIN)
        view = await app.state.briefing_store.latest_for(_today())
        assert view is not None
        response = await client.post(
            f"/briefings/{view.id}/review",
            data={"run_id": str(run_id), "action": "publish"},
            headers=SAME_ORIGIN,
        )
    assert response.status_code == 303
    assert len(slack.delivered) == 1
    assert await rows(db_sessionmaker, run_id) == [("slack", "briefing", "sent", 1, None)]


def _today() -> date:
    return datetime.now(ZoneInfo("Europe/London")).date()

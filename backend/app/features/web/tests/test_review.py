"""Acceptance checks for the escalation review page (spec 011; db tests need Postgres)."""

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.features.briefing.schema import Briefing, BriefingItem, Source
from backend.app.features.briefing.store import BriefingStatus, SqlBriefingStore
from backend.app.features.runs.repo import RunStore
from backend.app.features.web.app import create_app
from backend.app.features.web.testing import SAME_ORIGIN, TOKEN, login, make_settings

TASK_ID = str(uuid.uuid4())
CODES = "judge_unsure:item:0,flagged_source"
RELOAD = "This briefing changed; reload the page."
REVIEWED = "This briefing was already reviewed."


def today() -> date:
    return datetime.now(ZoneInfo("Europe/London")).date()


@pytest.fixture
async def client(
    db_sessionmaker: async_sessionmaker[AsyncSession],
) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(make_settings(), db_sessionmaker)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
        response = await c.post("/login", data={"token": TOKEN}, headers=SAME_ORIGIN)
        assert response.status_code == 303
        yield c


async def save_run(
    maker: async_sessionmaker[AsyncSession],
    text: str,
    status: BriefingStatus,
    day: date | None = None,
) -> uuid.UUID:
    """A run for today that saved a one-item briefing with `status`, with a `decide` step."""
    runs = RunStore(maker)
    run_id = await runs.create_run(day or today(), "briefing_v1")
    now = datetime.now(UTC)
    await runs.record_step(
        run_id, "decide", "ok", now, now, {"codes": CODES, "outcome": "escalate"}
    )
    briefing = Briefing(
        date=day or today(),
        items=[
            BriefingItem(
                text=text,
                label="observed",
                sources=[Source(kind="task", id=TASK_ID)],
                priority=1,
            )
        ],
    )
    await SqlBriefingStore(maker).save(run_id, briefing, status)
    return run_id


async def briefing_id(
    maker: async_sessionmaker[AsyncSession], day: date | None = None
) -> uuid.UUID:
    view = await SqlBriefingStore(maker).latest_for(day or today())
    assert view is not None
    return view.id


async def review(
    client: httpx.AsyncClient, bid: uuid.UUID | str, run_id: uuid.UUID | str, action: str
) -> httpx.Response:
    return await client.post(
        f"/briefings/{bid}/review",
        data={"run_id": str(run_id), "action": action},
        headers=SAME_ORIGIN,
    )


@pytest.mark.db
async def test_held_briefing_shows_banner_codes_and_buttons(
    client: httpx.AsyncClient, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    run_id = await save_run(db_sessionmaker, "Held text", "needs_review")
    bid = await briefing_id(db_sessionmaker)
    page = (await client.get("/")).text
    assert "Held for review" in page and "Held text" in page
    assert "judge_unsure:item:0" in page and "flagged_source" in page
    assert ">Publish</button>" in page and ">Discard</button>" in page
    assert f'name="run_id" value="{run_id}"' in page
    assert f'action="/briefings/{bid}/review"' in page


@pytest.mark.db
async def test_publish_makes_briefing_normal(
    client: httpx.AsyncClient, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    run_id = await save_run(db_sessionmaker, "Held text", "needs_review")
    bid = await briefing_id(db_sessionmaker)
    response = await review(client, bid, run_id, "publish")
    assert response.status_code == 303 and response.headers["location"] == "/"
    page = (await client.get("/")).text
    assert "Held text" in page and "Held for review" not in page
    assert "Publish</button>" not in page


@pytest.mark.db
async def test_discard_shows_discarded_message(
    client: httpx.AsyncClient, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    run_id = await save_run(db_sessionmaker, "Held text", "needs_review")
    bid = await briefing_id(db_sessionmaker)
    response = await review(client, bid, run_id, "discard")
    assert response.status_code == 303
    page = (await client.get("/")).text
    assert "Today's briefing was discarded." in page and "Held text" not in page


@pytest.mark.db
async def test_second_review_is_409(
    client: httpx.AsyncClient, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    run_id = await save_run(db_sessionmaker, "Held text", "needs_review")
    bid = await briefing_id(db_sessionmaker)
    assert (await review(client, bid, run_id, "discard")).status_code == 303
    again = await review(client, bid, run_id, "publish")
    assert again.status_code == 409 and REVIEWED in again.text
    assert "Today's briefing was discarded." in (await client.get("/")).text


@pytest.mark.db
async def test_review_of_replaced_briefing_is_409(
    client: httpx.AsyncClient, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    run_a = await save_run(db_sessionmaker, "Held A", "needs_review")
    bid = await briefing_id(db_sessionmaker)
    run_b = await save_run(db_sessionmaker, "Held B", "needs_review")
    response = await review(client, bid, run_a, "publish")
    assert response.status_code == 409 and RELOAD in response.text
    view = await SqlBriefingStore(db_sessionmaker).latest_for(today())
    assert view is not None and view.run_id == run_b and view.status == "needs_review"


@pytest.mark.db
async def test_force_after_discard_publishes(
    client: httpx.AsyncClient, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    run_a = await save_run(db_sessionmaker, "Held A", "needs_review")
    bid = await briefing_id(db_sessionmaker)
    assert (await review(client, bid, run_a, "discard")).status_code == 303
    await save_run(db_sessionmaker, "Forced B", "published")
    page = (await client.get("/")).text
    assert "Forced B" in page and "Today's briefing was discarded." not in page


def test_review_requires_login_and_same_origin() -> None:
    app = create_app(make_settings(), None)
    path = f"/briefings/{uuid.uuid4()}/review"
    form = {"run_id": str(uuid.uuid4()), "action": "publish"}
    anon = TestClient(app, follow_redirects=False)
    response = anon.post(path, data=form, headers=SAME_ORIGIN)
    assert response.status_code == 303 and response.headers["location"] == "/login"
    authed = TestClient(app, follow_redirects=False)
    login(authed)
    assert authed.post(path, data=form).status_code == 403
    cross = {"Origin": "http://evil.example"}
    assert authed.post(path, data=form, headers=cross).status_code == 403


@pytest.mark.db
async def test_review_unknown_id_404(client: httpx.AsyncClient) -> None:
    for bid in (uuid.uuid4(), "not-a-uuid"):
        response = await review(client, bid, uuid.uuid4(), "publish")
        assert response.status_code == 404


@pytest.mark.db
async def test_review_bad_action_rejected(
    client: httpx.AsyncClient, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    run_id = await save_run(db_sessionmaker, "Held text", "needs_review")
    bid = await briefing_id(db_sessionmaker)
    assert (await review(client, bid, run_id, "delete")).status_code == 422
    assert (await review(client, bid, "not-a-uuid", "publish")).status_code == 422
    view = await SqlBriefingStore(db_sessionmaker).latest_for(today())
    assert view is not None and view.status == "needs_review"


@pytest.mark.db
async def test_malformed_id_with_bad_action_is_404(client: httpx.AsyncClient) -> None:
    response = await review(client, "not-a-uuid", "not-a-uuid", "delete")
    assert response.status_code == 404


@pytest.mark.db
async def test_reason_codes_are_escaped(
    client: httpx.AsyncClient, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    run_id = await save_run(db_sessionmaker, "Held text", "needs_review")
    now = datetime.now(UTC)
    await RunStore(db_sessionmaker).record_step(
        run_id, "decide", "ok", now, now, {"codes": "bad<b>&x", "outcome": "escalate"}
    )
    page = (await client.get("/")).text
    assert "bad&lt;b&gt;&amp;x" in page and "bad<b>" not in page


EARLIER = "This briefing is from an earlier day; it can no longer be reviewed."


@pytest.mark.db
async def test_review_after_midnight_refused(
    client: httpx.AsyncClient, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    yesterday = today() - timedelta(days=1)
    run_id = await save_run(db_sessionmaker, "Old held", "needs_review", yesterday)
    bid = await briefing_id(db_sessionmaker, yesterday)
    for action in ("publish", "discard"):
        response = await review(client, bid, run_id, action)
        assert response.status_code == 409 and EARLIER in response.text
    view = await SqlBriefingStore(db_sessionmaker).latest_for(yesterday)
    assert view is not None and view.status == "needs_review"


@pytest.mark.db
async def test_review_expiry_uses_briefing_tz_across_dst(
    client: httpx.AsyncClient,
    db_sessionmaker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 2027-10-30 23:30 UTC is 00:30 BST on 31 Oct in Europe/London: UTC and the zone disagree.
    monkeypatch.setattr(
        "backend.app.features.web.pages.utc_now",
        lambda: datetime(2027, 10, 30, 23, 30, tzinfo=UTC),
    )
    utc_day, london_day = date(2027, 10, 30), date(2027, 10, 31)
    old_run = await save_run(db_sessionmaker, "UTC day", "needs_review", utc_day)
    old_id = await briefing_id(db_sessionmaker, utc_day)
    new_run = await save_run(db_sessionmaker, "London day", "needs_review", london_day)
    new_id = await briefing_id(db_sessionmaker, london_day)
    refused = await review(client, old_id, old_run, "publish")
    assert refused.status_code == 409 and EARLIER in refused.text
    accepted = await review(client, new_id, new_run, "publish")
    assert accepted.status_code == 303

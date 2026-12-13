"""Acceptance checks for specs/011-cli-and-pages.md (pages; db tests need Postgres)."""

import re
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.features.briefing.schema import Briefing, BriefingItem, Source
from backend.app.features.briefing.store import SqlBriefingStore
from backend.app.features.llm.client import LlmUsage
from backend.app.features.runs.repo import RunStore
from backend.app.features.web.app import create_app
from backend.app.features.web.testing import SAME_ORIGIN, TOKEN, make_settings

TASK_ID = str(uuid.uuid4())
EVENT_ID = "evt-0123456789abcdef"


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


async def seed(maker: async_sessionmaker[AsyncSession], day: date, texts: list[str]) -> uuid.UUID:
    runs = RunStore(maker)
    run_id = await runs.create_run(day, "briefing_v1")
    items = [
        BriefingItem(
            text=text,
            label="observed" if position == 0 else "suggested",
            sources=[
                Source(kind="task", id=TASK_ID)
                if position == 0
                else Source(kind="event", id=EVENT_ID)
            ],
            priority=position + 1,
        )
        for position, text in enumerate(texts)
    ]
    await SqlBriefingStore(maker).save(run_id, Briefing(date=day, items=items))
    return run_id


@pytest.mark.db
async def test_briefing_page_shows_labels_and_sources(
    client: httpx.AsyncClient, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    run_id = await seed(db_sessionmaker, today(), ["Finish the report", "Prepare for standup"])
    page = (await client.get("/")).text
    assert "Finish the report" in page and "Prepare for standup" in page
    assert "observed" in page and "suggested" in page
    assert f'href="/tasks#task-{TASK_ID}"' in page
    assert "event evt-0123" in page and EVENT_ID not in page
    assert f'href="/runs/{run_id}"' in page
    heading = re.search(r"<h1>(.*?)</h1>", page, re.DOTALL)
    assert heading is not None and "from " not in heading.group(1)


@pytest.mark.db
async def test_older_briefing_is_marked_with_its_date(
    client: httpx.AsyncClient, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    old = today() - timedelta(days=3)
    await seed(db_sessionmaker, old, ["Old item"])
    page = (await client.get("/")).text
    assert "Old item" in page
    assert f"from {old.isoformat()}" in page


@pytest.mark.db
async def test_briefing_text_escaped(
    client: httpx.AsyncClient, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    await seed(db_sessionmaker, today(), ["<script>alert(1)</script>"])
    page = (await client.get("/")).text
    assert "<script>alert(1)</script>" not in page
    assert "&lt;script&gt;" in page


@pytest.mark.db
async def test_no_briefing_message(client: httpx.AsyncClient) -> None:
    response = await client.get("/")
    assert response.status_code == 200
    assert "No briefing yet" in response.text


@pytest.mark.db
async def test_run_page_shows_cost_and_steps(
    client: httpx.AsyncClient, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    runs = RunStore(db_sessionmaker)
    run_id = await runs.create_run(today(), "briefing_v1")
    start = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
    await runs.record_step(
        run_id, "generate", "ok", start, start + timedelta(milliseconds=1500), {}
    )
    await runs.add_usage(
        run_id, LlmUsage(input_tokens=120, output_tokens=45, cost_usd=Decimal("0.001234")), "m/one"
    )
    await runs.finish_run(run_id, "succeeded", "allow", None)
    page = (await client.get(f"/runs/{run_id}")).text
    assert "succeeded" in page and "allow" in page
    assert "generate" in page and "1500 ms" in page
    assert "m/one" in page and "120" in page and "45" in page
    assert "0.001234" in page


@pytest.mark.db
async def test_run_page_404(client: httpx.AsyncClient) -> None:
    for path in (f"/runs/{uuid.uuid4()}", "/runs/not-a-uuid"):
        response = await client.get(path)
        assert response.status_code == 404
        assert response.headers["content-type"].startswith("text/html")
        assert "Run not found" in response.text


def test_pages_require_login() -> None:
    from fastapi.testclient import TestClient

    anon = TestClient(create_app(make_settings(), None), follow_redirects=False)
    for path in ("/", f"/runs/{uuid.uuid4()}"):
        response = anon.get(path)
        assert response.status_code == 303
        assert response.headers["location"] == "/login"

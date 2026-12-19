"""Acceptance checks for specs/011-cli-and-pages.md (pages; db tests need Postgres)."""

import re
import uuid
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.features.briefing.schema import Briefing, BriefingItem, Source
from backend.app.features.briefing.store import SqlBriefingStore
from backend.app.features.db.models import Briefing as BriefingRow
from backend.app.features.llm.client import LlmUsage
from backend.app.features.runs.repo import RunStore, RunSummary, RunView, StepView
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
async def test_held_briefing_not_shown_as_published(
    client: httpx.AsyncClient, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    older = today() - timedelta(days=2)
    await seed(db_sessionmaker, older, ["Published earlier"])
    runs = RunStore(db_sessionmaker)
    run_id = await runs.create_run(today(), "briefing_v1")
    held = Briefing(
        date=today(),
        items=[
            BriefingItem(
                text="Held text",
                label="observed",
                sources=[Source(kind="task", id=TASK_ID)],
                priority=1,
            )
        ],
    )
    await SqlBriefingStore(db_sessionmaker).save(run_id, held, "needs_review")
    page = (await client.get("/")).text
    assert "Held for review" in page and "Held text" in page
    assert "Published earlier" not in page


@pytest.mark.db
async def test_discarded_briefing_shows_discarded_message_without_fallback(
    client: httpx.AsyncClient, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    older = today() - timedelta(days=2)
    await seed(db_sessionmaker, older, ["Published earlier"])
    await seed(db_sessionmaker, today(), ["Discarded text"])
    async with db_sessionmaker() as session:
        await session.execute(
            update(BriefingRow)
            .where(BriefingRow.briefing_date == today())
            .values(status="discarded")
        )
        await session.commit()
    page = (await client.get("/")).text
    assert "Today's briefing was discarded." in page
    assert "Published earlier" not in page and "Discarded text" not in page
    assert "Held for review" not in page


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


BANNER = "Some inputs could not be read; this briefing may be incomplete."


@pytest.mark.db
async def test_degraded_banner_shown(
    client: httpx.AsyncClient, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    run_id = await seed(db_sessionmaker, today(), ["Finish the report"])
    assert BANNER not in (await client.get("/")).text
    await RunStore(db_sessionmaker).mark_degraded(run_id)
    page = (await client.get("/")).text
    assert BANNER in page
    banner = page[page.index(BANNER) :].split("</p>", 1)[0]
    assert f'href="/runs/{run_id}"' in banner


@pytest.mark.db
async def test_run_page_shows_limits_status_and_detail(
    client: httpx.AsyncClient, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    runs = RunStore(db_sessionmaker)
    run_id = await runs.create_run(today(), "briefing_v1")
    for _ in range(2):
        assert await runs.reserve_llm_call(run_id, 10, Decimal("0.05")) == "ok"
    t0 = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
    load_detail: dict[str, int | str | float] = {"calendar": "degraded", "error": "CalendarError"}
    await runs.record_step(run_id, "load_inputs", "ok", t0, t0, load_detail)
    t1 = t0 + timedelta(seconds=1)
    await runs.record_step(run_id, "screen", "ok", t1, t1, {})
    await runs.record_step(
        run_id,
        "generate",
        "timeout",
        t0 + timedelta(seconds=2),
        t0 + timedelta(seconds=3),
        {"call": "briefing", "attempts": 3, "fallback": "local", "error": "run_timeout"},
    )
    await runs.mark_degraded(run_id)
    await runs.finish_run(run_id, "failed", None, "run_timeout")
    page = (await client.get(f"/runs/{run_id}")).text
    assert "LLM calls: 2" in page
    assert "Degraded: yes" in page
    assert "Last confirmed step: screen" in page
    assert "Stopped at: generate" in page
    assert "<td>timeout</td>" in page
    assert "calendar=degraded" in page and "error=CalendarError" in page
    assert "attempts=3" in page and "fallback=local" in page and "error=run_timeout" in page


@pytest.mark.db
async def test_run_page_404(client: httpx.AsyncClient) -> None:
    for path in (f"/runs/{uuid.uuid4()}", "/runs/not-a-uuid"):
        response = await client.get(path)
        assert response.status_code == 404
        assert response.headers["content-type"].startswith("text/html")
        assert "Run not found" in response.text


def _step(step_id: int, name: str, status: str) -> StepView:
    at = datetime(2026, 12, 14, 9, 0, step_id, tzinfo=UTC)
    return StepView(step_id, name, status, at, at, {})


class OneRun:
    def __init__(self, view: RunView) -> None:
        self.view = view

    async def get_run(self, run_id: uuid.UUID) -> RunView | None:
        return self.view

    async def list_runs(
        self, before: datetime | None, *, before_id: uuid.UUID | None = None, limit: int = 20
    ) -> list[RunSummary]:
        return []


def test_stopped_at_names_only_a_final_failed_step() -> None:
    from fastapi.testclient import TestClient

    earlier = [_step(1, "screen", "ok"), _step(2, "generate", "timeout")]
    later = [_step(3, "generate", "ok"), _step(4, "validate", "ok"), _step(5, "mark_failed", "ok")]
    at = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
    view = RunView(
        id=uuid.uuid4(),
        run_date=today(),
        status="failed",
        started_at=at,
        finished_at=at,
        models=None,
        prompt_version="briefing_v1",
        input_tokens=0,
        output_tokens=0,
        cost_usd=Decimal(0),
        verdict="block",
        error_code="validation_failed",
        llm_calls=3,
        degraded=False,
        steps=earlier + later,
        last_confirmed_step="mark_failed",
    )
    app = create_app(make_settings(), None)
    app.state.run_store = OneRun(view)
    client = TestClient(app, follow_redirects=False)
    client.post("/login", data={"token": TOKEN}, headers=SAME_ORIGIN)
    # Resumed after a timeout, then failed validation: every later step is ok.
    assert "Stopped at" not in client.get(f"/runs/{view.id}").text

    app.state.run_store = OneRun(
        replace(
            view, steps=[*earlier, _step(3, "generate", "unknown"), _step(4, "generate", "error")]
        )
    )
    assert "Stopped at: generate" in client.get(f"/runs/{view.id}").text
    app.state.run_store = OneRun(replace(view, status="succeeded", steps=earlier))
    assert "Stopped at" not in client.get(f"/runs/{view.id}").text


def test_pages_require_login() -> None:
    from fastapi.testclient import TestClient

    anon = TestClient(create_app(make_settings(), None), follow_redirects=False)
    for path in ("/", f"/runs/{uuid.uuid4()}"):
        response = anon.get(path)
        assert response.status_code == 303
        assert response.headers["location"] == "/login"

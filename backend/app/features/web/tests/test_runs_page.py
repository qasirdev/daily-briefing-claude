"""Acceptance checks for the run history page in specs/011-cli-and-pages.md."""

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.features.runs.repo import RunStore, RunSummary
from backend.app.features.web.app import create_app
from backend.app.features.web.testing import EmptyBriefingStore, login, make_settings

START = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


def _summary(index: int) -> RunSummary:
    started = START + timedelta(days=index)
    return RunSummary(
        uuid.uuid4(),
        date(2026, 12, 1) + timedelta(days=index),
        "failed" if index % 2 else "succeeded",
        None if index % 2 else "allow",
        Decimal("0.012300"),
        index,
        started,
        started + timedelta(seconds=75),
    )


class FakeRuns:
    """All runs, newest first; honours `before` and `limit` like the store."""

    def __init__(self, count: int) -> None:
        self.rows = [_summary(index) for index in range(count)][::-1]
        self.calls: list[tuple[datetime | None, int]] = []

    async def list_runs(self, before: datetime | None, limit: int = 20) -> list[RunSummary]:
        self.calls.append((before, limit))
        rows = [r for r in self.rows if before is None or r.started_at < before]
        return rows[:limit]

    async def get_run(self, run_id: uuid.UUID) -> None:
        return None


def _client(runs: FakeRuns, *, logged_in: bool = True) -> TestClient:
    app = create_app(make_settings(), None)
    app.state.briefing_store = EmptyBriefingStore()
    app.state.run_store = runs
    client = TestClient(app, follow_redirects=False)
    if logged_in:
        login(client)
    return client


def test_runs_page_lists_newest_first_and_pages() -> None:
    runs = FakeRuns(25)
    client = _client(runs)
    first = client.get("/runs")
    assert first.status_code == 200
    page = first.text
    ids = [str(r.id) for r in runs.rows]
    positions = [page.index(f'href="/runs/{run_id}"') for run_id in ids[:20]]
    assert positions == sorted(positions)
    assert f'href="/runs/{ids[20]}"' not in page
    assert "Cost" in page and "$0.0123" in page and "1m 15s" in page
    older = [line for line in page.splitlines() if "Older" in line and "href=" in line]
    assert len(older) == 1
    href = older[0].split('href="')[1].split('"')[0].replace("&amp;", "&")
    before = parse_qs(urlparse(href).query)["before"][0]
    assert before == runs.rows[19].started_at.isoformat()
    second = client.get(href)
    assert second.status_code == 200
    assert f'href="/runs/{ids[20]}"' in second.text
    assert f'href="/runs/{ids[19]}"' not in second.text
    assert "Older" not in second.text


def test_runs_page_without_older_link_when_under_a_page() -> None:
    client = _client(FakeRuns(3))
    assert "Older" not in client.get("/runs").text
    empty = _client(FakeRuns(0)).get("/runs")
    assert empty.status_code == 200 and "No runs yet." in empty.text


def test_runs_page_malformed_before_is_400() -> None:
    client = _client(FakeRuns(1))
    for bad in ("nope", "2026-13-45", ""):
        response = client.get("/runs", params={"before": bad})
        assert response.status_code == 400, bad
        assert response.headers["content-type"].startswith("text/html")
    naive = client.get("/runs", params={"before": "2026-12-05T00:00:00"})
    assert naive.status_code == 200


def test_runs_page_requires_login() -> None:
    response = _client(FakeRuns(1), logged_in=False).get("/runs")
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


@pytest.mark.db
async def test_list_runs_orders_and_limits(
    db_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    store = RunStore(db_sessionmaker)
    created = [
        await store.create_run(date(2026, 12, 1) + timedelta(days=i), "v1") for i in range(5)
    ]
    rows = await store.list_runs(None, limit=3)
    assert len(rows) == 3
    assert [r.started_at for r in rows] == sorted((r.started_at for r in rows), reverse=True)
    assert {r.id for r in rows} <= set(created)
    older = await store.list_runs(rows[-1].started_at, limit=20)
    assert all(r.started_at < rows[-1].started_at for r in older)
    assert len(older) + len(rows) <= 5

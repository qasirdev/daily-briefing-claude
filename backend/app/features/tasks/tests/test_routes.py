"""Acceptance checks for specs/005-tasks.md (routes; db tests need Postgres)."""

import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.features.web.app import create_app
from backend.app.features.web.testing import SAME_ORIGIN, TOKEN, make_settings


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


def test_api_requires_login() -> None:
    anon = TestClient(create_app(make_settings(), None), follow_redirects=False)
    assert anon.get("/api/tasks").status_code == 401
    assert anon.post("/api/tasks", json={"title": "a"}, headers=SAME_ORIGIN).status_code == 401
    assert anon.get("/tasks").status_code == 303


@pytest.mark.db
async def test_api_crud_roundtrip(client: httpx.AsyncClient) -> None:
    created = await client.post(
        "/api/tasks", json={"title": " Buy milk ", "priority": 1}, headers=SAME_ORIGIN
    )
    assert created.status_code == 201
    task = created.json()
    assert task["title"] == "Buy milk" and task["status"] == "open"
    assert [t["id"] for t in (await client.get("/api/tasks")).json()] == [task["id"]]

    patched = await client.patch(
        f"/api/tasks/{task['id']}",
        json={"title": "Buy oat milk", "notes": "2L", "priority": 3, "status": "done"},
        headers=SAME_ORIGIN,
    )
    assert patched.status_code == 200
    assert patched.json()["title"] == "Buy oat milk"
    assert patched.json()["status"] == "done"

    deleted = await client.delete(f"/api/tasks/{task['id']}", headers=SAME_ORIGIN)
    assert deleted.status_code == 204
    assert (await client.get("/api/tasks")).json() == []
    missing = str(uuid.uuid4())
    assert (await client.delete(f"/api/tasks/{missing}", headers=SAME_ORIGIN)).status_code == 404
    patch_missing = await client.patch(
        f"/api/tasks/{missing}", json={"title": "x"}, headers=SAME_ORIGIN
    )
    assert patch_missing.status_code == 404
    assert (await client.post("/api/tasks", json={"title": "x"})).status_code == 403


@pytest.mark.db
async def test_form_add_redirects_and_lists(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/tasks",
        data={"title": "Call bank", "notes": "", "due_date": "2026-12-20", "priority": "1"},
        headers=SAME_ORIGIN,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/tasks"
    task_id = (await client.get("/api/tasks")).json()[0]["id"]
    page = await client.get("/tasks")
    assert page.status_code == 200
    assert f'id="task-{task_id}"' in page.text
    assert "Call bank" in page.text

    done = await client.post(f"/tasks/{task_id}/done", headers=SAME_ORIGIN)
    assert done.status_code == 303
    assert (await client.get("/api/tasks")).json()[0]["status"] == "done"
    deleted = await client.post(f"/tasks/{task_id}/delete", headers=SAME_ORIGIN)
    assert deleted.status_code == 303
    assert (await client.get("/api/tasks")).json() == []


@pytest.mark.db
async def test_task_text_is_escaped(client: httpx.AsyncClient) -> None:
    added = await client.post("/tasks", data={"title": "<script>x</script>"}, headers=SAME_ORIGIN)
    assert added.status_code == 303
    page = (await client.get("/tasks")).text
    assert "&lt;script&gt;" in page
    assert "<script>x</script>" not in page


@pytest.mark.db
async def test_form_missing_title_shows_error(client: httpx.AsyncClient) -> None:
    for data in ({}, {"title": "   "}):
        response = await client.post("/tasks", data=data, headers=SAME_ORIGIN)
        assert response.status_code == 422
        assert "text/html" in response.headers["content-type"]
        assert "Check the task fields" in response.text
    assert (await client.get("/api/tasks")).json() == []


@pytest.mark.db
async def test_non_integer_priority_rerenders_page_with_422(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/tasks", data={"title": "Call bank", "priority": "high"}, headers=SAME_ORIGIN
    )
    assert response.status_code == 422
    assert "text/html" in response.headers["content-type"]
    assert "Check the task fields" in response.text

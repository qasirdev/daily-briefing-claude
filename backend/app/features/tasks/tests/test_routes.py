"""Acceptance checks for specs/005-tasks.md (routes, needs Postgres except login check)."""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.features.web.app import create_app
from backend.app.features.web.tests.test_auth import SAME_ORIGIN, login, make_settings


def logged_in_client(maker: async_sessionmaker[AsyncSession]) -> TestClient:
    client = TestClient(create_app(make_settings(), maker), follow_redirects=False)
    login(client)
    return client


def test_api_requires_login() -> None:
    client = TestClient(create_app(make_settings(), None), follow_redirects=False)
    assert client.get("/api/tasks").status_code == 401
    assert client.post("/api/tasks", json={"title": "a"}, headers=SAME_ORIGIN).status_code == 401
    assert client.get("/tasks").status_code == 303


@pytest.mark.db
async def test_api_crud_roundtrip(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    client = logged_in_client(db_sessionmaker)
    created = client.post(
        "/api/tasks", json={"title": " Buy milk ", "priority": 1}, headers=SAME_ORIGIN
    )
    assert created.status_code == 201
    task = created.json()
    assert task["title"] == "Buy milk" and task["status"] == "open"
    assert [t["id"] for t in client.get("/api/tasks").json()] == [task["id"]]

    patched = client.patch(
        f"/api/tasks/{task['id']}",
        json={"title": "Buy oat milk", "notes": "2L", "priority": 3, "status": "done"},
        headers=SAME_ORIGIN,
    )
    assert patched.status_code == 200
    assert patched.json()["title"] == "Buy oat milk"
    assert patched.json()["status"] == "done"

    assert client.delete(f"/api/tasks/{task['id']}", headers=SAME_ORIGIN).status_code == 204
    assert client.get("/api/tasks").json() == []
    missing = str(uuid.uuid4())
    assert client.delete(f"/api/tasks/{missing}", headers=SAME_ORIGIN).status_code == 404
    patch_missing = client.patch(f"/api/tasks/{missing}", json={"title": "x"}, headers=SAME_ORIGIN)
    assert patch_missing.status_code == 404
    assert client.post("/api/tasks", json={"title": "x"}).status_code == 403


@pytest.mark.db
async def test_form_add_redirects_and_lists(
    db_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    client = logged_in_client(db_sessionmaker)
    response = client.post(
        "/tasks",
        data={"title": "Call bank", "notes": "", "due_date": "2026-12-20", "priority": "1"},
        headers=SAME_ORIGIN,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/tasks"
    task_id = client.get("/api/tasks").json()[0]["id"]
    page = client.get("/tasks")
    assert page.status_code == 200
    assert f'id="task-{task_id}"' in page.text
    assert "Call bank" in page.text

    done = client.post(f"/tasks/{task_id}/done", headers=SAME_ORIGIN)
    assert done.status_code == 303
    assert client.get("/api/tasks").json()[0]["status"] == "done"
    assert client.post(f"/tasks/{task_id}/delete", headers=SAME_ORIGIN).status_code == 303
    assert client.get("/api/tasks").json() == []


@pytest.mark.db
async def test_task_text_is_escaped(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    client = logged_in_client(db_sessionmaker)
    client.post("/tasks", data={"title": "<script>x</script>"}, headers=SAME_ORIGIN)
    page = client.get("/tasks").text
    assert "&lt;script&gt;" in page
    assert "<script>x</script>" not in page

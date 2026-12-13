"""Acceptance checks for specs/004-web.md and 011 (database outage; no Postgres needed)."""

import uuid

from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.app.features.web.app import create_app
from backend.app.features.web.testing import login, make_settings

DEAD_URL = "postgresql+psycopg://u:p@127.0.0.1:1/x"


def test_database_outage_serves_503_but_login_and_static_work() -> None:
    engine = create_async_engine(DEAD_URL)
    maker = async_sessionmaker[AsyncSession](engine, expire_on_commit=False)
    with TestClient(create_app(make_settings(), maker), follow_redirects=False) as client:
        login(client)
        for path in ("/", "/tasks", f"/runs/{uuid.uuid4()}"):
            response = client.get(path)
            assert response.status_code == 503, path
            assert response.headers["retry-after"] == "30"
            assert response.headers["x-frame-options"] == "DENY"
            assert response.headers["content-security-policy"] == "frame-ancestors 'none'"
            assert "Database unavailable" in response.text
            for leak in ("OperationalError", "127.0.0.1", "u:p", "psycopg"):
                assert leak not in response.text
        assert client.get("/login").status_code == 200
        assert client.get("/static/app.css").status_code == 200

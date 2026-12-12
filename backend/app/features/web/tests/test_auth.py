"""Acceptance checks for specs/004-web.md."""

from pathlib import Path

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from backend.app.features.config.settings import Settings
from backend.app.features.web.app import add_template_dir, create_app, templates
from backend.app.features.web.auth import require_user

TOKEN = "correct-token"  # noqa: S105
SAME_ORIGIN = {"Origin": "http://testserver"}


def make_settings(token: str | None = TOKEN, secret: str | None = "s3cret") -> Settings:  # noqa: S107
    return Settings(  # type: ignore[call-arg]
        _env_file=None,
        app_access_token=SecretStr(token) if token else None,
        session_secret=SecretStr(secret) if secret else None,
    )


@pytest.fixture
def app() -> FastAPI:
    application = create_app(make_settings(), None)

    @application.get("/api/ping", dependencies=[Depends(require_user)])
    async def ping() -> dict[str, bool]:
        return {"ok": True}

    return application


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app, follow_redirects=False)


def login(client: TestClient) -> None:
    response = client.post("/login", data={"token": TOKEN}, headers=SAME_ORIGIN)
    assert response.status_code == 303


def test_app_refuses_to_start_without_token() -> None:
    with pytest.raises(RuntimeError, match="APP_ACCESS_TOKEN and SESSION_SECRET are required"):
        create_app(make_settings(token=None), None)
    with pytest.raises(RuntimeError, match="APP_ACCESS_TOKEN and SESSION_SECRET are required"):
        create_app(make_settings(secret=None), None)


def test_protected_html_redirects_to_login(client: TestClient) -> None:
    response = client.get("/")
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_protected_api_returns_401(client: TestClient) -> None:
    assert client.get("/api/ping").status_code == 401


def test_wrong_token_rejected(client: TestClient) -> None:
    response = client.post("/login", data={"token": "nope"}, headers=SAME_ORIGIN)
    assert response.status_code == 401
    assert "Wrong token" in response.text
    assert "set-cookie" not in response.headers


def test_login_then_access(client: TestClient) -> None:
    login(client)
    assert client.get("/").status_code == 200
    assert client.get("/api/ping").status_code == 200


def test_cross_origin_post_rejected(client: TestClient) -> None:
    login(client)
    response = client.post("/logout", headers={"Origin": "https://evil.example"})
    assert response.status_code == 403
    assert client.get("/").status_code == 200


def test_session_cookie_flags(client: TestClient) -> None:
    response = client.post("/login", data={"token": TOKEN}, headers=SAME_ORIGIN)
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "samesite=strict" in cookie


def test_docs_and_openapi_disabled(client: TestClient) -> None:
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404


def test_post_without_origin_or_referer_rejected(client: TestClient) -> None:
    assert client.post("/login", data={"token": TOKEN}).status_code == 403
    login(client)
    assert client.post("/logout").status_code == 403


def test_add_template_dir_extends_search_path(tmp_path: Path) -> None:
    (tmp_path / "extra.html").write_text("{{ value }}")
    add_template_dir(tmp_path)
    assert templates.get_template("extra.html").render(value="<b>") == "&lt;b&gt;"

"""Acceptance checks for specs/004-web.md."""

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import Depends, FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from jinja2 import BaseLoader, ChoiceLoader
from starlette.requests import Request
from starlette.routing import Mount

from backend.app.features.web.app import add_template_dir, create_app, get_session, templates
from backend.app.features.web.auth import require_user, same_origin
from backend.app.features.web.testing import (
    SAME_ORIGIN,
    TOKEN,
    EmptyBriefingStore,
    EmptyRunStore,
    login,
    make_settings,
)


@pytest.fixture
def app() -> FastAPI:
    application = create_app(make_settings(), None)
    application.state.briefing_store = EmptyBriefingStore()
    application.state.run_store = EmptyRunStore()

    @application.get("/api/ping", dependencies=[Depends(require_user)])
    async def ping() -> dict[str, bool]:
        return {"ok": True}

    return application


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app, follow_redirects=False)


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


@pytest.fixture
def restore_template_dirs() -> Iterator[None]:
    loader = templates.env.loader
    assert isinstance(loader, ChoiceLoader)
    count = len(loader.loaders)
    yield
    del cast(list[BaseLoader], loader.loaders)[count:]


@pytest.mark.usefixtures("restore_template_dirs")
def test_add_template_dir_extends_search_path(tmp_path: Path) -> None:
    (tmp_path / "extra.html").write_text("{{ value }}")
    add_template_dir(tmp_path)
    assert templates.get_template("extra.html").render(value="<b>") == "&lt;b&gt;"


def test_short_token_refused() -> None:
    for token in ("", "short-token"):
        with pytest.raises(RuntimeError, match="APP_ACCESS_TOKEN needs") as exc:
            create_app(make_settings(token=token), None)
        assert token not in str(exc.value) or token == ""


def test_short_session_secret_refused() -> None:
    for secret in ("", "x" * 31):
        with pytest.raises(RuntimeError, match="SESSION_SECRET needs") as exc:
            create_app(make_settings(secret=secret), None)
        assert secret not in str(exc.value) or secret == ""


def test_missing_token_field_rejected(client: TestClient) -> None:
    response = client.post("/login", data={}, headers=SAME_ORIGIN)
    assert response.status_code == 422
    assert "set-cookie" not in response.headers
    assert client.get("/").status_code == 303


def test_untrusted_host_rejected(client: TestClient) -> None:
    response = client.get("/login", headers={"Host": "evil.example"})
    assert response.status_code == 400


def test_origin_host_not_allowed_rejected() -> None:
    app = create_app(make_settings(allowed_hosts=["testserver", "other.test"]), None)
    client = TestClient(app, follow_redirects=False)
    # Origin matches neither allowed hosts nor the Host header.
    response = client.post("/login", data={"token": TOKEN}, headers={"Origin": "http://evil.test"})
    assert response.status_code == 403
    # Origin is an allowed host but differs from the Host header.
    response = client.post("/login", data={"token": TOKEN}, headers={"Origin": "http://other.test"})
    assert response.status_code == 403
    # Non-http scheme is refused.
    response = client.post("/login", data={"token": TOKEN}, headers={"Origin": "ftp://testserver"})
    assert response.status_code == 403


def test_origin_case_insensitive_ok(client: TestClient) -> None:
    response = client.post("/login", data={"token": TOKEN}, headers={"Origin": "HTTP://TestServer"})
    assert response.status_code == 303


def test_every_route_requires_login_and_posts_check_origin(app: FastAPI) -> None:
    def calls(route: APIRoute) -> set[Callable[..., Any]]:
        found: set[Callable[..., Any]] = set()
        stack = list(route.dependant.dependencies)
        while stack:
            dep = stack.pop()
            if dep.call is not None:
                found.add(dep.call)
            stack.extend(dep.dependencies)
        return found

    checked = 0
    for route in app.routes:
        if isinstance(route, Mount) and route.path == "/static":
            continue
        assert isinstance(route, APIRoute), f"unguarded route type: {route!r}"
        checked += 1
        public = route.path == "/login" and (route.methods or set()) <= {"GET", "POST"}
        if not public:
            assert require_user in calls(route), route.path
        if (route.methods or set()) - {"GET", "HEAD", "OPTIONS"}:
            assert same_origin in calls(route), route.path
    assert checked >= 5


async def test_get_session_without_sessionmaker_raises(app: FastAPI) -> None:
    request = Request({"type": "http", "app": app, "headers": []})
    with pytest.raises(RuntimeError):
        await get_session(request).__anext__()


def test_session_cookie_max_age_7_days(client: TestClient) -> None:
    response = client.post("/login", data={"token": TOKEN}, headers=SAME_ORIGIN)
    assert f"max-age={7 * 24 * 60 * 60}" in response.headers["set-cookie"].lower()


def test_malformed_origin_rejected(client: TestClient) -> None:
    response = client.post("/login", data={"token": TOKEN}, headers={"Origin": "http://["})
    assert response.status_code == 403


def test_security_headers_on_every_response(client: TestClient) -> None:
    responses = [
        client.get("/login"),
        client.get("/nope"),
        client.get("/", headers={"Host": "evil.example"}),
        client.post("/logout"),
    ]
    assert [r.status_code for r in responses] == [200, 404, 400, 403]
    for response in responses:
        assert response.headers["x-frame-options"] == "DENY"
        assert response.headers["content-security-policy"] == "frame-ancestors 'none'"


def test_session_cookie_name(client: TestClient) -> None:
    response = client.post("/login", data={"token": TOKEN}, headers=SAME_ORIGIN)
    assert response.headers["set-cookie"].startswith("daily_briefing_session=")


def test_security_headers_on_unhandled_error() -> None:
    application = create_app(make_settings(), None)

    @application.get("/boom")
    async def boom() -> None:
        raise ValueError("secret task text")

    client = TestClient(application, raise_server_exceptions=False)
    response = client.get("/boom")
    assert response.status_code == 500
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["content-security-policy"] == "frame-ancestors 'none'"
    assert "secret task text" not in response.text


def test_create_app_disables_langsmith_upload(monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "true")
    monkeypatch.setenv("LANGSMITH_API_KEY", "ls-secret")
    create_app(make_settings(), None)
    assert os.environ["LANGCHAIN_TRACING_V2"] == "false"
    assert "LANGSMITH_API_KEY" not in os.environ

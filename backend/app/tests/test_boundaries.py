"""The web process never imports a model client or the Google client, and never resolves
their secrets (standing rule 12; specs 011 and 014)."""

import subprocess
import sys
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from pytest import MonkeyPatch

from backend.app.cli import SERVE_SECRETS
from backend.app.features.config.settings import load_settings
from backend.app.features.web.app import create_app
from backend.app.features.web.testing import (
    SAME_ORIGIN,
    TOKEN,
    EmptyBriefingStore,
    EmptyRunStore,
)

ROOT = Path(__file__).resolve().parents[3]
FORBIDDEN = ("openai", "backend.app.features.llm.client", "backend.app.features.calendar.google")
SCRIPT = f"""
import importlib, sys
mods = [
    "backend.app.features.web.app",
    "backend.app.features.approvals.routes",
    "backend.app.features.memory.routes",
]
for name in mods:
    importlib.import_module(name)
from backend.app.features.web.app import create_app
from backend.app.features.web.testing import make_settings
create_app(make_settings(), None)  # imports the lazily loaded routers too
print([name in sys.modules for name in {FORBIDDEN!r}])
"""


def test_web_import_graph_has_no_model_or_google_client() -> None:
    result = subprocess.run(  # noqa: S603 - fixed script, current interpreter
        [sys.executable, "-c", SCRIPT], capture_output=True, text=True, check=True, cwd=ROOT
    )
    assert result.stdout.strip() == "[False, False, False]"


class RecordingResolver:
    def __init__(self, values: dict[str, str]) -> None:
        self.values = values
        self.lookups: list[str] = []

    def resolve(self, service: str) -> str:
        self.lookups.append(service)
        return self.values[service]


def test_create_app_resolves_no_model_or_google_secret(monkeypatch: MonkeyPatch) -> None:
    env = {
        "DATABASE_URL": "keychain:svc-db",
        "OPENROUTER_API_KEY": "keychain:svc-openrouter",
        "GOOGLE_CLIENT_ID": "keychain:svc-gid",
        "GOOGLE_CLIENT_SECRET": "keychain:svc-gsecret",
        "GOOGLE_REFRESH_TOKEN": "keychain:svc-grefresh",
        "APP_ACCESS_TOKEN": "keychain:svc-token",
        "SESSION_SECRET": "keychain:svc-session",
        "ALLOWED_HOSTS": "testserver",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    resolver = RecordingResolver(
        {
            "svc-db": "postgresql+psycopg://u:p@localhost/db",
            "svc-token": TOKEN,
            "svc-session": "s" * 32,
        }
    )
    settings = load_settings(resolver=resolver, resolve=SERVE_SECRETS, _env_file=None)
    app = create_app(settings, None)
    app.state.briefing_store = EmptyBriefingStore()
    app.state.run_store = EmptyRunStore()
    with TestClient(app, follow_redirects=False) as client:
        assert client.post("/login", data={"token": TOKEN}, headers=SAME_ORIGIN).status_code == 303
        assert client.get("/").status_code == 200
    assert sorted(resolver.lookups) == ["svc-db", "svc-session", "svc-token"]
    assert settings.openrouter_api_key is None
    assert settings.google_client_id is None
    assert settings.google_client_secret is None
    assert settings.google_refresh_token is None


DELIVERY_ENV = {
    "DATABASE_URL": "keychain:svc-db",
    "OPENROUTER_API_KEY": "keychain:svc-openrouter",
    "APP_ACCESS_TOKEN": "keychain:svc-token",
    "SESSION_SECRET": "keychain:svc-session",
    "SMTP_PASSWORD": "keychain:svc-smtp",
    "SLACK_WEBHOOK_URL": "keychain:svc-slack",
    "SMTP_HOST": "smtp.example.com",
    "SMTP_USERNAME": "owner",
    "DELIVERY_EMAIL_FROM": "briefing@example.com",
    "DELIVERY_EMAIL_TO": "me@example.com",
    "CALENDAR_SOURCE": "fixture",
}
DELIVERY_VALUES = {
    "svc-db": "postgresql+psycopg://u:p@localhost/db",
    "svc-openrouter": "sk-test",
    "svc-token": TOKEN,
    "svc-session": "s" * 32,
    "svc-smtp": "pw",
    "svc-slack": "https://hooks.slack.com/services/T000/B000/not-a-real-hook",
}


def test_delivery_secrets_resolved_only_for_enabled_channels(monkeypatch: MonkeyPatch) -> None:
    from backend.app import cli

    for key, value in DELIVERY_ENV.items():
        monkeypatch.setenv(key, value)
    expected = {
        "": [],
        "email": ["svc-smtp"],
        "slack": ["svc-slack"],
        "email,slack": ["svc-slack", "svc-smtp"],
    }
    seen: dict[tuple[str, str], list[str]] = {}
    for channels in expected:
        monkeypatch.setenv("DELIVERY_CHANNELS", channels)
        for command in ("serve", "run"):
            resolver = RecordingResolver(DELIVERY_VALUES)
            loaded: list[Any] = []

            def fake_load(
                resolver: RecordingResolver = resolver, loaded: list[Any] = loaded, **kw: Any
            ) -> Any:
                settings = load_settings(resolver=resolver, _env_file=None, **kw)
                loaded.append(settings)
                return settings

            async def fake_run(*args: Any) -> int:
                return 0

            monkeypatch.setattr(cli, "load_settings", fake_load)
            monkeypatch.setattr(cli, "_serve", lambda settings, port, host: None)
            monkeypatch.setattr(cli, "_run", fake_run)
            assert cli.main([command]) == 0
            seen[(channels, command)] = sorted(resolver.lookups)
            settings = loaded[0]
            assert (settings.smtp_password is not None) == ("email" in channels)
            assert (settings.slack_webhook_url is not None) == ("slack" in channels)
    for channels, delivery in expected.items():
        serve_base = ["svc-db", "svc-session", "svc-token"]
        assert seen[(channels, "serve")] == sorted([*serve_base, *delivery])
        assert seen[(channels, "run")] == sorted(["svc-db", "svc-openrouter", *delivery])
    # With delivery off the serve set is exactly the base set the web process always had.
    assert seen[("", "serve")] == sorted(
        f"svc-{n}" for n in ("db", "session", "token")
    ) and SERVE_SECRETS == ("database_url", "app_access_token", "session_secret")


def test_demo_mode_commands_resolve_no_secret(monkeypatch: MonkeyPatch) -> None:
    """With `DEMO_MODE=true` the same keychain references are refused, never looked up."""
    from backend.app import cli

    for key, value in DELIVERY_ENV.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("DELIVERY_CHANNELS", "email,slack")
    monkeypatch.setenv("DEMO_MODE", "true")
    ran: list[str] = []
    monkeypatch.setattr(cli, "_serve", lambda settings, port, host: ran.append("serve"))
    monkeypatch.setattr(cli, "_migrate", lambda: ran.append("migrate"))
    for argv in (["serve"], ["migrate"], ["demo", "seed"], ["demo", "run"]):
        resolver = RecordingResolver(DELIVERY_VALUES)

        def fake_load(resolver: RecordingResolver = resolver, **kw: Any) -> Any:
            return load_settings(resolver=resolver, _env_file=None, **kw)

        monkeypatch.setattr(cli, "load_settings", fake_load)
        assert cli.main(argv) == 2, argv
        assert resolver.lookups == [], argv
    assert ran == []

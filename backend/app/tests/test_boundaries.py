"""The web process never imports a model client or the Google client, and never resolves
their secrets (standing rule 12; specs 011 and 014)."""

import subprocess
import sys
from pathlib import Path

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
mods = ["backend.app.features.web.app", "backend.app.features.approvals.routes"]
for name in mods:
    importlib.import_module(name)
try:
    importlib.import_module("backend.app.features.memory.routes")
except ModuleNotFoundError as exc:
    if exc.name not in ("backend.app.features.memory", "backend.app.features.memory.routes"):
        raise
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

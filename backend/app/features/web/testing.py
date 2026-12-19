"""Shared helpers for web tests: same-origin header, token, settings factory, login."""

import uuid
from datetime import date, datetime

from fastapi.testclient import TestClient
from pydantic import SecretStr

from backend.app.features.briefing.store import BriefingView
from backend.app.features.config.settings import Settings
from backend.app.features.runs.repo import RunSummary, RunView

TOKEN = "correct-token-0123456"  # noqa: S105
SECRET = "s" * 32  # noqa: S105
SAME_ORIGIN = {"Origin": "http://testserver"}


def make_settings(
    token: str | None = TOKEN,
    secret: str | None = SECRET,
    allowed_hosts: list[str] | None = None,
) -> Settings:
    return Settings(  # type: ignore[call-arg]
        _env_file=None,
        app_access_token=SecretStr(token) if token is not None else None,
        session_secret=SecretStr(secret) if secret is not None else None,
        allowed_hosts=allowed_hosts or ["testserver"],
    )


def login(client: TestClient) -> None:
    response = client.post("/login", data={"token": TOKEN}, headers=SAME_ORIGIN)
    assert response.status_code == 303  # noqa: S101


class EmptyBriefingStore:
    """A briefing reader with nothing stored, for tests that need no database."""

    async def latest_for(self, day: date) -> BriefingView | None:
        return None

    async def latest(self) -> BriefingView | None:
        return None


class EmptyRunStore:
    """A run reader with no runs, for tests that need no database."""

    async def get_run(self, run_id: uuid.UUID) -> RunView | None:
        return None

    async def list_runs(
        self, before: datetime | None, *, before_id: uuid.UUID | None = None, limit: int = 20
    ) -> list[RunSummary]:
        return []

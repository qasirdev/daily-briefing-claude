"""Acceptance check for spec 006 (auth helper requests only the read-only scope)."""

from pathlib import Path
from typing import Any

import pytest

from backend.app.features.calendar import auth_cli
from backend.app.features.calendar.google import READONLY_SCOPE


class _Creds:
    refresh_token = "1//fake-refresh"  # noqa: S105


class _Flow:
    def run_local_server(self, **kwargs: Any) -> _Creds:
        assert kwargs["port"] == 0
        return _Creds()


def test_auth_cli_requests_only_readonly_scope(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: dict[str, Any] = {}

    def fake_from_client_config(config: dict[str, Any], scopes: list[str], **kw: Any) -> _Flow:
        seen["scopes"] = scopes
        return _Flow()

    monkeypatch.setattr(
        "backend.app.features.calendar.auth_cli.InstalledAppFlow.from_client_config",
        staticmethod(fake_from_client_config),
    )
    monkeypatch.chdir(tmp_path)
    auth_cli.run_google_auth("cid", "csecret")
    out = capsys.readouterr().out
    assert seen["scopes"] == [READONLY_SCOPE]
    assert "1//fake-refresh" in out
    assert "security add-generic-password -s daily-briefing-google-refresh-token" in out
    assert list(tmp_path.iterdir()) == []

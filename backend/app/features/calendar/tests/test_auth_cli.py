"""Acceptance check for spec 006 (auth helper requests only the read-only scope)."""

from pathlib import Path
from typing import Any

import pytest

from backend.app.features.calendar import auth_cli
from backend.app.features.calendar.google import READONLY_SCOPE


class _Creds:
    def __init__(self, refresh_token: str | None = "1//fake-refresh") -> None:  # noqa: S107
        self.refresh_token = refresh_token


class _Flow:
    token: str | None = "1//fake-refresh"  # noqa: S105
    kwargs: dict[str, Any] = {}

    def run_local_server(self, **kwargs: Any) -> _Creds:
        type(self).kwargs = kwargs
        return _Creds(type(self).token)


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
    assert _Flow.kwargs["port"] == 0
    assert _Flow.kwargs["prompt"] == "consent"
    assert _Flow.kwargs["access_type"] == "offline"
    assert "1//fake-refresh" in out
    assert "security add-generic-password -s daily-briefing-google-refresh-token" in out
    assert list(tmp_path.iterdir()) == []


def test_auth_cli_fails_without_refresh_token(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(_Flow, "token", None)
    monkeypatch.setattr(
        "backend.app.features.calendar.auth_cli.InstalledAppFlow.from_client_config",
        staticmethod(lambda config, scopes, **kw: _Flow()),
    )
    with pytest.raises(SystemExit) as exit_info:
        auth_cli.run_google_auth("cid", "csecret")
    assert exit_info.value.code != 0
    captured = capsys.readouterr()
    assert "None" not in captured.out
    assert "refresh token" in captured.err.lower()

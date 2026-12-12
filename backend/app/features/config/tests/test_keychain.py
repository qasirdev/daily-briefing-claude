import subprocess
from typing import Any

import pytest

from backend.app.features.config.keychain import (
    DictResolver,
    KeychainResolver,
    SecretNotFoundError,
    is_ref,
)


def _fake_run(
    calls: list[tuple[list[str], dict[str, Any]]], returncode: int = 0, stdout: str = "s3cret\n"
) -> Any:
    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, returncode, stdout=stdout, stderr="SECRET-STDERR")

    return run


def test_resolve_calls_security_with_list_argv(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[list[str], dict[str, Any]]] = []
    monkeypatch.setattr(subprocess, "run", _fake_run(calls))
    value = KeychainResolver().resolve("daily-briefing-openrouter")
    assert value == "s3cret"
    argv, kwargs = calls[0]
    assert argv == [
        "/usr/bin/security",
        "find-generic-password",
        "-s",
        "daily-briefing-openrouter",
        "-w",
    ]
    assert kwargs["timeout"] == 5.0


def test_missing_item_raises_without_output(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subprocess, "run", _fake_run([], returncode=44))
    with pytest.raises(SecretNotFoundError) as err:
        KeychainResolver().resolve("svc")
    assert "svc" in str(err.value)
    assert "SECRET-STDERR" not in str(err.value)


@pytest.mark.parametrize("name", ["-a", "x y", ""])
def test_rejects_service_names_that_look_like_options(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    calls: list[tuple[list[str], dict[str, Any]]] = []
    monkeypatch.setattr(subprocess, "run", _fake_run(calls))
    with pytest.raises(ValueError):
        KeychainResolver().resolve(name)
    assert calls == []


def test_empty_secret_is_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subprocess, "run", _fake_run([], stdout="  \n"))
    with pytest.raises(SecretNotFoundError, match="svc"):
        KeychainResolver().resolve("svc")


def test_timeout_maps_to_secret_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(argv, 5.0)

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(SecretNotFoundError):
        KeychainResolver().resolve("svc")


def test_dict_resolver_and_is_ref() -> None:
    assert DictResolver({"a": "b"}).resolve("a") == "b"
    with pytest.raises(SecretNotFoundError):
        DictResolver({}).resolve("a")
    assert is_ref("keychain:x")
    assert not is_ref("plain")

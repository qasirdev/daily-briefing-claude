from __future__ import annotations

import io
import os
from pathlib import Path

import pytest
from hooklib import payload_cwd, read_payload, resolve_tool


def plant(root: Path, rel: str) -> Path:
    f = root / rel
    f.parent.mkdir(parents=True)
    f.write_text("#!/bin/sh\n")
    f.chmod(0o755)
    return f


def test_local_node_modules_used_when_allowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", "")
    f = plant(tmp_path, "node_modules/.bin/gitleaks")
    assert resolve_tool("gitleaks", tmp_path) == str(f)


def test_local_venv_preferred_over_node_modules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", "")
    plant(tmp_path, "node_modules/.bin/gitleaks")
    f = plant(tmp_path, ".venv/bin/gitleaks")
    assert resolve_tool("gitleaks", tmp_path) == str(f)


def test_planted_binary_ignored_without_allow_local(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", "")
    plant(tmp_path, "node_modules/.bin/gitleaks")
    assert resolve_tool("gitleaks", tmp_path, allow_local=False) is None


def test_path_lookup_used(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bindir = tmp_path / "bin"
    f = plant(bindir.parent, "bin/tool")
    monkeypatch.setenv("PATH", os.fspath(bindir))
    assert resolve_tool("tool", tmp_path / "x", allow_local=False) == str(f)


def test_read_payload_bad_json_and_cwd() -> None:
    assert read_payload(io.StringIO("nope")) == {}
    assert payload_cwd({"cwd": "/a"}) == Path("/a")
    assert payload_cwd({}) == Path.cwd()

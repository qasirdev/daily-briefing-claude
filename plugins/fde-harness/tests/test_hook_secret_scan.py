from __future__ import annotations

import io
import json
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import hook_secret_scan
import pytest
from hook_secret_scan import is_commit_command, main


@pytest.mark.parametrize(
    "cmd",
    [
        "git commit -m 'x'",
        "cd a && git commit -am x",
        "git -C repo commit",
        "git add . ; git commit",
    ],
)
def test_detects_commit(cmd: str) -> None:
    assert is_commit_command(cmd)


@pytest.mark.parametrize(
    "cmd", ["git status", "git log --grep commit", "git commit-tree abc", "echo commit"]
)
def test_ignores_non_commit(cmd: str) -> None:
    assert not is_commit_command(cmd)


class FakeRunner:
    def __init__(self, result: subprocess.CompletedProcess[str] | Exception) -> None:
        self.result = result
        self.calls: list[tuple[list[str], Path, float]] = []

    def __call__(
        self, argv: Sequence[str], cwd: Path, timeout: float
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append((list(argv), cwd, timeout))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def cp(rc: int, out: str = "", err: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], rc, out, err)


def payload(command: str, tool: str = "Bash") -> io.StringIO:
    data: dict[str, Any] = {"tool_name": tool, "tool_input": {"command": command}, "cwd": "."}
    return io.StringIO(json.dumps(data))


def test_non_commit_allowed_without_running_gitleaks() -> None:
    runner = FakeRunner(cp(0))
    assert main(payload("git status"), io.StringIO(), runner) == 0
    assert runner.calls == []


def test_clean_scan_allows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hook_secret_scan, "resolve_tool", lambda name, cwd: "/bin/gitleaks")
    runner = FakeRunner(cp(0))
    assert main(payload("git commit -m x"), io.StringIO(), runner) == 0
    assert runner.calls[0][0] == [
        "/bin/gitleaks",
        "git",
        "--pre-commit",
        "--staged",
        "--redact",
        "--no-banner",
    ]


def test_leak_blocks_with_output(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hook_secret_scan, "resolve_tool", lambda name, cwd: "/bin/gitleaks")
    err = io.StringIO()
    runner = FakeRunner(cp(1, out="Finding: AKIA..."))
    assert main(payload("git commit -m x"), err, runner) == 2
    assert "Finding" in err.getvalue()


def test_missing_gitleaks_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hook_secret_scan, "resolve_tool", lambda name, cwd: None)
    err = io.StringIO()
    runner = FakeRunner(cp(0))
    assert main(payload("git commit -m x"), err, runner) == 2
    assert "brew install gitleaks" in err.getvalue()
    assert runner.calls == []


def test_timeout_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hook_secret_scan, "resolve_tool", lambda name, cwd: "/bin/gitleaks")
    err = io.StringIO()
    runner = FakeRunner(subprocess.TimeoutExpired("gitleaks", 60))
    assert main(payload("git commit -m x"), err, runner) == 2
    assert "secret scan timed out" in err.getvalue()


def test_non_bash_tool_allowed() -> None:
    runner = FakeRunner(cp(0))
    assert main(payload("git commit -m x", tool="Edit"), io.StringIO(), runner) == 0
    assert runner.calls == []


def test_malformed_stdin_allowed() -> None:
    assert main(io.StringIO("not json"), io.StringIO(), FakeRunner(cp(0))) == 0

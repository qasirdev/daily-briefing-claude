"""Tests for the format-on-edit PostToolUse hook."""

from __future__ import annotations

import io
import json
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import hook_format_on_edit
import pytest
from hook_format_on_edit import commands_for, main

RUFF = "/fake/ruff"
PRETTIER = "/fake/prettier"


@pytest.fixture(autouse=True)
def fake_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        hook_format_on_edit, "resolve_tool", lambda name, cwd, **kw: f"/fake/{name}"
    )


class Recorder:
    def __init__(self, results: dict[str, tuple[int, str]] | None = None) -> None:
        self.calls: list[tuple[list[str], Path, float]] = []
        self.results = results or {}
        self.git_calls: list[tuple[list[str], Path, float]] = []
        self.root: Path | None = None

    def __call__(
        self, argv: Sequence[str], cwd: Path, timeout: float
    ) -> subprocess.CompletedProcess[str]:
        if list(argv[:2]) == ["git", "rev-parse"]:
            self.git_calls.append((list(argv), cwd, timeout))
            if self.root is None:
                return subprocess.CompletedProcess(list(argv), 128, "", "")
            return subprocess.CompletedProcess(list(argv), 0, f"{self.root}\n", "")
        self.calls.append((list(argv), cwd, timeout))
        key = " ".join(argv[1:3])
        rc, out = self.results.get(key, (0, ""))
        return subprocess.CompletedProcess(list(argv), rc, out, "")


def run(cwd: Path, file_path: Any, runner: Recorder, *, create: bool = True) -> tuple[int, str]:
    if create and isinstance(file_path, str) and file_path.strip():
        target = cwd / file_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x = 1\n")
    payload = {"tool_name": "Edit", "tool_input": {"file_path": file_path}, "cwd": str(cwd)}
    err = io.StringIO()
    return main(io.StringIO(json.dumps(payload)), err, runner), err.getvalue()


def test_python_gets_ruff_format_then_fix(tmp_path: Path) -> None:
    assert commands_for(Path("a.py"), tmp_path) == [
        [RUFF, "format", "a.py"],
        [RUFF, "check", "--fix", "a.py"],
    ]


def test_ts_gets_prettier(tmp_path: Path) -> None:
    assert commands_for(Path("a.tsx"), tmp_path)[0][-2:] == ["--write", "a.tsx"]
    assert commands_for(Path("A.TS"), tmp_path) == [[PRETTIER, "--write", "A.TS"]]


def test_markdown_has_no_formatter(tmp_path: Path) -> None:
    assert commands_for(Path("a.md"), tmp_path) == []


def test_missing_tool_skips(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hook_format_on_edit, "resolve_tool", lambda name, cwd, **kw: None)
    assert commands_for(Path("a.py"), tmp_path) == []
    runner = Recorder()
    assert run(tmp_path, "a.py", runner) == (0, "")
    assert runner.calls == []


def test_path_with_spaces_is_one_argv_item(tmp_path: Path) -> None:
    runner = Recorder()
    code, _ = run(tmp_path, "docs/x y.py", runner)
    assert code == 0
    assert [c[0] for c in runner.calls] == [
        [RUFF, "format", "docs/x y.py"],
        [RUFF, "check", "--fix", "docs/x y.py"],
    ]
    assert all(c[1] == tmp_path and c[2] == 30 for c in runner.calls)


def test_unfixable_lint_returns_2(tmp_path: Path) -> None:
    code, err = run(tmp_path, "a.py", Recorder({"check --fix": (1, "E999 bad")}))
    assert code == 2
    assert "E999" in err


def test_format_failure_continues_to_check(tmp_path: Path) -> None:
    runner = Recorder({"format a.py": (2, "")})
    code, err = run(tmp_path, "a.py", runner)
    assert code == 0
    assert len(runner.calls) == 2
    assert err


def test_prettier_failure_returns_0(tmp_path: Path) -> None:
    code, err = run(tmp_path, "a.json", Recorder({"--write a.json": (1, "")}))
    assert code == 0
    assert err


def test_timeout_returns_0(tmp_path: Path) -> None:
    def boom(argv: Sequence[str], cwd: Path, timeout: float) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(list(argv), timeout)

    target = tmp_path / "a.py"
    target.write_text("x = 1\n")
    payload = {"tool_input": {"file_path": "a.py"}, "cwd": str(tmp_path)}
    err = io.StringIO()
    assert main(io.StringIO(json.dumps(payload)), err, boom) == 0
    assert "timed out" in err.getvalue()


def test_oserror_returns_0(tmp_path: Path) -> None:
    def boom(argv: Sequence[str], cwd: Path, timeout: float) -> subprocess.CompletedProcess[str]:
        raise OSError("nope")

    (tmp_path / "a.py").write_text("x = 1\n")
    payload = {"tool_input": {"file_path": "a.py"}, "cwd": str(tmp_path)}
    assert main(io.StringIO(json.dumps(payload)), io.StringIO(), boom) == 0


@pytest.mark.parametrize("value", [None, "", "   ", 5, ["a.py"]])
def test_missing_file_path_returns_0(tmp_path: Path, value: Any) -> None:
    runner = Recorder()
    assert run(tmp_path, value, runner) == (0, "")
    assert runner.calls == []


def test_malformed_stdin_returns_0() -> None:
    assert main(io.StringIO("not json"), io.StringIO(), Recorder()) == 0


def test_deleted_file_runs_nothing(tmp_path: Path) -> None:
    runner = Recorder()
    assert run(tmp_path, "gone.py", runner, create=False) == (0, "")
    assert runner.calls == []


def test_tools_resolve_from_repo_root_in_subdirectory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Path] = []

    def spy(name: str, cwd: Path, **kw: Any) -> str:
        seen.append(cwd)
        return f"/fake/{name}"

    monkeypatch.setattr(hook_format_on_edit, "resolve_tool", spy)
    sub = tmp_path / "pkg"
    sub.mkdir()
    runner = Recorder()
    runner.root = tmp_path
    code, _ = run(sub, "a.py", runner)
    assert code == 0
    assert seen and set(seen) == {tmp_path}
    assert runner.git_calls == [(["git", "rev-parse", "--show-toplevel"], sub, 10)]
    assert all(c[1] == sub for c in runner.calls)


def test_git_failure_falls_back_to_payload_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Path] = []

    def spy(name: str, cwd: Path, **kw: Any) -> str:
        seen.append(cwd)
        return f"/fake/{name}"

    monkeypatch.setattr(hook_format_on_edit, "resolve_tool", spy)
    assert run(tmp_path, "a.py", Recorder())[0] == 0
    assert set(seen) == {tmp_path}

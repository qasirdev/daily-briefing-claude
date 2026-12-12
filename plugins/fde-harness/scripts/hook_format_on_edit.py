#!/usr/bin/env python3
"""PostToolUse hook: format and lint the file Claude just edited.

Python goes through `ruff format` then `ruff check --fix`; web files go through prettier.
Exit 2 (stderr shown to Claude) only when `ruff check --fix` leaves errors it could not fix.
Tooling failures (missing tool, timeout, crash) never block: they leave a note and exit 0.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import TextIO

sys.path.insert(0, str(Path(__file__).resolve().parent))

from hooklib import Runner, default_runner, payload_cwd, read_payload, resolve_tool  # noqa: E402

TIMEOUT = 30
GIT_TIMEOUT = 10
PRETTIER_SUFFIXES = {".ts", ".tsx", ".js", ".jsx", ".json", ".css"}


def commands_for(path: Path, cwd: Path) -> list[list[str]]:
    """Formatter commands for `path`; empty when no formatter applies or the tool is missing."""
    suffix = path.suffix.lower()
    target = str(path)
    if suffix == ".py":
        ruff = resolve_tool("ruff", cwd)
        if ruff is None:
            return []
        return [[ruff, "format", target], [ruff, "check", "--fix", target]]
    if suffix in PRETTIER_SUFFIXES:
        prettier = resolve_tool("prettier", cwd)
        if prettier is None:
            return []
        return [[prettier, "--write", target]]
    return []


def repo_root(cwd: Path, runner: Runner) -> Path:
    """Git top-level for cwd, or cwd itself when git cannot say."""
    try:
        top = runner(["git", "rev-parse", "--show-toplevel"], cwd, GIT_TIMEOUT)
    except (subprocess.TimeoutExpired, OSError):
        return cwd
    line = (top.stdout or "").strip()
    return Path(line) if top.returncode == 0 and line else cwd


def main(stdin: TextIO, err: TextIO, runner: Runner = default_runner) -> int:
    payload = read_payload(stdin)
    tool_input = payload.get("tool_input")
    file_path = tool_input.get("file_path") if isinstance(tool_input, dict) else None
    if not isinstance(file_path, str) or not file_path.strip():
        return 0
    cwd = payload_cwd(payload)
    path = Path(file_path)
    if not (cwd / path).is_file():
        return 0
    commands = commands_for(path, repo_root(cwd, runner))
    for index, argv in enumerate(commands):
        label = " ".join(Path(argv[0]).name if i == 0 else a for i, a in enumerate(argv[:-1]))
        try:
            result = runner(argv, cwd, TIMEOUT)
        except subprocess.TimeoutExpired:
            err.write(f"format-on-edit: `{label}` timed out after {TIMEOUT}s; skipped.\n")
            return 0
        except OSError as exc:
            err.write(f"format-on-edit: `{label}` could not run ({exc}); skipped.\n")
            return 0
        if result.returncode == 0:
            continue
        is_lint = Path(argv[0]).name == "ruff" and argv[1] == "check"
        if is_lint:
            report = (result.stdout or "") + (result.stderr or "")
            err.write(report or f"format-on-edit: ruff check failed for {file_path}.\n")
            return 2
        err.write(f"format-on-edit: `{label}` exited {result.returncode} for {file_path}.\n")
        if index == len(commands) - 1:
            return 0
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.stdin, sys.stderr))

#!/usr/bin/env python3
"""Stop hook: run the project checks before Claude may finish.

Exit 2 (stderr shown to Claude) when the checks fail, so Claude goes back once and fixes them.
Everything else lets Claude stop: already continuing from a Stop hook, not a git repo, nothing
changed, checks pass, or the gate itself could not run (exit 1, shown to the user only).
This is a convenience gate; CI is the real one.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import TextIO

sys.path.insert(0, str(Path(__file__).resolve().parent))

from hooklib import Runner, default_runner, payload_cwd, read_payload  # noqa: E402

DEFAULT_COMMAND = ["make", "check"]
GIT_TIMEOUT = 10
TEST_TIMEOUT = 840
TAIL_LINES = 60


def load_test_command(cwd: Path) -> list[str]:
    """Test command from `.claude/fde-harness.json`, or `make check` when absent or unusable."""
    try:
        data = json.loads((cwd / ".claude" / "fde-harness.json").read_text())
    except (OSError, ValueError):
        return list(DEFAULT_COMMAND)
    value = data.get("test_command") if isinstance(data, dict) else None
    if not isinstance(value, str) or not value.strip():
        return list(DEFAULT_COMMAND)
    try:
        argv = shlex.split(value)
    except ValueError:
        return list(DEFAULT_COMMAND)
    return argv or list(DEFAULT_COMMAND)


def repo_root(cwd: Path, runner: Runner) -> Path | None:
    """Top of the git work tree containing cwd; None on any git problem."""
    try:
        top = runner(["git", "rev-parse", "--show-toplevel"], cwd, GIT_TIMEOUT)
    except (subprocess.TimeoutExpired, OSError):
        return None
    line = (top.stdout or "").strip()
    return Path(line) if top.returncode == 0 and line else None


def has_changes(root: Path, runner: Runner) -> bool:
    """True only when the work tree at root has uncommitted changes; any git problem is False."""
    try:
        status = runner(["git", "status", "--porcelain"], root, GIT_TIMEOUT)
    except (subprocess.TimeoutExpired, OSError):
        return False
    return status.returncode == 0 and bool((status.stdout or "").strip())


def main(stdin: TextIO, err: TextIO, runner: Runner = default_runner) -> int:
    payload = read_payload(stdin)
    if payload.get("stop_hook_active") is True:
        return 0
    if os.environ.get("FDE_HARNESS_TEST_GATE", "").strip().lower() == "off":
        return 0
    root = repo_root(payload_cwd(payload), runner)
    if root is None or not has_changes(root, runner):
        return 0
    cwd = root
    command = load_test_command(cwd)
    label = " ".join(command)
    try:
        result = runner(command, cwd, TEST_TIMEOUT)
    except subprocess.TimeoutExpired:
        err.write(f"test gate timed out; run {label} manually\n")
        return 1
    except OSError as exc:
        err.write(f"test gate could not run {label}: {exc}\n")
        return 1
    if result.returncode == 0:
        return 0
    lines = (result.stdout or "").splitlines() + (result.stderr or "").splitlines()
    err.write("Checks failed — fix before finishing:\n")
    err.write("\n".join(lines[-TAIL_LINES:]) + "\n")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.stdin, sys.stderr))

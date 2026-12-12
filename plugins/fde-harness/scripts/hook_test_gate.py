#!/usr/bin/env python3
"""Stop hook: run the project checks before Claude may finish.

Exit 2 (stderr shown to Claude) when the checks fail, so Claude goes back once and fixes them.
Everything else lets Claude stop: already continuing from a Stop hook, not a git repo, nothing
changed, checks pass, or the gate itself could not run (exit 1, shown to the user only).
This is a convenience gate; CI is the real one.
"""

from __future__ import annotations

import json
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


def has_changes(cwd: Path, runner: Runner) -> bool:
    """True only when cwd is a git work tree with uncommitted changes; any git problem is False."""
    try:
        inside = runner(["git", "rev-parse", "--is-inside-work-tree"], cwd, GIT_TIMEOUT)
        if inside.returncode != 0:
            return False
        status = runner(["git", "status", "--porcelain"], cwd, GIT_TIMEOUT)
    except (subprocess.TimeoutExpired, OSError):
        return False
    return status.returncode == 0 and bool((status.stdout or "").strip())


def main(stdin: TextIO, err: TextIO, runner: Runner = default_runner) -> int:
    payload = read_payload(stdin)
    if payload.get("stop_hook_active") is True:
        return 0
    cwd = payload_cwd(payload)
    if not has_changes(cwd, runner):
        return 0
    command = load_test_command(cwd)
    label = " ".join(command)
    try:
        result = runner(command, cwd, TEST_TIMEOUT)
    except subprocess.TimeoutExpired:
        err.write("test gate timed out; run make check manually\n")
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

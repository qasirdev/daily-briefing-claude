#!/usr/bin/env python3
"""Stop hook: run the project checks before Claude may finish.

The command is `test_command` from `.claude/fde-harness.json`; without one, `make check` when
`make -n check` succeeds; otherwise the gate skips with a one-line note (planning call 8).

Exit 2 (stderr shown to Claude) when the checks fail, so Claude goes back once and fixes them.
Everything else lets Claude stop: already continuing from a Stop hook, not a git repo, nothing
changed, no test command, or checks pass (exit 0). When the gate itself cannot run (a timeout,
a missing tool, a present but invalid `test_command`, or a malformed config file), it exits 1:
the message is shown to the user, and Claude is not blocked. This is a convenience gate; CI is
the real one.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import TextIO

sys.path.insert(0, str(Path(__file__).resolve().parent))

from hooklib import (  # noqa: E402
    INVALID_CONFIG,
    InvalidConfig,
    Runner,
    default_runner,
    load_config,
    payload_cwd,
    read_payload,
)

DEFAULT_COMMAND = ["make", "check"]
PROBE_COMMAND = ["make", "-n", "check"]
NO_COMMAND = "fde-harness: no test command configured"
INVALID_COMMAND = "fde-harness: invalid test_command in .claude/fde-harness.json"
GIT_TIMEOUT = 10
PROBE_TIMEOUT = 10
TEST_TIMEOUT = 840
TAIL_LINES = 60


class InvalidTestCommand(ValueError):
    """`test_command` is present but not a non-empty, shell-parseable string."""


def load_test_command(cwd: Path) -> list[str] | None:
    """`test_command` from `.claude/fde-harness.json`; None when the key is absent.

    Raises InvalidTestCommand when the key is present but unusable, and InvalidConfig when
    the file itself is malformed, so a typo is reported instead of silently turning the gate
    off.
    """
    config = load_config(cwd)
    if "test_command" not in config:
        return None
    value = config["test_command"]
    if not isinstance(value, str):
        raise InvalidTestCommand(INVALID_COMMAND)
    try:
        argv = shlex.split(value)
    except ValueError as exc:
        raise InvalidTestCommand(INVALID_COMMAND) from exc
    if not argv:
        raise InvalidTestCommand(INVALID_COMMAND)
    return argv


def resolve_test_command(cwd: Path, runner: Runner) -> list[str] | None:
    """The configured command, else `make check` if the repo has that target, else None."""
    configured = load_test_command(cwd)
    if configured is not None:
        return configured
    try:
        probe = runner(PROBE_COMMAND, cwd, PROBE_TIMEOUT)
    except (subprocess.TimeoutExpired, OSError):
        return None
    return list(DEFAULT_COMMAND) if probe.returncode == 0 else None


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
    try:
        command = resolve_test_command(cwd, runner)
    except InvalidTestCommand:
        err.write(INVALID_COMMAND + "\n")
        return 1
    except InvalidConfig:
        err.write(INVALID_CONFIG + "\n")
        return 1
    if command is None:
        err.write(NO_COMMAND + "\n")
        return 0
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

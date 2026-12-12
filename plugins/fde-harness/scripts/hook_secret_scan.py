#!/usr/bin/env python3
"""PreToolUse hook: scan staged changes with gitleaks before `git commit`. Fails closed."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path
from typing import TextIO

sys.path.insert(0, str(Path(__file__).resolve().parent))

from hooklib import Runner, default_runner, payload_cwd, read_payload, resolve_tool  # noqa: E402

COMMIT = re.compile(r"(?:^|[;&|]\s*|&&\s*)git(?:\s+-C\s+\S+)?\s+commit(?:\s|$)")
TIMEOUT_S = 60.0


def is_commit_command(command: str) -> bool:
    return bool(COMMIT.search(command))


def main(stdin: TextIO, err: TextIO, runner: Runner = default_runner) -> int:
    payload = read_payload(stdin)
    if payload.get("tool_name") != "Bash":
        return 0
    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str) or not is_commit_command(command):
        return 0
    cwd = payload_cwd(payload)
    gitleaks = resolve_tool("gitleaks", cwd)
    if gitleaks is None:
        err.write(
            "Blocked: gitleaks not found, cannot scan for secrets. Run: brew install gitleaks\n"
        )
        return 2
    argv = [gitleaks, "git", "--pre-commit", "--staged", "--redact", "--no-banner"]
    try:
        result = runner(argv, cwd, TIMEOUT_S)
    except subprocess.TimeoutExpired:
        err.write("Blocked: secret scan timed out.\n")
        return 2
    except OSError as exc:
        err.write(f"Blocked: secret scan failed to run: {exc}\n")
        return 2
    if result.returncode == 0:
        return 0
    err.write("Blocked: gitleaks found potential secrets in staged changes.\n")
    err.write(result.stdout)
    err.write(result.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.stdin, sys.stderr))

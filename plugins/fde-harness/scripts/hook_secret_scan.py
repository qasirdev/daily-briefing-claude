#!/usr/bin/env python3
"""PreToolUse hook: scan changes with gitleaks before `git commit`. Fails closed."""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

sys.path.insert(0, str(Path(__file__).resolve().parent))

from hooklib import Runner, default_runner, payload_cwd, read_payload, resolve_tool  # noqa: E402

TIMEOUT_S = 60.0
MAX_DEPTH = 5
VALUE_OPTIONS = {"-c", "--git-dir", "--work-tree", "--namespace", "--config-env"}
FALLBACK_GIT = re.compile(r"\bgit\b")
FALLBACK_COMMIT = re.compile(r"\bcommit\b")
FALLBACK_ADD = re.compile(r"\badd\b")


@dataclass(frozen=True)
class GitCall:
    subcommand: str
    c_paths: tuple[str, ...]
    cd_paths: tuple[str, ...]


def _parse(command: str, cds: tuple[str, ...] = (), depth: int = 0) -> list[GitCall]:
    """Raises ValueError on unbalanced quotes."""
    lex = shlex.shlex(command, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    tokens = list(lex)
    calls: list[GitCall] = []
    for i, tok in enumerate(tokens):
        if any(ch.isspace() for ch in tok):
            if depth < MAX_DEPTH:
                try:
                    calls.extend(_parse(tok, cds, depth + 1))
                except ValueError:
                    calls.append(GitCall("commit", (), cds))  # unparseable payload: assume worst
            continue
        base = os.path.basename(tok)
        if base == "cd" and i + 1 < len(tokens):
            cds = (*cds, tokens[i + 1])
        elif base == "git":
            j = i + 1
            c_paths: list[str] = []
            while j < len(tokens):
                t = tokens[j]
                if t == "-C":
                    if j + 1 < len(tokens):
                        c_paths.append(tokens[j + 1])
                    j += 2
                elif t in VALUE_OPTIONS:
                    j += 2
                elif t.startswith("-"):
                    j += 1
                else:
                    break
            sub = tokens[j] if j < len(tokens) else ""
            calls.append(GitCall(sub, tuple(c_paths), cds))
    return calls


def _fallback(command: str) -> bool:
    return bool(FALLBACK_GIT.search(command) and FALLBACK_COMMIT.search(command))


def is_commit_command(command: str) -> bool:
    try:
        return any(c.subcommand == "commit" for c in _parse(command))
    except ValueError:
        return _fallback(command)


def _has_add(command: str) -> bool:
    try:
        return any(c.subcommand == "add" for c in _parse(command))
    except ValueError:
        return bool(FALLBACK_ADD.search(command))


def _scan_dirs(command: str, cwd: Path) -> list[Path]:
    try:
        calls = [c for c in _parse(command) if c.subcommand == "commit"]
    except ValueError:
        return [cwd]
    dirs: list[Path] = []
    for call in calls:
        d = cwd
        for rel in (*call.cd_paths, *call.c_paths):
            d = d / Path(rel).expanduser()
        if d not in dirs:
            dirs.append(d)
    return dirs or [cwd]


def main(stdin: TextIO, err: TextIO, runner: Runner = default_runner) -> int:
    payload = read_payload(stdin)
    if payload.get("tool_name") != "Bash":
        return 0
    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str) or not is_commit_command(command):
        return 0
    if _has_add(command):
        err.write(
            "Blocked: `git add` and `git commit` in one command cannot be secret-scanned. "
            "Run `git add` and `git commit` as separate commands.\n"
        )
        return 2
    cwd = payload_cwd(payload)
    gitleaks = resolve_tool("gitleaks", cwd, allow_local=False)
    if gitleaks is None:
        err.write(
            "Blocked: gitleaks not found, cannot scan for secrets. Run: brew install gitleaks\n"
        )
        return 2
    base = [gitleaks, "git", "--pre-commit", "--redact", "--no-banner"]
    for repo in _scan_dirs(command, cwd):
        for argv in (base[:3] + ["--staged"] + base[3:], base):
            try:
                result = runner(argv, repo, TIMEOUT_S)
            except subprocess.TimeoutExpired:
                err.write("Blocked: secret scan timed out.\n")
                return 2
            except OSError as exc:
                err.write(f"Blocked: secret scan failed to run: {exc}\n")
                return 2
            if result.returncode != 0:
                err.write("Blocked: gitleaks found potential secrets (or failed) in changes.\n")
                err.write(result.stdout)
                err.write(result.stderr)
                return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.stdin, sys.stderr))

#!/usr/bin/env python3
"""PreToolUse hook: guard `git commit` so the git pre-commit secret scan cannot be bypassed.

This hook never runs gitleaks (it runs before the command executes, so it cannot know what
will be committed). The scan lives in plugins/fde-harness/githooks/pre-commit.
"""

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

from hooklib import Runner, default_runner, payload_cwd, read_payload  # noqa: E402

GIT_TIMEOUT_S = 10.0
MAX_DEPTH = 5
VALUE_OPTIONS = {"-c", "--git-dir", "--work-tree", "--namespace", "--config-env"}
CONTROL_CHARS = set("();<>|&")
FALLBACK_GIT = re.compile(r"\bgit\b")
FALLBACK_COMMIT = re.compile(r"\bcommit\b")
ENV_REPO = re.compile(r"(?:^|[\s;&|(`])GIT_(?:DIR|WORK_TREE)=")
SHORT_CLUSTER = re.compile(r"^-[A-Za-z]+$")
SETUP_HINT = "Run `make setup` (or `git config core.hooksPath plugins/fde-harness/githooks`)."


@dataclass(frozen=True)
class GitCall:
    subcommand: str
    c_paths: tuple[str, ...]
    cd_paths: tuple[str, ...]
    options: tuple[str, ...] = ()
    args: tuple[str, ...] = ()


def _is_control(tok: str) -> bool:
    return bool(tok) and all(ch in CONTROL_CHARS for ch in tok)


def _base(tok: str) -> str:
    while True:
        if tok.startswith("`"):
            tok = tok[1:]
        elif tok.startswith("$("):
            tok = tok[2:]
        else:
            break
    return os.path.basename(tok)


def _fallback(command: str) -> bool:
    return bool(FALLBACK_GIT.search(command) and FALLBACK_COMMIT.search(command))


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
                    if _fallback(tok):
                        calls.append(GitCall("commit", (), cds))
            continue
        base = _base(tok)
        if base == "cd" and i + 1 < len(tokens):
            cds = (*cds, tokens[i + 1])
        elif base == "git":
            j = i + 1
            c_paths: list[str] = []
            options: list[str] = []
            while j < len(tokens):
                t = tokens[j]
                if t == "-C":
                    if j + 1 < len(tokens):
                        c_paths.append(tokens[j + 1])
                    j += 2
                elif t in VALUE_OPTIONS:
                    options.extend(tokens[j : j + 2])
                    j += 2
                elif t.startswith("-"):
                    options.append(t)
                    j += 1
                else:
                    break
            sub = tokens[j] if j < len(tokens) else ""
            k = j + 1
            args: list[str] = []
            while k < len(tokens) and not _is_control(tokens[k]) and _base(tokens[k]) != "git":
                args.append(tokens[k])
                k += 1
            calls.append(GitCall(sub, tuple(c_paths), cds, tuple(options), tuple(args)))
    return calls


def _commit_calls(command: str) -> list[GitCall] | None:
    """Commit calls, or None when the command could not be parsed (treated as one commit)."""
    try:
        return [c for c in _parse(command) if c.subcommand == "commit"]
    except ValueError:
        return None


def is_commit_command(command: str) -> bool:
    calls = _commit_calls(command)
    return _fallback(command) if calls is None else bool(calls)


def _skips_hooks(call: GitCall) -> bool:
    for arg in call.args:
        if arg == "--" or _is_control(arg):
            break
        if arg.startswith("--no-v"):
            return True
        if SHORT_CLUSTER.match(arg) and "n" in arg:
            return True
    return False


def _redirects_repo(call: GitCall) -> bool:
    return any(o.split("=", 1)[0] in {"--git-dir", "--work-tree"} for o in call.options)


def _repo_dir(call: GitCall, cwd: Path) -> Path:
    d = cwd
    for rel in (*call.cd_paths, *call.c_paths):
        d = d / Path(rel).expanduser()
    return d


def _hooks_configured(repo: Path, runner: Runner) -> str | None:
    """None when the pre-commit hook is installed for repo, else a reason."""
    cfg = runner(["git", "-C", str(repo), "config", "--get", "core.hooksPath"], repo, GIT_TIMEOUT_S)
    value = cfg.stdout.strip()
    if cfg.returncode != 0 or not value:
        return f"core.hooksPath is not configured in {repo}."
    path = Path(value).expanduser()
    if not path.is_absolute():
        top = runner(["git", "-C", str(repo), "rev-parse", "--show-toplevel"], repo, GIT_TIMEOUT_S)
        if top.returncode != 0 or not top.stdout.strip():
            return f"cannot determine repository root of {repo}."
        path = Path(top.stdout.strip()) / path
    if not (path / "pre-commit").is_file():
        return f"no pre-commit hook found in {path}."
    return None


def main(stdin: TextIO, err: TextIO, runner: Runner = default_runner) -> int:
    payload = read_payload(stdin)
    if payload.get("tool_name") != "Bash":
        return 0
    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str) or not is_commit_command(command):
        return 0
    cwd = payload_cwd(payload)

    def block(reason: str) -> int:
        err.write(f"Blocked: {reason}\n")
        return 2

    if "core.hookspath" in command.lower():
        return block("changing core.hooksPath in a commit command is not allowed.")
    if ENV_REPO.search(command):
        return block("GIT_DIR/GIT_WORK_TREE would redirect the secret-scan hook; not allowed.")
    calls = _commit_calls(command)
    if calls is None:
        return block(f"cannot parse this command to verify the secret-scan hook. {SETUP_HINT}")
    repos: list[Path] = []
    for call in calls:
        if _skips_hooks(call):
            return block("--no-verify / -n skips the secret-scan pre-commit hook; not allowed.")
        if _redirects_repo(call):
            return block("--git-dir/--work-tree redirect the secret-scan hook; not allowed.")
        repo = _repo_dir(call, cwd)
        if repo not in repos:
            repos.append(repo)
    for repo in repos or [cwd]:
        try:
            reason = _hooks_configured(repo, runner)
        except subprocess.TimeoutExpired:
            return block("timed out checking the secret-scan hook configuration.")
        except OSError as exc:
            return block(f"could not check the secret-scan hook configuration: {exc}")
        if reason:
            return block(f"secret-scan pre-commit hook is not active: {reason} {SETUP_HINT}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.stdin, sys.stderr))

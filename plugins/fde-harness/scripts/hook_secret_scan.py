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

GIT_TIMEOUT_S = 5.0
MAX_DEPTH = 5
MAX_REPOS = 3
MAX_ALIAS_LOOKUPS = 3
HOOKS_DIR = Path(__file__).resolve().parent.parent / "githooks"
VALUE_OPTIONS = {"-c", "--git-dir", "--work-tree", "--namespace", "--config-env"}
CONTROL_CHARS = set("();<>|&\n")
BUILTINS = {
    "commit", "add", "status", "log", "diff", "show", "push", "pull", "fetch", "checkout",
    "switch", "branch", "merge", "rebase", "config", "stash", "tag", "reset", "restore", "rm",
    "mv", "init", "clone", "remote", "rev-parse",
}  # fmt: skip
FALLBACK_GIT = re.compile(r"\bgit\b")
FALLBACK_COMMIT = re.compile(r"\bcommit\b")
ENV_GIT = re.compile(r"^GIT_[A-Z_]*=")
SHORT_CLUSTER = re.compile(r"^-[A-Za-z]+$")
SETUP_HINT = "Run `make setup` (or `git config core.hooksPath plugins/fde-harness/githooks`)."
UNPARSEABLE = "could not parse git command; run it in a simpler form."


@dataclass(frozen=True)
class GitCall:
    subcommand: str
    c_paths: tuple[str, ...]
    cd_paths: tuple[str, ...]
    options: tuple[str, ...] = ()
    args: tuple[str, ...] = ()


@dataclass
class Parsed:
    calls: list[GitCall]
    env_git: bool = False


def _is_control(tok: str) -> bool:
    return tok in {"{", "}"} or (bool(tok) and all(ch in CONTROL_CHARS for ch in tok))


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


def _tokens(command: str) -> list[str]:
    lex = shlex.shlex(command, posix=True, punctuation_chars=";\n()<>|&")
    lex.whitespace_split = True
    lex.whitespace = " \t\r"
    lex.commenters = ""
    return list(lex)


def _parse(command: str, cds: tuple[str, ...] = (), depth: int = 0) -> Parsed:
    """Raises ValueError when the command (or a nested commit-looking token) cannot be parsed."""
    tokens = _tokens(command)
    out = Parsed([])
    for i, tok in enumerate(tokens):
        if any(ch.isspace() for ch in tok):
            if depth < MAX_DEPTH:
                try:
                    inner = _parse(tok, cds, depth + 1)
                except ValueError:
                    if _fallback(tok):
                        raise
                    continue
                out.calls.extend(inner.calls)
                out.env_git = out.env_git or inner.env_git
            continue
        if ENV_GIT.match(tok):
            out.env_git = True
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
            while k < len(tokens) and not _is_control(tokens[k]):
                args.append(tokens[k])
                k += 1
            out.calls.append(GitCall(sub, tuple(c_paths), cds, tuple(options), tuple(args)))
    return out


def is_commit_command(command: str) -> bool:
    try:
        return any(c.subcommand == "commit" for c in _parse(command).calls)
    except ValueError:
        return _fallback(command)


def _skips_hooks(call: GitCall) -> bool:
    for arg in call.args:
        if arg.startswith("--no-v"):
            return True
        if SHORT_CLUSTER.match(arg) and "n" in arg:
            return True
    return False


def _redirects_repo(call: GitCall) -> bool:
    return any(
        o in {"-c"} or o.startswith(("--config-env", "--git-dir", "--work-tree"))
        for o in call.options
    )


def _touches_hooks_or_alias(call: GitCall) -> bool:
    keys = [o.lower() for o in call.options]
    if call.subcommand == "config":
        keys += [a.lower() for a in call.args]
    return any(k.startswith(("alias.", "core.hookspath")) for k in keys)


def _repo_dir(call: GitCall, cwd: Path) -> Path:
    d = cwd
    for rel in (*call.cd_paths, *call.c_paths):
        d = d / Path(rel).expanduser()
    return d


def _resolve_alias(call: GitCall, repo: Path, runner: Runner) -> GitCall | None:
    """A synthetic commit call when the alias expands to a commit, else None."""
    try:
        res = runner(
            ["git", "-C", str(repo), "config", "--get", f"alias.{call.subcommand}"],
            repo,
            GIT_TIMEOUT_S,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    exp = res.stdout.strip()
    if res.returncode != 0 or not exp:
        return None
    if exp.startswith("!"):
        if "commit" not in exp:
            return None
        words = [exp[1:], *call.args]
    else:
        try:
            words = shlex.split(exp)
        except ValueError:
            words = exp.split()
        if not words or words[0] != "commit":
            return None
        words = [*words[1:], *call.args]
    return GitCall("commit", call.c_paths, call.cd_paths, call.options, tuple(words))


def _hooks_configured(repo: Path, runner: Runner) -> str | None:
    """None when core.hooksPath points at this plugin's githooks dir, else a reason."""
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
    if path.resolve() != HOOKS_DIR.resolve():
        return f"core.hooksPath ({value}) is not {HOOKS_DIR}."
    return None


def main(stdin: TextIO, err: TextIO, runner: Runner = default_runner) -> int:
    payload = read_payload(stdin)
    if payload.get("tool_name") != "Bash":
        return 0
    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str):
        return 0
    cwd = payload_cwd(payload)

    def block(reason: str) -> int:
        err.write(f"Blocked: {reason}\n")
        return 2

    try:
        parsed = _parse(command)
    except ValueError:
        return block(UNPARSEABLE) if _fallback(command) else 0
    if any(_touches_hooks_or_alias(c) for c in parsed.calls):
        return block("changing core.hooksPath or git aliases is not allowed.")
    commits: list[GitCall] = []
    lookups: set[tuple[Path, str]] = set()
    for call in parsed.calls:
        if call.subcommand == "commit":
            commits.append(call)
        elif call.subcommand and call.subcommand not in BUILTINS:
            repo = _repo_dir(call, cwd)
            if (repo, call.subcommand) not in lookups:
                if len(lookups) >= MAX_ALIAS_LOOKUPS:
                    return block("too many unknown git subcommands in one command.")
                lookups.add((repo, call.subcommand))
            alias = _resolve_alias(call, repo, runner)
            if alias is not None:
                commits.append(alias)
    if not commits:
        return 0
    if parsed.env_git:
        return block("GIT_* environment assignments on a commit are not allowed.")
    repos: list[Path] = []
    for call in commits:
        if _skips_hooks(call):
            return block("--no-verify / -n skips the secret-scan pre-commit hook; not allowed.")
        if _redirects_repo(call):
            return block("-c / --config-env / --git-dir / --work-tree on a commit are not allowed.")
        repo = _repo_dir(call, cwd)
        if repo not in repos:
            repos.append(repo)
    if len(repos) > MAX_REPOS:
        return block("too many repositories in one command.")
    for repo in repos:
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

#!/usr/bin/env python3
"""PreToolUse hook: guard `git commit` so the git pre-commit secret scan cannot be bypassed.

This hook never runs gitleaks (it runs before the command executes, so it cannot know what
will be committed). The scan lives in plugins/fde-harness/githooks/pre-commit.

Only tokens that are plausibly executed as code are re-scanned: the argument after `-c` of a
shell, the arguments of `eval`, and `$(git ...)` / backtick substitutions. Text arguments
(commit messages, grep patterns, echo text, heredoc bodies) are never re-scanned.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TextIO

sys.path.insert(0, str(Path(__file__).resolve().parent))

from hooklib import Runner, default_runner, payload_cwd, read_payload  # noqa: E402

GIT_TIMEOUT_S = 5.0
MAX_DEPTH = 5
MAX_REPOS = 3
MAX_ALIAS_DEPTH = 3
HOOKS_DIR = Path(__file__).resolve().parent.parent / "githooks"
VALUE_OPTIONS = {"-c", "--git-dir", "--work-tree", "--namespace", "--config-env"}
PUNCTUATION = ";\n()<>|&`"
CONTROL_CHARS = set(PUNCTUATION)
SHELLS = {"sh", "bash", "zsh", "dash"}
SHELL_VALUE_OPTIONS = {"-o", "+o", "-O", "+O"}
BUILTINS = {
    "add", "am", "annotate", "apply", "archive", "bisect", "blame", "branch", "bundle",
    "cat-file", "check-ignore", "checkout", "cherry", "cherry-pick", "clean", "clone", "commit",
    "config", "count-objects", "describe", "diff", "difftool", "fetch", "for-each-ref",
    "format-patch", "fsck", "gc", "grep", "help", "init", "log", "ls-files", "ls-remote",
    "ls-tree", "merge", "merge-base", "mergetool", "mv", "notes", "pull", "push", "range-diff",
    "rebase", "reflog", "remote", "repack", "replace", "reset", "restore", "rev-list",
    "rev-parse", "revert", "rm", "shortlog", "show", "show-ref", "sparse-checkout", "stash",
    "status", "submodule", "switch", "symbolic-ref", "tag", "update-index", "update-ref", "var",
    "verify-commit", "version", "whatchanged", "worktree", "write-tree",
}  # fmt: skip
CONFIG_GET_FLAGS = {"--get", "--get-all", "--get-regexp", "--list", "-l"}
CONFIG_SHOW_FLAGS = {"--show-origin", "--show-scope"}
CONFIG_WRITE_FLAGS = {
    "--add", "--replace-all", "--unset", "--unset-all", "--rename-section", "--remove-section",
    "--edit", "-e",
}  # fmt: skip
PROTECTED_KEYS = ("alias.", "core.hookspath", "include.", "includeif.")
NO_VERIFY = "--no-verify"
NO_VERIFY_MIN = len("--no-veri")
FALLBACK_GIT = re.compile(r"\bgit\b")
FALLBACK_COMMIT = re.compile(r"\bcommit\b")
ENV_GIT = re.compile(r"^GIT_[A-Z_]*=")
ENV_DANGER = re.compile(
    r"^(GIT_CONFIG[A-Z_]*|GIT_(DIR|WORK_TREE|INDEX_FILE|OBJECT_DIRECTORY|EXEC_PATH))="
)
ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
ALIAS_LINE = re.compile(r"^alias\.(\S+)(?: (.*))?$")
SHORT_CLUSTER = re.compile(r"^-[A-Za-z]+$")
SETUP_HINT = "Run `make setup`."
UNPARSEABLE = "could not parse git command; run it in a simpler form."


class Blocked(Exception):
    """Raised with the reason the command must be blocked."""


@dataclass(frozen=True)
class GitCall:
    subcommand: str
    c_paths: tuple[str, ...]
    cd_paths: tuple[str, ...]
    options: tuple[str, ...] = ()
    args: tuple[str, ...] = ()


@dataclass
class Parsed:
    calls: list[GitCall] = field(default_factory=list)
    env_git: bool = False
    env_danger: bool = False

    def merge(self, other: Parsed) -> None:
        self.calls.extend(other.calls)
        self.env_git = self.env_git or other.env_git
        self.env_danger = self.env_danger or other.env_danger


def _is_control(tok: str) -> bool:
    return tok in {"{", "}"} or (bool(tok) and all(ch in CONTROL_CHARS for ch in tok))


def _strip_subst(tok: str) -> str:
    while True:
        if tok.startswith("`"):
            tok = tok[1:]
        elif tok.startswith("$("):
            tok = tok[2:]
        else:
            return tok


def _base(tok: str) -> str:
    return os.path.basename(_strip_subst(tok))


def _fallback(command: str) -> bool:
    return bool(FALLBACK_GIT.search(command) and FALLBACK_COMMIT.search(command))


def _tokens(command: str) -> list[str]:
    command = command.replace("\\\r\n", " ").replace("\\\n", " ")
    lex = shlex.shlex(command, posix=True, punctuation_chars=PUNCTUATION)
    lex.whitespace_split = True
    lex.whitespace = " \t\r"
    lex.commenters = ""
    return list(lex)


def _shell_code_index(tokens: list[str], i: int) -> int | None:
    """Index of the code argument of `sh [-opts] -c CODE`, or None."""
    j = i + 1
    saw_c = False
    while j < len(tokens) and tokens[j][:1] in {"-", "+"} and not _is_control(tokens[j]):
        t = tokens[j]
        if t in SHELL_VALUE_OPTIONS:
            j += 2
            continue
        if SHORT_CLUSTER.match(t) and "c" in t:
            saw_c = True
        j += 1
    return j if saw_c and j < len(tokens) else None


def _is_git_substitution(tok: str) -> bool:
    """`$(git ...)` or a backtick git substitution, optionally as a `NAME=` value."""
    tok = ASSIGNMENT.sub("", tok, count=1)
    if not tok.startswith(("$(", "`")):
        return False
    words = _strip_subst(tok).split()
    return bool(words) and os.path.basename(words[0]) == "git"


def _git_call(tokens: list[str], i: int, cds: tuple[str, ...], stop: bool = True) -> GitCall:
    """Parse the git call whose `git` token is tokens[i]."""
    j = i + 1
    c_paths: list[str] = []
    options: list[str] = []
    while j < len(tokens) and not (stop and _is_control(tokens[j])):
        t = tokens[j]
        if t == "-C":
            c_paths.extend(tokens[j + 1 : j + 2])
            j += 2
        elif t in VALUE_OPTIONS:
            options.extend(tokens[j : j + 2])
            j += 2
        elif t.startswith("-"):
            options.append(t)
            j += 1
        else:
            break
    sub = ""
    if j < len(tokens) and not (stop and _is_control(tokens[j])):
        sub = tokens[j]
    args: list[str] = []
    for t in tokens[j + 1 :]:
        if stop and _is_control(t):
            break
        args.append(t)
    return GitCall(sub, tuple(c_paths), cds, tuple(options), tuple(args))


def _parse(command: str, cds: tuple[str, ...] = (), depth: int = 0) -> Parsed:
    """Raises ValueError when the command (or nested commit-looking code) cannot be parsed."""
    if depth > MAX_DEPTH:
        if _fallback(command):
            raise ValueError("nested too deeply")
        return Parsed()
    tokens = _tokens(command)
    out = Parsed()
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        base = _base(tok)
        code: str | None = None
        nxt = i + 1
        if base in SHELLS:
            j = _shell_code_index(tokens, i)
            if j is not None:
                code, nxt = tokens[j], j + 1
        elif base == "eval":
            k = i + 1
            while k < len(tokens) and not _is_control(tokens[k]):
                k += 1
            code, nxt = " ".join(tokens[i + 1 : k]), k
        elif _is_git_substitution(tok):
            code = ASSIGNMENT.sub("", tok, count=1)
        if code is not None:
            try:
                out.merge(_parse(code, cds, depth + 1))
            except ValueError:
                if _fallback(code):
                    raise
            i = nxt
            continue
        if ENV_GIT.match(tok):
            out.env_git = True
        if ENV_DANGER.match(tok):
            out.env_danger = True
        if base == "cd" and i + 1 < len(tokens):
            cds = (*cds, tokens[i + 1])
        elif base == "git":
            out.calls.append(_git_call(tokens, i, cds))
        i += 1
    return out


def is_commit_command(command: str) -> bool:
    try:
        return any(c.subcommand == "commit" for c in _parse(command).calls)
    except ValueError:
        return _fallback(command)


def _skips_hooks(call: GitCall) -> bool:
    for arg in call.args:
        if len(arg) >= NO_VERIFY_MIN and NO_VERIFY.startswith(arg):
            return True
        if SHORT_CLUSTER.match(arg) and "n" in arg:
            return True
    return False


def _has_config(call: GitCall) -> bool:
    return any(
        (o.startswith("-c") and not o.startswith("--")) or o.startswith("--config-env")
        for o in call.options
    )


def _redirects_repo(call: GitCall) -> bool:
    redirect = ("--git-dir", "--work-tree")
    return _has_config(call) or any(o.startswith(redirect) for o in call.options)


def _config_read_only(args: tuple[str, ...]) -> bool:
    flags = set(args)
    if flags & CONFIG_WRITE_FLAGS:
        return False
    if args and args[0] in {"get", "list"}:
        return True
    if flags & CONFIG_GET_FLAGS:
        return True
    positional = [a for a in args if not a.startswith("-")]
    return bool(flags & CONFIG_SHOW_FLAGS) and len(positional) <= 1


def _touches_hooks_or_alias(call: GitCall) -> bool:
    keys = [o.lower().removeprefix("--config-env=") for o in call.options]
    if call.subcommand == "config" and not _config_read_only(call.args):
        keys += [a.lower() for a in call.args]
    return any(k.startswith(PROTECTED_KEYS) for k in keys)


def _repo_dir(call: GitCall, cwd: Path) -> Path:
    d = cwd
    for rel in (*call.cd_paths, *call.c_paths):
        d = d / Path(rel).expanduser()
    return Path(os.path.normpath(d))


def _load_aliases(repo: Path, runner: Runner) -> dict[str, str]:
    try:
        res = runner(
            ["git", "-C", str(repo), "config", "--get-regexp", r"^alias\."], repo, GIT_TIMEOUT_S
        )
    except subprocess.TimeoutExpired as exc:
        raise Blocked("timed out reading git aliases.") from exc
    except OSError as exc:
        raise Blocked(f"could not read git aliases: {exc}") from exc
    if res.returncode == 1:
        return {}
    if res.returncode != 0:
        raise Blocked(f"could not read git aliases in {repo}.")
    aliases: dict[str, str] = {}
    last: str | None = None
    for line in res.stdout.splitlines():
        m = ALIAS_LINE.match(line)
        if m:
            last = m.group(1).lower()
            aliases[last] = m.group(2) or ""
        elif last is not None:
            aliases[last] += "\n" + line
    return aliases


def _expand_alias(call: GitCall, exp: str) -> Parsed:
    """The git calls an alias expansion runs, with the call's own arguments appended."""
    if exp.startswith("!"):
        body = " ".join([exp[1:], *(shlex.quote(a) for a in call.args)])
        try:
            return _parse(body, (*call.cd_paths, *call.c_paths))
        except ValueError as exc:
            if _fallback(body):
                raise Blocked(UNPARSEABLE) from exc
            return Parsed()
    try:
        words = shlex.split(exp)
    except ValueError as exc:
        raise Blocked(UNPARSEABLE) from exc
    new = _git_call(["git", *words, *call.args], 0, call.cd_paths, stop=False)
    merged = GitCall(
        new.subcommand,
        (*call.c_paths, *new.c_paths),
        call.cd_paths,
        (*call.options, *new.options),
        new.args,
    )
    return Parsed([merged])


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


def _check(command: str, cwd: Path, runner: Runner) -> None:
    """Raises Blocked when the command must not run."""
    try:
        parsed = _parse(command)
    except ValueError as exc:
        if _fallback(command):
            raise Blocked(UNPARSEABLE) from exc
        return
    env_msg = "GIT_CONFIG*/GIT_DIR/GIT_WORK_TREE/GIT_INDEX_FILE/GIT_OBJECT_DIRECTORY/GIT_EXEC_PATH"
    if parsed.env_danger and parsed.calls:
        raise Blocked(f"{env_msg} assignments with git are not allowed.")
    repos: list[Path] = []

    def add_repo(repo: Path) -> None:
        if repo not in repos:
            repos.append(repo)
        if len(repos) > MAX_REPOS:
            raise Blocked("too many repositories in one command.")

    aliases: dict[Path, dict[str, str]] = {}
    commits: list[GitCall] = []
    work = [(call, 0) for call in parsed.calls]
    while work:
        call, depth = work.pop(0)
        if _touches_hooks_or_alias(call):
            raise Blocked("changing core.hooksPath, git aliases or config includes is not allowed.")
        sub = call.subcommand
        if sub == "commit":
            commits.append(call)
            continue
        if not sub or sub in BUILTINS:
            continue
        if _has_config(call):
            raise Blocked("-c / --config-env on a git alias or non-builtin is not allowed.")
        repo = _repo_dir(call, cwd)
        if repo not in aliases:
            add_repo(repo)
            aliases[repo] = _load_aliases(repo, runner)
        exp = aliases[repo].get(sub.lower())
        if exp is None:
            continue
        if depth >= MAX_ALIAS_DEPTH:
            raise Blocked("git alias chain is too deep.")
        inner = _expand_alias(call, exp)
        parsed.env_git = parsed.env_git or inner.env_git
        parsed.env_danger = parsed.env_danger or inner.env_danger
        work.extend((c, depth + 1) for c in inner.calls)
    if parsed.env_danger and parsed.calls:
        raise Blocked(f"{env_msg} assignments with git are not allowed.")
    if not commits:
        return
    if parsed.env_git:
        raise Blocked("GIT_* environment assignments on a commit are not allowed.")
    for call in commits:
        if _skips_hooks(call):
            raise Blocked("--no-verify / -n skips the secret-scan pre-commit hook; not allowed.")
        if _redirects_repo(call):
            raise Blocked("-c / --config-env / --git-dir / --work-tree on a commit: not allowed.")
        add_repo(_repo_dir(call, cwd))
    for repo in repos:
        if not any(_repo_dir(c, cwd) == repo for c in commits):
            continue
        try:
            reason = _hooks_configured(repo, runner)
        except subprocess.TimeoutExpired as exc:
            raise Blocked("timed out checking the secret-scan hook configuration.") from exc
        except OSError as exc:
            raise Blocked(f"could not check the secret-scan hook configuration: {exc}") from exc
        if reason:
            raise Blocked(f"secret-scan pre-commit hook is not active: {reason} {SETUP_HINT}")


def main(stdin: TextIO, err: TextIO, runner: Runner = default_runner) -> int:
    payload = read_payload(stdin)
    if payload.get("tool_name") != "Bash":
        return 0
    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str):
        return 0
    try:
        _check(command, payload_cwd(payload), runner)
    except Blocked as exc:
        err.write(f"Blocked: {exc}\n")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.stdin, sys.stderr))

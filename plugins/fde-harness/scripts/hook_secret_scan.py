#!/usr/bin/env python3
"""PreToolUse hook: guard `git commit` so the git pre-commit secret scan cannot be bypassed.

This hook never runs gitleaks (it runs before the command executes, so it cannot know what
will be committed). The scan lives in the plugin's githooks/pre-commit; core.hooksPath must point
at that directory (`make setup` here) or at a directory holding an exact, executable copy of that
file (`/fde-harness:setup` in any other repo).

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
from dataclasses import dataclass, field, replace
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
INTERPRETERS = {*SHELLS, "ksh", "fish", "busybox", "python", "python3", "perl", "node", "xargs"}
WRAPPERS = {"sudo", "env", "command", "exec", "nohup", "time"}
REDIRECT_CHARS = set("<>&|")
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
HEREDOC_OP = re.compile(
    r"(?<!<)<<(?!<)(?P<dash>-?)[ \t]*(?:(['\"])(?P<q>[^'\"\n]+)\2|\\(?P<e>[A-Za-z_]\w*))"
)
HEREDOC_PLACEHOLDER = "<<< __HEREDOC__"
FORWARDS_ARGS = re.compile(r"\$(?:[@*1-9]|\{[@*1-9]\})")
SECTION_OPS = {"--rename-section", "--remove-section", "rename-section", "remove-section"}
PROTECTED_SECTIONS = {"alias", "include", "includeif", "core"}
SHORT_CLUSTER = re.compile(r"^-[A-Za-z]+$")
SETUP_HINT = "Run `/fde-harness:setup` (in the plugin's own repo: `make setup`)."
HOOKS_NAMED = "a commit command must not mention the hooks directory"
INTERP_FED = "piping code into an interpreter is not allowed with git commit."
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
    interp_fed: bool = False

    def merge(self, other: Parsed) -> None:
        self.calls.extend(other.calls)
        self.env_git = self.env_git or other.env_git
        self.env_danger = self.env_danger or other.env_danger
        self.interp_fed = self.interp_fed or other.interp_fed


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


def _strip_heredocs(command: str) -> str:
    """Replace quoted-delimiter heredoc bodies (pure data) with a here-string placeholder.

    The rest of the operator's line is kept (it is still code); the operator becomes
    `<<< __HEREDOC__` so a heredoc fed to an interpreter is still seen as fed input.
    """
    pos = 0
    while m := HEREDOC_OP.search(command, pos):
        delim = m.group("q") or m.group("e")
        eol = command.find("\n", m.end())
        if eol < 0:
            break
        body_start = eol + 1
        end = -1
        cursor = body_start
        while cursor <= len(command):
            nl = command.find("\n", cursor)
            line_end = len(command) if nl < 0 else nl
            line = command[cursor:line_end]
            if (line.lstrip("\t") if m.group("dash") else line) == delim:
                end = line_end
                break
            if nl < 0:
                break
            cursor = nl + 1
        if end < 0:
            pos = m.end()
            continue
        head = command[: m.start()] + HEREDOC_PLACEHOLDER + command[m.end() : eol]
        command = head + command[end:]
        pos = len(command[: m.start()]) + len(HEREDOC_PLACEHOLDER)
    return command


def _tokens(command: str) -> list[str]:
    command = _strip_heredocs(command)
    command = command.replace("\\\r\n", " ").replace("\\\n", " ")
    lex = shlex.shlex(command, posix=True, punctuation_chars=PUNCTUATION)
    lex.whitespace_split = True
    lex.whitespace = " \t\r"
    lex.commenters = ""
    return list(lex)


def _is_redirect(tok: str) -> bool:
    return bool(tok) and set(tok) <= REDIRECT_CHARS and ("<" in tok or ">" in tok)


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


def _substitutions(tok: str) -> list[str]:
    """Bodies of every `$(...)` (balanced) and backtick substitution anywhere in a token."""
    bodies: list[str] = []
    i, n = 0, len(tok)
    while i < n:
        if tok[i] == "\\":
            i += 2
        elif tok.startswith("$(", i):
            depth, j = 1, i + 2
            while j < n and depth:
                if tok[j] == "\\":
                    j += 1
                elif tok[j] == "(":
                    depth += 1
                elif tok[j] == ")":
                    depth -= 1
                j += 1
            bodies.append(tok[i + 2 : j - 1 if depth == 0 else n])
            i = j
        elif tok[i] == "`":
            j = i + 1
            while j < n and tok[j] != "`":
                j += 2 if tok[j] == "\\" else 1
            bodies.append(tok[i + 1 : min(j, n)])
            i = j + 1
        else:
            i += 1
    return bodies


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
    k = j + 1
    while k < len(tokens):
        t = tokens[k]
        if stop and _is_redirect(t):
            k += 2  # a redirection and its target do not end the arguments
            continue
        if stop and _is_control(t):
            break
        args.append(t)
        k += 1
    return GitCall(sub, tuple(c_paths), cds, tuple(options), tuple(args))


def _nested(out: Parsed, code: str, cds: tuple[str, ...], depth: int) -> None:
    try:
        out.merge(_parse(code, cds, depth + 1))
    except ValueError:
        if _fallback(code):
            raise


def _parse(command: str, cds: tuple[str, ...] = (), depth: int = 0) -> Parsed:
    """Raises ValueError when the command (or nested commit-looking code) cannot be parsed."""
    if depth > MAX_DEPTH:
        if _fallback(command):
            raise ValueError("nested too deeply")
        return Parsed()
    tokens = _tokens(command)
    out = Parsed()
    first: str | None = None  # command word of the current simple command
    piped = False
    target = False
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if _is_redirect(tok):
            if tok == "<<<" and first is not None and _base(first) in INTERPRETERS:
                out.interp_fed = True
            target = True
            i += 1
            continue
        if _is_control(tok):
            piped = tok in {"|", "|&"}
            first, target = None, False
            i += 1
            continue
        if target:
            target = False
        elif first is None and not ASSIGNMENT.match(tok) and _base(tok) not in WRAPPERS:
            first = tok
            if piped and _base(tok) in INTERPRETERS:
                out.interp_fed = True
        for body in _substitutions(tok):
            _nested(out, body, cds, depth)
        base = _base(tok)
        if base in SHELLS:
            j = _shell_code_index(tokens, i)
            if j is not None:
                _nested(out, tokens[j], cds, depth)
                i = j + 1
                continue
        elif base == "eval":
            k = i + 1
            while k < len(tokens) and not _is_control(tokens[k]):
                k += 1
            _nested(out, " ".join(tokens[i + 1 : k]), cds, depth)
            i = k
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
        if SECTION_OPS & set(call.args):
            names = [re.split(r'[."]', a.lower(), maxsplit=1)[0] for a in call.args]
            if PROTECTED_SECTIONS & set(names):
                return True
    return any(k.startswith(PROTECTED_KEYS) for k in keys)


def _repo_dir(call: GitCall, cwd: Path) -> Path:
    d = cwd
    for rel in (*call.cd_paths, *call.c_paths):
        d = d / Path(rel).expanduser()
    return Path(os.path.normpath(d))


def _load_aliases(repo: Path, runner: Runner) -> dict[str, str]:
    try:
        res = runner(
            ["git", "-C", str(repo), "config", "-z", "--get-regexp", r"^alias\."],
            repo,
            GIT_TIMEOUT_S,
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
    for record in res.stdout.split("\0"):
        key, _, value = record.partition("\n")
        if key.lower().startswith("alias."):
            aliases[key[len("alias.") :].lower()] = value
    return aliases


def _expand_alias(call: GitCall, exp: str) -> Parsed:
    """The git calls an alias expansion runs, with the call's own arguments appended."""
    if exp.startswith("!"):
        body = " ".join([exp[1:], *(shlex.quote(a) for a in call.args)])
        try:
            inner = _parse(body, (*call.cd_paths, *call.c_paths))
        except ValueError as exc:
            if _fallback(body):
                raise Blocked(UNPARSEABLE) from exc
            return Parsed()
        if inner.interp_fed and _fallback(body):
            raise Blocked(INTERP_FED)
        if FORWARDS_ARGS.search(exp):
            # "$@" / $1 hand the call's own args to the git calls inside the body.
            inner.calls = [replace(c, args=(*c.args, *call.args)) for c in inner.calls]
        return inner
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


# Anything Python could import or run at startup in place of the stdlib.
PYTHON_SUFFIXES = {".py", ".pyc", ".so", ".pyd", ".pth"}


def _copy_problem(hooks: Path) -> str | None:
    """None when hooks/ holds an exact, executable copy of this plugin's pre-commit and nothing
    Python could load in its place (no `*.py`, `*.pyc`, `*.so`, `*.pyd`, `*.pth`, or directories
    such as `__pycache__`)."""
    hook = hooks / "pre-commit"
    try:
        same = hook.read_bytes() == (HOOKS_DIR / "pre-commit").read_bytes()
        entries = sorted(hooks.iterdir())
    except OSError:
        same, entries = False, []
    if not same or not os.access(hook, os.X_OK):
        return f"{hooks} does not hold an exact, executable copy of {HOOKS_DIR / 'pre-commit'}."
    for entry in entries:
        if entry.is_dir() or entry.suffix in PYTHON_SUFFIXES:
            return f"unexpected entry {entry.name!r} beside the copied pre-commit in {hooks}."
    return None


def _within(path: str, root: str) -> str | None:
    """`path` relative to `root` when it is inside and not the root itself, else None. Parts
    are compared case-insensitively, as on the default macOS file system."""
    parts, top = Path(path).parts, Path(root).parts
    if len(parts) <= len(top):
        return None
    if [part.lower() for part in parts[: len(top)]] != [part.lower() for part in top]:
        return None
    return str(Path(*parts[len(top) :]))


def _too_broad(name: str) -> bool:
    """`""`, `.` or only `..` parts: such a name would match almost every command."""
    return name in ("", ".") or all(part == ".." for part in Path(name).parts)


def _hooks_configured(repo: Path, runner: Runner) -> tuple[str | None, tuple[str, ...]]:
    """(None, names) when core.hooksPath runs this plugin's pre-commit: its githooks dir, or a
    clean copy. `names` are the spellings of the hooks dir a commit command must not mention."""
    cfg = runner(["git", "-C", str(repo), "config", "--get", "core.hooksPath"], repo, GIT_TIMEOUT_S)
    value = cfg.stdout.strip()
    if cfg.returncode != 0 or not value:
        return f"core.hooksPath is not configured in {repo}.", ()
    path = Path(value).expanduser()
    top = runner(["git", "-C", str(repo), "rev-parse", "--show-toplevel"], repo, GIT_TIMEOUT_S)
    root = Path(top.stdout.strip()) if top.returncode == 0 and top.stdout.strip() else None
    if not path.is_absolute():
        if root is None:
            return f"cannot determine repository root of {repo}.", ()
        path = root / path
    relative: list[str] = []
    if root is not None:
        # Repo-relative spellings too, whether the value is relative or absolute, so
        # `./.githooks`, `<repo>/.githooks` or a `.githooks` symlink still catch a command that
        # names `.githooks/pre-commit`: the lexical path and the resolved one.
        lexical = _within(os.path.normpath(path), os.path.normpath(root))
        inside = _within(str(path.resolve()), str(root.resolve()))
        relative += [name for name in (lexical, inside) if name]
        if inside is None:  # resolved outside the repo, e.g. `.githooks` -> a sibling dir
            relative.append(os.path.relpath(path.resolve(), root.resolve()))
    names = tuple(
        name
        for name in dict.fromkeys((value, str(path), str(path.resolve()), *relative))
        if not _too_broad(name)
    )
    if path.resolve() != HOOKS_DIR.resolve():
        problem = _copy_problem(path)
        if problem:
            return f"core.hooksPath ({value}) is not {HOOKS_DIR}, and {problem}", ()
        return None, names
    hook = HOOKS_DIR / "pre-commit"
    if not hook.is_file() or not os.access(hook, os.X_OK):
        return f"{hook} is missing or not executable.", ()
    return None, names


def _check(command: str, cwd: Path, runner: Runner) -> None:
    """Raises Blocked when the command must not run."""
    try:
        parsed = _parse(command)
    except ValueError as exc:
        if _fallback(command):
            raise Blocked(UNPARSEABLE) from exc
        return
    if parsed.interp_fed and _fallback(command):
        raise Blocked(INTERP_FED)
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
            reason, names = _hooks_configured(repo, runner)
        except subprocess.TimeoutExpired as exc:
            raise Blocked("timed out checking the secret-scan hook configuration.") from exc
        except OSError as exc:
            raise Blocked(f"could not check the secret-scan hook configuration: {exc}") from exc
        if reason:
            raise Blocked(f"secret-scan pre-commit hook is not active: {reason} {SETUP_HINT}")
        lowered = command.lower()
        if any(name.lower() in lowered for name in names):
            # Best effort, per command: the hook is checked before the command runs, so a step
            # earlier in the same command could swap it. Case-insensitive, because the default
            # macOS file system is. Commits never share a command with the hooks dir.
            raise Blocked(f"{HOOKS_NAMED} ({names[0]}); run the commit as its own command.")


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

from __future__ import annotations

import io
import json
import os
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import hook_secret_scan
import pytest
from hook_secret_scan import is_commit_command, main

BYPASSES = [
    "git add .\ngit commit -m x",
    "git -c user.name=x commit",
    "git --no-pager commit",
    "git --git-dir=.git commit",
    "git -C repo -C sub commit",
    "git -C 'my repo' commit",
    "/usr/bin/git commit",
    "GIT_DIR=x git commit",
    "env git commit",
    "sudo git commit",
    "command git commit",
    "time git commit",
    "(git commit -m x)",
    "{ git commit; }",
    "if true; then git commit; fi",
    'bash -c "git commit -m x"',
    "git commit -m 'unbalanced",
    "echo `git commit -m x`",
    "echo $(git commit -m x)",
]


@pytest.mark.parametrize("cmd", BYPASSES)
def test_detects_bypass_spellings(cmd: str) -> None:
    assert is_commit_command(cmd)


@pytest.mark.parametrize(
    "cmd",
    [
        "git commit -m 'x'",
        "cd a && git commit -am x",
        "git -C repo commit",
        "git add . ; git commit",
    ],
)
def test_detects_commit(cmd: str) -> None:
    assert is_commit_command(cmd)


@pytest.mark.parametrize(
    "cmd",
    [
        "git status",
        "git log --grep commit",
        "git commit-tree abc",
        "echo commit",
        'echo "it\'s done"',
        'gh pr create --body "I can\'t reproduce this"',
        'grep -r "user\'s name" .',
    ],
)
def test_ignores_non_commit(cmd: str) -> None:
    assert not is_commit_command(cmd)


class FakeRunner:
    def __init__(self, result: subprocess.CompletedProcess[str] | Exception) -> None:
        self.result = result
        self.calls: list[tuple[list[str], Path, float]] = []

    def __call__(
        self, argv: Sequence[str], cwd: Path, timeout: float
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append((list(argv), cwd, timeout))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def cp(rc: int, out: str = "", err: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], rc, out, err)


def payload(command: str, tool: str = "Bash") -> io.StringIO:
    data: dict[str, Any] = {"tool_name": tool, "tool_input": {"command": command}, "cwd": "."}
    return io.StringIO(json.dumps(data))


class Env:
    """Fake git: answers config/rev-parse queries; records calls."""

    def __init__(
        self, hooks_path: str | None, top: Path, aliases: dict[str, str] | None = None
    ) -> None:
        self.aliases = aliases or {}
        self.hooks_path = hooks_path
        self.top = top
        self.calls: list[list[str]] = []

    def __call__(
        self, argv: Sequence[str], cwd: Path, timeout: float
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(argv))
        if "config" in argv and argv[-1].startswith("alias."):
            exp = self.aliases.get(argv[-1][6:])
            return cp(1) if exp is None else cp(0, out=exp + "\n")
        if "config" in argv:
            if self.hooks_path is None:
                return cp(1)
            return cp(0, out=self.hooks_path + "\n")
        if "rev-parse" in argv:
            return cp(0, out=str(self.top) + "\n")
        raise AssertionError(argv)


def run(command: str, runner: Any, tool: str = "Bash") -> tuple[int, str]:
    err = io.StringIO()
    return main(payload(command, tool), err, runner), err.getvalue()


@pytest.fixture
def hooks() -> Path:
    return hook_secret_scan.HOOKS_DIR


def test_non_commit_allowed_without_running_anything() -> None:
    runner = FakeRunner(cp(0))
    assert run("git status", runner) == (0, "")
    assert runner.calls == []


def test_non_bash_tool_allowed() -> None:
    runner = FakeRunner(cp(0))
    assert run("git commit -m x", runner, tool="Edit")[0] == 0
    assert runner.calls == []


def test_malformed_stdin_allowed() -> None:
    assert main(io.StringIO("not json"), io.StringIO(), FakeRunner(cp(0))) == 0


def test_never_runs_gitleaks(hooks: Path, tmp_path: Path) -> None:
    env = Env(str(hooks), tmp_path)
    assert run("git commit -m x", env)[0] == 0
    assert all("gitleaks" not in a for c in env.calls for a in c)


def test_allows_with_absolute_hooks_path(hooks: Path, tmp_path: Path) -> None:
    assert run("git commit -am x", Env(str(hooks), tmp_path))[0] == 0


def test_blocks_when_hooks_path_unset(tmp_path: Path) -> None:
    code, err = run("git commit -m x", Env(None, tmp_path))
    assert code == 2
    assert "make setup" in err


def test_blocks_when_hooks_path_is_another_dir_with_stub(tmp_path: Path) -> None:
    stub = tmp_path / "stub"
    stub.mkdir()
    (stub / "pre-commit").write_text("#!/bin/sh\nexit 0\n")
    code, err = run("git commit -m x", Env(str(stub), tmp_path))
    assert code == 2
    assert "make setup" in err


def test_relative_path_resolves_against_toplevel(hooks: Path) -> None:
    rel = os.path.relpath(hooks, hooks.parent.parent)
    assert run("git commit -m x", Env(rel, hooks.parent.parent))[0] == 0
    assert run("git commit -m x", Env(rel, hooks.parent))[0] == 2


COMMENT_CASES = [
    "git commit -m fix#1 -n",
    "git commit -m issue#12 --no-verify",
    "curl https://x.io/#a && git commit -n -m y",
    "echo a#b; git commit -n -m x",
]


@pytest.mark.parametrize("cmd", COMMENT_CASES)
def test_hash_is_not_a_comment(cmd: str, hooks: Path, tmp_path: Path) -> None:
    assert run(cmd, Env(str(hooks), tmp_path))[0] == 2


@pytest.mark.parametrize(
    "cmd",
    [
        "git -c user.name=x commit -m y",
        "git --config-env=a=B commit -m y",
        "GIT_CONFIG_COUNT=1 git commit -m y",
        "git commit -m y && GIT_DIR=x git status",
    ],
)
def test_blocks_config_and_env_on_commit(cmd: str, hooks: Path, tmp_path: Path) -> None:
    assert run(cmd, Env(str(hooks), tmp_path))[0] == 2


@pytest.mark.parametrize(
    "cmd",
    [
        "git config alias.ci 'commit -n' && git commit -m x",
        "git config --global core.HooksPath /x",
        "git -c alias.c='commit -n' c -m x",
        "git -c Core.hooksPath=/x status",
    ],
)
def test_blocks_config_and_alias_tampering(cmd: str, hooks: Path, tmp_path: Path) -> None:
    assert run(cmd, Env(str(hooks), tmp_path))[0] == 2


def test_commit_message_mentioning_hookspath_allowed(hooks: Path, tmp_path: Path) -> None:
    assert run('git commit -m "docs: core.hooksPath setup"', Env(str(hooks), tmp_path))[0] == 0


def test_args_stop_at_newline_and_control(hooks: Path, tmp_path: Path) -> None:
    env = Env(str(hooks), tmp_path)
    assert run("git commit -m x\nls -n", env)[0] == 0
    assert run("git commit -m x; ls -n", env)[0] == 0
    assert run("git commit -m 'a\nb' -n", env)[0] == 2


@pytest.mark.parametrize("cmd", ["git commit -m git -n", "git commit -m x path/to/git --no-verify"])
def test_args_not_cut_at_git_token(cmd: str, hooks: Path, tmp_path: Path) -> None:
    assert run(cmd, Env(str(hooks), tmp_path))[0] == 2


def test_unparseable_nested_commit_blocks(hooks: Path, tmp_path: Path) -> None:
    code, err = run("eval \"git commit -n -m \\$'a\\'b'\"", Env(str(hooks), tmp_path))
    assert code == 2
    assert "simpler form" in err


def test_unparseable_non_git_allowed(hooks: Path, tmp_path: Path) -> None:
    assert run("echo it's done", Env(str(hooks), tmp_path))[0] == 0


def test_alias_to_commit_with_no_verify_blocked(hooks: Path, tmp_path: Path) -> None:
    env = Env(str(hooks), tmp_path, {"ci": "commit -n"})
    assert run("git ci -m x", env)[0] == 2


def test_alias_to_commit_checked_for_hooks(tmp_path: Path) -> None:
    env = Env(None, tmp_path, {"ci": "commit"})
    code, err = run("git ci -m x", env)
    assert code == 2
    assert "make setup" in err


def test_alias_args_from_call_checked(hooks: Path, tmp_path: Path) -> None:
    env = Env(str(hooks), tmp_path, {"ci": "commit"})
    assert run("git ci -m x", env)[0] == 0
    assert run("git ci --no-verify", env)[0] == 2


def test_shell_alias_with_commit_treated_as_commit(tmp_path: Path) -> None:
    env = Env(None, tmp_path, {"sh": "!git commit -n"})
    assert run("git sh", env)[0] == 2


def test_unrelated_alias_allowed(tmp_path: Path) -> None:
    env = Env(None, tmp_path, {"st": "status -s"})
    assert run("git st", env)[0] == 0
    assert run("git zzz", env)[0] == 0


def test_alias_lookup_error_falls_through() -> None:
    assert run("git ci", FakeRunner(subprocess.TimeoutExpired("git", 5)))[0] == 0


def test_builtins_do_not_trigger_lookup(tmp_path: Path) -> None:
    env = Env(None, tmp_path)
    assert run("git status && git log && git diff", env)[0] == 0
    assert env.calls == []


def test_too_many_repositories_blocked(hooks: Path, tmp_path: Path) -> None:
    cmd = " ; ".join(f"git -C r{i} commit -m x" for i in range(4))
    code, err = run(cmd, Env(str(hooks), tmp_path))
    assert code == 2
    assert "too many repositories" in err
    ok = " ; ".join(f"git -C r{i} commit -m x" for i in range(3))
    assert run(ok, Env(str(hooks), tmp_path))[0] == 0


def test_too_many_alias_lookups_blocked(tmp_path: Path) -> None:
    code, _ = run("git a ; git b ; git c ; git d", Env(None, tmp_path))
    assert code == 2


@pytest.mark.parametrize(
    "cmd",
    [
        "git commit --no-verify -m x",
        "git commit -n -m x",
        "git commit -an",
        "git commit -m x --no-verify",
    ],
)
def test_blocks_no_verify(cmd: str, hooks: Path, tmp_path: Path) -> None:
    code, err = run(cmd, Env(str(hooks), tmp_path))
    assert code == 2
    assert "no-verify" in err


def test_amend_not_mistaken_for_no_verify(hooks: Path, tmp_path: Path) -> None:
    assert run("git commit --amend --no-edit -m x", Env(str(hooks), tmp_path))[0] == 0


@pytest.mark.parametrize(
    "cmd",
    [
        "git -c core.hooksPath=/dev/null commit -m x",
        "git -c core.hookspath=/x commit",
        "git config core.hooksPath /x && git commit -m x",
        "git --git-dir=/other/.git commit -m x",
        "git --work-tree /w commit -m x",
        "GIT_DIR=/x git commit -m x",
        "GIT_WORK_TREE=/x git commit -m x",
    ],
)
def test_blocks_hook_bypass(cmd: str, hooks: Path, tmp_path: Path) -> None:
    assert run(cmd, Env(str(hooks), tmp_path))[0] == 2


def test_checks_repo_from_cd_and_dash_c(hooks: Path, tmp_path: Path) -> None:
    env = Env(str(hooks), tmp_path)
    run("cd sub && git -C inner commit -m x", env)
    cfg = [c for c in env.calls if "config" in c]
    assert cfg[0][2] == str(Path(".") / "sub" / "inner")


def test_git_timeout_fails_closed() -> None:
    code, err = run("git commit -m x", FakeRunner(subprocess.TimeoutExpired("git", 10)))
    assert code == 2
    assert "timed out" in err


def test_git_oserror_fails_closed() -> None:
    assert run("git commit -m x", FakeRunner(OSError("boom")))[0] == 2

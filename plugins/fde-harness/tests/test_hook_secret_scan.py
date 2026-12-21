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
        if "--get-regexp" in argv:
            assert argv[-3:] == ["-z", "--get-regexp", "^alias\\."]
            if not self.aliases:
                return cp(1)
            return cp(0, out="".join(f"alias.{k}\n{v}\0" for k, v in self.aliases.items()))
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


def test_blocks_when_pre_commit_not_executable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hooks_dir = tmp_path / "githooks"
    hooks_dir.mkdir()
    (hooks_dir / "pre-commit").write_text("#!/bin/sh\nexit 0\n")
    (hooks_dir / "pre-commit").chmod(0o644)
    monkeypatch.setattr(hook_secret_scan, "HOOKS_DIR", hooks_dir)
    code, err = run("git commit -m x", Env(str(hooks_dir), tmp_path))
    assert code == 2
    assert "make setup" in err


def test_blocks_when_pre_commit_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hooks_dir = tmp_path / "githooks"
    hooks_dir.mkdir()
    monkeypatch.setattr(hook_secret_scan, "HOOKS_DIR", hooks_dir)
    assert run("git commit -m x", Env(str(hooks_dir), tmp_path))[0] == 2


def test_allows_when_pre_commit_executable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hooks_dir = tmp_path / "githooks"
    hooks_dir.mkdir()
    (hooks_dir / "pre-commit").write_text("#!/bin/sh\nexit 0\n")
    (hooks_dir / "pre-commit").chmod(0o755)
    monkeypatch.setattr(hook_secret_scan, "HOOKS_DIR", hooks_dir)
    assert run("git commit -m x", Env(str(hooks_dir), tmp_path))[0] == 0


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


@pytest.mark.parametrize("exc", [subprocess.TimeoutExpired("git", 5), OSError("boom")])
def test_alias_lookup_error_fails_closed(exc: Exception) -> None:
    assert run("git ci", FakeRunner(exc))[0] == 2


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


def test_many_unknown_subcommands_need_one_alias_lookup(tmp_path: Path) -> None:
    env = Env(None, tmp_path)
    assert run("git a ; git b ; git c ; git d ; git a", env)[0] == 0
    assert len(env.calls) == 1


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


# --- Fix round 4 -------------------------------------------------------------

CONTINUATIONS = [
    "git commit -m x \\\n  --no-verify",
    "git commit \\\n  -n -m x",
    "git \\\n  commit -n -m x",
    "git commit -m x \\\r\n  --no-verify",
]


@pytest.mark.parametrize("cmd", CONTINUATIONS)
def test_backslash_newline_joins_lines(cmd: str, hooks: Path, tmp_path: Path) -> None:
    code, err = run(cmd, Env(str(hooks), tmp_path))
    assert code == 2
    assert "no-verify" in err


HEREDOC_MSG = (
    "git commit -m \"$(cat <<'EOF'\n"
    "fix(harness): stop git commit --no-verify\n\n"
    "Doesn't let git commit -n skip the hook.\n"
    "EOF\n"
    ')"'
)
MESSAGE_FALSE_POSITIVES = [
    'git commit -m "feat(harness): block git commit --no-verify"',
    'git commit -m "fix: don\'t let git commit skip the hook"',
    HEREDOC_MSG,
    'git commit -m "docs: document git config core.hooksPath setup"',
    'grep -rn "git config core.hooksPath" .',
    'git commit -m "chore: set GIT_EDITOR=true in CI"',
    'echo "git commit -n"',
    'git commit -m "$(git log -1 --format=%s)"',
]


@pytest.mark.parametrize("cmd", MESSAGE_FALSE_POSITIVES)
def test_text_arguments_not_rescanned(cmd: str, hooks: Path, tmp_path: Path) -> None:
    assert run(cmd, Env(str(hooks), tmp_path)) == (0, "")


CODE_TOKENS = [
    'bash -c "git commit -n"',
    "sh -c 'git commit --no-verify -m x'",
    '/bin/zsh -lc "git commit -n"',
    'dash -e -c "cd a && git commit -n"',
    'eval "git commit -n -m x"',
    "eval git commit -m x -n",
    "echo `git commit -n`",
    'echo "`git commit -n`"',
    "$(git commit -n)",
    'x="$(git commit -n -m y)"',
    'echo "$(/usr/bin/git commit -n)"',
]


@pytest.mark.parametrize("cmd", CODE_TOKENS)
def test_code_tokens_rescanned(cmd: str, hooks: Path, tmp_path: Path) -> None:
    code, err = run(cmd, Env(str(hooks), tmp_path))
    assert code == 2
    assert "no-verify" in err


def test_unparseable_text_argument_allowed(hooks: Path, tmp_path: Path) -> None:
    cmd = 'git commit -m "fix: git commit can\'t skip it" && echo "won\'t"'
    assert run(cmd, Env(str(hooks), tmp_path))[0] == 0


def test_unparseable_shell_code_blocks(hooks: Path, tmp_path: Path) -> None:
    code, err = run('bash -c "git commit -m it\'s"', Env(str(hooks), tmp_path))
    assert code == 2
    assert "simpler form" in err


@pytest.mark.parametrize(
    "cmd",
    [
        "GIT_CONFIG_PARAMETERS=\"'alias.zz=commit -n'\" git zz -m x",
        "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.zz GIT_CONFIG_VALUE_0=x git zz",
        "GIT_CONFIG_GLOBAL=/tmp/x git status",
        "GIT_DIR=/x git status",
        "GIT_WORK_TREE=/x git log",
        "GIT_INDEX_FILE=/x git status",
        "GIT_OBJECT_DIRECTORY=/x git status",
        "GIT_EXEC_PATH=/x git zz",
        "export GIT_CONFIG_PARAMETERS=x; git zz",
        "GIT_EDITOR=true git commit -m x",
    ],
)
def test_dangerous_git_env_blocked_on_any_git_call(cmd: str, tmp_path: Path) -> None:
    env = Env(None, tmp_path)
    code, err = run(cmd, env)
    assert code == 2
    assert "GIT_" in err
    assert env.calls == []


@pytest.mark.parametrize(
    "cmd",
    [
        "GIT_EDITOR=true git rebase --continue",
        "GIT_PAGER=cat git log -1",
        "GIT_CONFIG_PARAMETERS=x ls",
    ],
)
def test_harmless_git_env_allowed_without_commit(cmd: str, tmp_path: Path) -> None:
    assert run(cmd, Env(None, tmp_path))[0] == 0


@pytest.mark.parametrize(
    "cmd",
    [
        "git --config-env=alias.zz=V zz -m x",
        "git --config-env alias.zz=V zz -m x",
        "git -c x.y=z zz",
        "git -c x.y=z lfs pull",
    ],
)
def test_config_on_non_builtin_blocked(cmd: str, tmp_path: Path) -> None:
    env = Env(None, tmp_path)
    assert run(cmd, env)[0] == 2
    assert env.calls == []


def test_config_on_builtin_non_commit_allowed(tmp_path: Path) -> None:
    assert run("git -c color.ui=never status", Env(None, tmp_path))[0] == 0


@pytest.mark.parametrize(
    "cmd",
    [
        "git config --get core.hooksPath",
        "git config --get-all alias.ci",
        "git config --get-regexp '^alias\\.'",
        "git config --list",
        "git config -l --show-origin",
        "git config --show-origin core.hooksPath",
        "git config --show-scope --get core.hooksPath",
        "git config get core.hooksPath",
    ],
)
def test_read_only_config_allowed(cmd: str, tmp_path: Path) -> None:
    assert run(cmd, Env(None, tmp_path))[0] == 0


@pytest.mark.parametrize(
    "cmd",
    [
        "git config core.hooksPath /x",
        "git config --unset core.hooksPath",
        "git config --add alias.ci 'commit -n'",
        "git config --global alias.ci 'commit -n'",
        "git config --show-origin core.hooksPath /x",
        "git config set alias.ci 'commit -n'",
        "git config include.path /tmp/evil",
    ],
)
def test_config_writes_blocked(cmd: str, tmp_path: Path) -> None:
    assert run(cmd, Env(None, tmp_path))[0] == 2


def test_setup_hint_only_mentions_make_setup(tmp_path: Path) -> None:
    _, err = run("git commit -m x", Env(None, tmp_path))
    assert "make setup" in err
    assert "git config" not in err


def test_chained_alias_resolved(hooks: Path, tmp_path: Path) -> None:
    env = Env(str(hooks), tmp_path, {"a": "b", "b": "commit -n"})
    assert run("git a -m x", env)[0] == 2
    ok = Env(str(hooks), tmp_path, {"a": "b", "b": "commit"})
    assert run("git a -m x", ok)[0] == 0


def test_alias_chain_too_deep_blocked(hooks: Path, tmp_path: Path) -> None:
    env = Env(str(hooks), tmp_path, {"a": "b", "b": "c", "c": "d", "d": "status"})
    code, err = run("git a", env)
    assert code == 2
    assert "too deep" in err
    ok = Env(str(hooks), tmp_path, {"a": "b", "b": "c", "c": "status"})
    assert run("git a", ok)[0] == 0


def test_alias_with_global_options_checked(hooks: Path, tmp_path: Path) -> None:
    env = Env(str(hooks), tmp_path, {"ci": "--no-pager -c core.hooksPath=/x commit"})
    assert run("git ci -m x", env)[0] == 2


@pytest.mark.parametrize(
    ("alias", "cmd"),
    [
        ("!git commit", "git sh -n -m x"),
        ("!git commit", "git sh --no-verify"),
        ('!f() { git commit -n "$@"; }; f', "git sh -m x"),
        ("!sh -c 'git commit -n'", "git sh"),
        ("!git ci", "git sh"),
    ],
)
def test_shell_alias_body_checked(alias: str, cmd: str, hooks: Path, tmp_path: Path) -> None:
    env = Env(str(hooks), tmp_path, {"sh": alias, "ci": "commit -n"})
    assert run(cmd, env)[0] == 2


def test_shell_alias_with_clean_commit_allowed(hooks: Path, tmp_path: Path) -> None:
    env = Env(str(hooks), tmp_path, {"sh": "!git add -A && git commit"})
    assert run("git sh -m x", env)[0] == 0
    unset = Env(None, tmp_path, {"sh": "!git commit"})
    assert run("git sh -m x", unset)[0] == 2


def test_shell_alias_env_checked(hooks: Path, tmp_path: Path) -> None:
    env = Env(str(hooks), tmp_path, {"sh": "!GIT_DIR=/x git commit"})
    assert run("git sh -m x", env)[0] == 2


def test_alias_lookup_unexpected_exit_fails_closed() -> None:
    assert run("git ci", FakeRunner(cp(128, err="fatal")))[0] == 2


def test_alias_case_insensitive(hooks: Path, tmp_path: Path) -> None:
    env = Env(str(hooks), tmp_path, {"ci": "commit -n"})
    assert run("git CI -m x", env)[0] == 2


def test_multiline_alias_value_checked(hooks: Path, tmp_path: Path) -> None:
    env = Env(str(hooks), tmp_path, {"sh": "!f() {\n git commit -n\n}; f"})
    assert run("git sh", env)[0] == 2


def test_non_builtin_without_alias_is_not_a_commit(tmp_path: Path) -> None:
    env = Env(None, tmp_path, {"st": "status"})
    assert run("git lfs pull && git st", env)[0] == 0
    assert len(env.calls) == 1


@pytest.mark.parametrize(
    "sub",
    [
        "blame", "grep", "cherry-pick", "revert", "am", "annotate", "apply", "archive",
        "bisect", "bundle", "cat-file", "check-ignore", "cherry", "clean", "count-objects",
        "describe", "difftool", "for-each-ref", "format-patch", "fsck", "gc", "help",
        "ls-files", "ls-remote", "ls-tree", "merge-base", "mergetool", "notes", "range-diff",
        "reflog", "repack", "replace", "rev-list", "shortlog", "show-ref", "sparse-checkout",
        "submodule", "symbolic-ref", "update-index", "update-ref", "var", "verify-commit",
        "version", "whatchanged", "worktree", "write-tree",
    ],
)  # fmt: skip
def test_broad_builtins_need_no_lookup(sub: str, tmp_path: Path) -> None:
    env = Env(None, tmp_path)
    assert run(f"git {sub} x", env)[0] == 0
    assert env.calls == []


def test_read_only_commands_with_many_subcommands_allowed(tmp_path: Path) -> None:
    cmd = "git blame a.py; git grep TODO; git cherry-pick abc; git revert def"
    assert run(cmd, Env(None, tmp_path))[0] == 0


@pytest.mark.parametrize("arg", ["--no-veri", "--no-verif", "--no-verify"])
def test_no_verify_prefixes_blocked(arg: str, hooks: Path, tmp_path: Path) -> None:
    assert run(f"git commit {arg} -m x", Env(str(hooks), tmp_path))[0] == 2


@pytest.mark.parametrize("arg", ["--no-verbose", "--no-ver", "--no-edit"])
def test_other_no_options_allowed(arg: str, hooks: Path, tmp_path: Path) -> None:
    assert run(f"git commit {arg} -m x", Env(str(hooks), tmp_path))[0] == 0


def test_equivalent_repo_paths_counted_once(hooks: Path, tmp_path: Path) -> None:
    cmd = "git -C a commit -m x; git -C ./a commit -m y; git -C a/../b commit; git -C c commit"
    assert run(cmd, Env(str(hooks), tmp_path))[0] == 0
    cmd4 = cmd + "; git -C d commit"
    assert run(cmd4, Env(str(hooks), tmp_path))[0] == 2


def test_alias_lookup_repos_count_towards_cap(tmp_path: Path) -> None:
    cmd = "; ".join(f"git -C r{i} zz" for i in range(4))
    code, err = run(cmd, Env(None, tmp_path))
    assert code == 2
    assert "too many repositories" in err


# --- Fix round 5 -------------------------------------------------------------

FN_ALIAS = '!f() { git commit "$@"; }; f'
SH2_ALIAS = "!sh -c 'git commit \"$@\"' -"


@pytest.mark.parametrize(
    ("alias", "cmd", "code"),
    [
        (FN_ALIAS, "git fwd --no-verify -m x", 2),
        (FN_ALIAS, "git fwd -n -m x", 2),
        (FN_ALIAS, "git fwd -m x", 0),
        (SH2_ALIAS, "git fwd -m x -n", 2),
        (SH2_ALIAS, "git fwd -m x", 0),
        ("!git commit $1 -m x", "git fwd -n", 2),
        ('!f() { git ci "$@"; }; f', "git fwd -n", 2),
    ],
)
def test_forwarding_shell_alias_checks_call_args(
    alias: str, cmd: str, code: int, hooks: Path, tmp_path: Path
) -> None:
    env = Env(str(hooks), tmp_path, {"fwd": alias, "ci": "commit"})
    assert run(cmd, env)[0] == code


def claude_heredoc(prefix: str, message: str) -> str:
    return f"{prefix} \"$(cat <<'EOF'\n{message}\nEOF\n)\""


HEREDOC_MESSAGES = [
    'docs: "Don\'t skip hooks" section',
    'fix: block "use git commit -n here" patterns',
    'docs: mention "export GIT_DIR=x" and git',
    "msg",
]


@pytest.mark.parametrize("message", HEREDOC_MESSAGES)
def test_quoted_heredoc_commit_message_allowed(message: str, hooks: Path, tmp_path: Path) -> None:
    cmd = claude_heredoc("git commit -m", message)
    assert run(cmd, Env(str(hooks), tmp_path)) == (0, "")


@pytest.mark.parametrize(
    "cmd",
    [
        claude_heredoc("gh pr create --title t --body", 'Run "git commit -n" never.\nDon\'t.'),
        "git commit -F - <<'EOF'\nDon't \"skip\" git commit -n\nEOF",
        'git commit -F - <<"EOF"\nwon\'t $(git commit -n)\nEOF',
        "git commit -F - <<-'EOF'\n\tgit commit --no-verify\n\tEOF\necho done",
        "git commit -F - <<\\EOF\nit's git commit -n\nEOF",
    ],
)
def test_quoted_heredoc_bodies_are_data(cmd: str, hooks: Path, tmp_path: Path) -> None:
    assert run(cmd, Env(str(hooks), tmp_path)) == (0, "")


@pytest.mark.parametrize(
    "cmd",
    [
        "cat <<EOF\n$(git commit -n -m x)\nEOF",
        "cat <<'EOF' && git commit -n -m x\nbody\nEOF",
        "sh <<'EOF'\ngit commit -n -m x\nEOF",
        "cat <<'A' <<'B'\nx\nA\ny\nB\ngit commit -n",
    ],
)
def test_heredoc_edges_still_blocked(cmd: str, hooks: Path, tmp_path: Path) -> None:
    assert run(cmd, Env(str(hooks), tmp_path))[0] == 2


@pytest.mark.parametrize(
    "cmd",
    [
        'echo "x $(git commit -n)"',
        'out="$(cd . && git commit -n -m x)"',
        'echo "a `git commit -n` b"',
        'echo "$(echo $(git commit -n))"',
        "echo 'x $(git commit --no-verify)'",
        'echo "git commit -n -m x" | sh',
        'echo "git commit -n -m x" |& bash',
        'printf %s "git commit -n" | xargs -I{} sh -c {}',
        'sh <<< "git commit -n -m x"',
    ],
)
def test_substitutions_and_interpreter_pipes_blocked(cmd: str, hooks: Path, tmp_path: Path) -> None:
    assert run(cmd, Env(str(hooks), tmp_path))[0] == 2


@pytest.mark.parametrize(
    "cmd",
    [
        "echo hello | python3 -c 'print(1)'",
        "git log --oneline | head -5",
        'git commit -m "docs: run \\`git commit -n\\` never"',
        'git commit -m "$(git log -1 --format=%s)"',
        'echo "it\'s $(date)"',
        "git status || sh -c 'echo commit'",
    ],
)
def test_substitution_and_pipe_non_bypasses_allowed(cmd: str, hooks: Path, tmp_path: Path) -> None:
    assert run(cmd, Env(str(hooks), tmp_path))[0] == 0


def test_alias_values_read_nul_separated(hooks: Path, tmp_path: Path) -> None:
    env = Env(str(hooks), tmp_path, {"sh": "!f() {\nalias.zz status\n git commit -n\n}; f"})
    assert run("git sh", env)[0] == 2


@pytest.mark.parametrize(
    "cmd",
    [
        "git config --remove-section alias",
        "git config --rename-section alias other",
        "git config --rename-section other ALIAS",
        "git config --global --remove-section core",
        "git config rename-section include x",
        'git config remove-section includeIf."gitdir:/x"',
        'git config --remove-section "core"',
    ],
)
def test_config_section_rename_remove_blocked(cmd: str, tmp_path: Path) -> None:
    assert run(cmd, Env(None, tmp_path))[0] == 2


def test_config_section_rename_remove_other_allowed(tmp_path: Path) -> None:
    assert run("git config --remove-section color", Env(None, tmp_path))[0] == 0
    assert run("git config rename-section color hue", Env(None, tmp_path))[0] == 0


@pytest.mark.parametrize(
    ("cmd", "code"),
    [
        ("git commit -m x 2>&1 --no-verify", 2),
        ("git commit -m x > /tmp/out -n", 2),
        ("git commit -m x &> /tmp/out --no-verify", 2),
        ("git commit -m x 2>/dev/null >>log -n", 2),
        ("git commit -m x 2>&1 | tail -3", 0),
        ("git commit -m x > /tmp/out; ls -n", 0),
    ],
)
def test_redirections_do_not_end_commit_args(
    cmd: str, code: int, hooks: Path, tmp_path: Path
) -> None:
    assert run(cmd, Env(str(hooks), tmp_path))[0] == code


def test_within_compares_path_parts_case_insensitively() -> None:
    within = hook_secret_scan._within  # pure path logic: no file system, runs on every OS
    assert within("/A/b/.githooks", "/a/B") == ".githooks"
    assert within("/Repo/X/.GitHooks", "/repo/x") == ".GitHooks"  # keeps the given spelling
    assert within("/a/b", "/A/B") is None  # the root itself
    assert within("/a/bc/.githooks", "/a/b") is None  # a sibling sharing a prefix
    assert within("/a", "/a/b") is None  # a parent of the root
    assert hook_secret_scan._too_broad("..") and hook_secret_scan._too_broad("../..")
    assert not hook_secret_scan._too_broad("../sibling-hooks")

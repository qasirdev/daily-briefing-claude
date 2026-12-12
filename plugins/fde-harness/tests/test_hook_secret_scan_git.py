"""Guard tests against real git in throwaway repos (core.hooksPath set per repo)."""

from __future__ import annotations

import io
import json
import os
import subprocess
from pathlib import Path

import hook_secret_scan
import pytest
from hook_secret_scan import main
from test_hook_secret_scan import CONTINUATIONS, MESSAGE_FALSE_POSITIVES


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, timeout=10)


@pytest.fixture(autouse=True)
def hermetic_git(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "core.hooksPath", str(hook_secret_scan.HOOKS_DIR))
    return tmp_path


def guard(command: str, cwd: Path) -> tuple[int, str]:
    data = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd)}
    err = io.StringIO()
    return main(io.StringIO(json.dumps(data)), err), err.getvalue()


@pytest.mark.parametrize("cmd", CONTINUATIONS)
def test_continuations_blocked(cmd: str, repo: Path) -> None:
    assert guard(cmd, repo)[0] == 2


@pytest.mark.parametrize(
    "cmd", [*MESSAGE_FALSE_POSITIVES, "git status", 'echo "it\'s done"', "git commit -m x"]
)
def test_ordinary_commands_allowed(cmd: str, repo: Path) -> None:
    assert guard(cmd, repo) == (0, "")


def test_unconfigured_repo_blocked(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q")
    code, err = guard("git commit -m x", tmp_path)
    assert code == 2
    assert "make setup" in err


@pytest.mark.parametrize(
    "cmd",
    [
        "git --config-env=alias.zz=V zz -m x",
        "GIT_CONFIG_PARAMETERS=\"'alias.zz=commit -n'\" git zz -m x",
    ],
)
def test_alias_injection_blocked(cmd: str, repo: Path) -> None:
    assert guard(cmd, repo)[0] == 2


def test_real_aliases_resolved(repo: Path) -> None:
    git(repo, "config", "alias.a", "b")
    git(repo, "config", "alias.b", "commit -n")
    git(repo, "config", "alias.sh", "!git commit")
    git(repo, "config", "alias.ci", "commit")
    git(repo, "config", "alias.st", "status -s")
    assert guard("git a -m x", repo)[0] == 2
    assert guard("git sh -n -m x", repo)[0] == 2
    assert guard("git ci --no-verify -m x", repo)[0] == 2
    assert guard("git ci -m x", repo)[0] == 0
    assert guard("git st && git lfs version", repo)[0] == 0


def test_read_only_config_allowed(repo: Path) -> None:
    assert guard("git config --get core.hooksPath", repo)[0] == 0
    assert guard("git config core.hooksPath /tmp", repo)[0] == 2


@pytest.mark.parametrize(
    ("alias", "cmd", "code"),
    [
        ('!f() { git commit "$@"; }; f', "git fn --no-verify -m x", 2),
        ('!f() { git commit "$@"; }; f', "git fn -n -m x", 2),
        ('!f() { git commit "$@"; }; f', "git fn -m x", 0),
        ("!sh -c 'git commit \"$@\"' -", "git fn -m x -n", 2),
        ("!sh -c 'git commit \"$@\"' -", "git fn -m x", 0),
    ],
)
def test_forwarding_shell_aliases(alias: str, cmd: str, code: int, repo: Path) -> None:
    git(repo, "config", "alias.fn", alias)
    assert guard(cmd, repo)[0] == code


@pytest.mark.parametrize(
    ("cmd", "code"),
    [
        ('git commit -m "$(cat <<\'EOF\'\ndocs: "Don\'t skip hooks" section\nEOF\n)"', 0),
        ('echo "x $(git commit -n)"', 2),
        ('echo "git commit -n -m x" | sh', 2),
        ("git commit -m x 2>&1 --no-verify", 2),
    ],
)
def test_round5_real_git(cmd: str, code: int, repo: Path) -> None:
    assert guard(cmd, repo)[0] == code

"""Tests for the protect-env PreToolUse hook (standing rule #12)."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest
from hook_protect_env import is_secret_store_command, main, names_env_file


def run(payload: dict[str, Any]) -> int:
    return main(io.StringIO(json.dumps(payload)), io.StringIO())


@pytest.mark.parametrize("p", ["/repo/.env", ".env.local", "a/.envrc", ".env.production"])
def test_read_of_env_blocked(p: str) -> None:
    assert run({"tool_name": "Read", "tool_input": {"file_path": p}}) == 2


@pytest.mark.parametrize("p", [".env.example", "src/env.py", "docs/.environment.md", "README.md"])
def test_other_files_allowed(p: str) -> None:
    assert run({"tool_name": "Read", "tool_input": {"file_path": p}}) == 0


@pytest.mark.parametrize("tool", ["Edit", "Write", "MultiEdit"])
def test_write_tools_on_env_blocked(tool: str) -> None:
    assert run({"tool_name": tool, "tool_input": {"file_path": ".env"}}) == 2


@pytest.mark.parametrize(
    "c",
    [
        "cat .env",
        "grep KEY .env.local",
        "source .env && make",
        "cp .env /tmp/x",
        "python3 -c \"open('.env')\"",
        "security find-generic-password -s x -w",
        "security dump-keychain",
        "op read op://v/i/f",
        "ls && op item list",
    ],
)
def test_bash_secret_access_blocked(c: str) -> None:
    assert run({"tool_name": "Bash", "tool_input": {"command": c}}) == 2


@pytest.mark.parametrize(
    "c", ["ls -la", "cat .env.example", "echo $HOME/.environment", "make check"]
)
def test_bash_other_allowed(c: str) -> None:
    assert run({"tool_name": "Bash", "tool_input": {"command": c}}) == 0


def test_grep_on_env_path_blocked() -> None:
    assert run({"tool_name": "Grep", "tool_input": {"pattern": "KEY", "path": ".env"}}) == 2


def test_block_message_cites_rule() -> None:
    err = io.StringIO()
    payload = {"tool_name": "Read", "tool_input": {"file_path": ".env"}}
    assert main(io.StringIO(json.dumps(payload)), err) == 2
    assert err.getvalue().startswith("Blocked by standing rule #12:")
    assert ".env.example" in err.getvalue()


@pytest.mark.parametrize(
    "stdin",
    [
        "not json",
        "{}",
        '{"tool_name": "Read"}',
        '{"tool_name": "Read", "tool_input": {"file_path": 5}}',
    ],
)
def test_malformed_input_allowed(stdin: str) -> None:
    assert main(io.StringIO(stdin), io.StringIO()) == 0


def test_helpers() -> None:
    assert names_env_file("x/.env") and not names_env_file(".env.example")
    assert is_secret_store_command("op read x") and not is_secret_store_command("echo op")


@pytest.mark.parametrize(
    "c",
    [
        "cat .Env.local",
        "cat ./.env",
        "source .env",
        "ls\nop read x",
        "FOO=1 op read x",
        "sudo op read x",
        "env op read x",
        "/opt/homebrew/bin/op read x",
        "x | xargs op",
        "ls | op item list",
        "echo $(op read x)",
        "security export -k x",
        "security find-key x",
    ],
)
def test_bash_more_blocked(c: str) -> None:
    assert run({"tool_name": "Bash", "tool_input": {"command": c}}) == 2


@pytest.mark.parametrize(
    "c", ["cat .ENV.EXAMPLE", "echo op", "cat op.txt", "cat .envoy", "grep -r ENV_VAR ."]
)
def test_bash_more_allowed(c: str) -> None:
    assert run({"tool_name": "Bash", "tool_input": {"command": c}}) == 0


def test_uppercase_env_read_blocked() -> None:
    assert run({"tool_name": "Read", "tool_input": {"file_path": ".ENV"}}) == 2


def test_grep_glob_blocked_and_pattern_ignored() -> None:
    assert run({"tool_name": "Grep", "tool_input": {"pattern": "x", "glob": ".env*"}}) == 2
    assert run({"tool_name": "Grep", "tool_input": {"pattern": r"\.env", "path": "src"}}) == 0


def test_symlink_to_env_blocked(tmp_path: Path) -> None:
    target = tmp_path / ".env"
    target.write_text("")
    (tmp_path / "config").symlink_to(target)
    payload = {"tool_name": "Read", "tool_input": {"file_path": "config"}, "cwd": str(tmp_path)}
    assert run(payload) == 2

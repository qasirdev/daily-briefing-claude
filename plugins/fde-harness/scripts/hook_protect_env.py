#!/usr/bin/env python3
"""PreToolUse hook: keep the agent away from `.env` files and the keychain (standing rule #12).

A fast, text-level check. It may over-match (a harmless command that merely names `.env`);
obfuscated names (`.e''nv`, variables, globs) are a documented, accepted residual. The
references-only `.env` and the settings deny rules are the other layers.

Accepted residuals: obfuscated names (`.e''nv`), variables and globs (`.e*`); `op` behind
wrappers that take flags (`sudo -u x op`); a `.env/` directory (e.g. a virtualenv) is blocked.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Any, TextIO

sys.path.insert(0, str(Path(__file__).resolve().parent))

from hooklib import read_payload  # noqa: E402

BLOCKED = 2
ALLOWED = 0
ENV_TOKEN = re.compile(r"(?<![\w.])\.env(?:rc)?(?:\.[\w-]+)?(?![\w])", re.IGNORECASE)
SECRET_STORE = re.compile(
    r"\bsecurity\s+(?:find-generic-password|find-internet-password|dump-keychain"
    r"|export|find-key|find-certificate)\b"
    r"|(?:^|[;&|(`\n]|\$\()\s*(?:(?:\w+=\S*|sudo|env|command|nohup|xargs|exec|time)\s+)*"
    r"(?:\S*/)?op(?:\s|$)",
    re.MULTILINE,
)
FILE_TOOLS = {"Read", "Grep", "Edit", "Write", "MultiEdit"}
MESSAGE = (
    "Blocked by standing rule #12: secrets live in the macOS Keychain and `.env` holds only "
    "references; the agent never reads `.env`/`.envrc` or queries the keychain. "
    "See `.env.example` for variable names."
)


def names_env_file(text: str) -> bool:
    """True if text has a `.env`, `.envrc` or `.env.<suffix>` token other than `.env.example`."""
    return any(m.group(0).lower() != ".env.example" for m in ENV_TOKEN.finditer(text))


def is_secret_store_command(command: str) -> bool:
    """True for keychain reads (`security ...`) or any `op` invocation."""
    return SECRET_STORE.search(command) is not None


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _resolved_names_env(value: str, cwd: str) -> bool:
    """Check the basename of the symlink-resolved path (never reads the file)."""
    if not value:
        return False
    try:
        resolved = os.path.realpath(os.path.join(cwd, value))
    except (OSError, ValueError):
        return False
    return names_env_file(os.path.basename(resolved))


def main(stdin: TextIO, err: TextIO) -> int:
    payload = read_payload(stdin)
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return ALLOWED
    tool = _text(payload.get("tool_name"))
    if tool == "Bash":
        command = _text(tool_input.get("command"))
        blocked = names_env_file(command) or is_secret_store_command(command)
    elif tool in FILE_TOOLS:
        cwd = _text(payload.get("cwd"))
        values = [_text(tool_input.get(key)) for key in ("file_path", "path", "glob")]
        blocked = any(names_env_file(v) for v in values) or any(
            _resolved_names_env(v, cwd) for v in values[:2]
        )
    else:
        blocked = False
    if blocked:
        err.write(MESSAGE + "\n")
        return BLOCKED
    return ALLOWED


if __name__ == "__main__":
    sys.exit(main(sys.stdin, sys.stderr))

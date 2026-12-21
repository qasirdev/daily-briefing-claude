"""Shared helpers for fde-harness hook scripts (stdlib only)."""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, TextIO

CONFIG_FILE = Path(".claude") / "fde-harness.json"
INVALID_CONFIG = "fde-harness: invalid .claude/fde-harness.json"

Runner = Callable[[Sequence[str], Path, float], "subprocess.CompletedProcess[str]"]


def default_runner(
    argv: Sequence[str], cwd: Path, timeout: float
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(argv), cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False
    )


def read_payload(stream: TextIO) -> dict[str, Any]:
    try:
        data = json.load(stream)
    except (json.JSONDecodeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def payload_cwd(payload: dict[str, Any]) -> Path:
    cwd = payload.get("cwd")
    return Path(cwd) if isinstance(cwd, str) and cwd else Path.cwd()


def resolve_tool(name: str, cwd: Path, *, allow_local: bool = True) -> str | None:
    """Find an executable. With allow_local=False only PATH is trusted (not repo-planted)."""
    if allow_local:
        for rel in (Path(".venv") / "bin" / name, Path("node_modules") / ".bin" / name):
            candidate = cwd / rel
            if candidate.is_file():
                return str(candidate)
    return shutil.which(name)


class InvalidConfig(ValueError):
    """`.claude/fde-harness.json` exists but is not a readable JSON object."""

    def __init__(self) -> None:
        super().__init__(INVALID_CONFIG)


def load_config(root: Path) -> dict[str, Any]:
    """The repo's `.claude/fde-harness.json` as a dict; {} only when the file is absent.

    The file is owned by the human; every key is optional and read with a default. A file
    that is present but unreadable, not JSON or not an object raises InvalidConfig, so a typo
    is reported instead of being read as an absent file.
    """
    path = root / CONFIG_FILE
    try:
        text = path.read_text()
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as exc:  # unreadable, or not UTF-8
        raise InvalidConfig from exc
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise InvalidConfig from exc
    if not isinstance(data, dict):
        raise InvalidConfig
    return data

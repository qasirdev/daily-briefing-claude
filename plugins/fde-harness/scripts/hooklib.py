"""Shared helpers for fde-harness hook scripts (stdlib only)."""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, TextIO

CONFIG_FILE = Path(".claude") / "fde-harness.json"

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


def load_config(root: Path) -> dict[str, Any]:
    """The repo's `.claude/fde-harness.json` as a dict; {} when absent or unusable.

    The file is owned by the human; every key is optional and read with a default.
    """
    try:
        data = json.loads((root / CONFIG_FILE).read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}

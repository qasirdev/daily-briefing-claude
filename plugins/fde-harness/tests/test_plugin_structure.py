from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

PLUGIN = Path(__file__).resolve().parent.parent
MANIFEST = PLUGIN / ".claude-plugin" / "plugin.json"
HOOKS = PLUGIN / "hooks" / "hooks.json"


def all_hook_commands() -> list[str]:
    data: dict[str, Any] = json.loads(HOOKS.read_text())
    return [
        h["command"]
        for entries in data["hooks"].values()
        for entry in entries
        for h in entry["hooks"]
    ]


def test_manifest() -> None:
    m = json.loads(MANIFEST.read_text())
    assert m["name"] == "fde-harness"
    assert m["version"] == "0.1.0"


def test_hook_commands_point_to_existing_scripts() -> None:
    cmds = all_hook_commands()
    assert cmds
    for cmd in cmds:
        found = re.search(r"scripts/\w+\.py", cmd)
        assert found
        assert (PLUGIN / found.group()).exists()


def test_secret_scan_timeout_covers_two_scans() -> None:
    data = json.loads(HOOKS.read_text())
    hook = data["hooks"]["PreToolUse"][0]["hooks"][0]
    assert hook["timeout"] >= 150

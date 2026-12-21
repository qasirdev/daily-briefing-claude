from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

PLUGIN = Path(__file__).resolve().parent.parent
MANIFEST = PLUGIN / ".claude-plugin" / "plugin.json"
HOOKS = PLUGIN / "hooks" / "hooks.json"


def frontmatter(path: Path) -> dict[str, str]:
    lines = path.read_text().splitlines()
    assert lines and lines[0].strip() == "---", f"{path} lacks frontmatter"
    fm: dict[str, str] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            return fm
        if ":" in line and not line.startswith((" ", "\t")):
            key, value = line.split(":", 1)
            fm[key.strip()] = value.strip()
    raise AssertionError(f"{path} frontmatter not closed")


def agent_files() -> list[Path]:
    return sorted((PLUGIN / "agents").glob("*.md"))


def skill_files() -> list[Path]:
    return sorted((PLUGIN / "skills").glob("*/SKILL.md"))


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
    assert m["version"] == "0.2.0"


def test_hook_commands_point_to_existing_scripts() -> None:
    cmds = all_hook_commands()
    assert cmds
    for cmd in cmds:
        found = re.search(r"scripts/\w+\.py", cmd)
        assert found
        assert (PLUGIN / found.group()).exists()


def test_secret_scan_guard_has_timeout() -> None:
    data = json.loads(HOOKS.read_text())
    hook = data["hooks"]["PreToolUse"][0]["hooks"][0]
    assert hook["timeout"] >= 60


def test_agents_and_skills_exist() -> None:
    assert agent_files()
    assert skill_files()


def test_agents_frontmatter() -> None:
    for f in agent_files():
        fm = frontmatter(f)
        assert fm["name"] == f.stem
        assert fm["description"]
        assert "Edit" in fm["disallowedTools"]


def test_agents_document_verdict_contract() -> None:
    for f in agent_files():
        assert "VERDICT: approve | not-done | unsure" in f.read_text()
        assert "- [high|medium|low] path:line: problem" in f.read_text()


def test_skills_frontmatter() -> None:
    for f in skill_files():
        fm = frontmatter(f)
        assert fm["name"] == f.parent.name
        assert fm["description"]


def test_agent_and_skill_files_within_80_lines() -> None:
    for f in agent_files() + skill_files():
        assert len(f.read_text().splitlines()) <= 80, f

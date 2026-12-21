from __future__ import annotations

import re

from test_plugin_structure import PLUGIN, frontmatter

SKILL = PLUGIN / "skills" / "release-check" / "SKILL.md"


def test_release_check_skill_lists_public_repo_requirement() -> None:
    fm = frontmatter(SKILL)
    assert fm["name"] == "release-check"
    assert fm["description"]
    body = SKILL.read_text()
    items = re.findall(r"^- \[ \] (.+)$", body, re.M)
    joined = "\n".join(items)
    assert re.search(r"repo(sitory)? is public", joined)
    assert re.search(r"GHCR package .*public", joined)
    assert "main" in joined and "green" in joined
    assert "CHANGELOG.md" in joined
    assert "plugin.json" in joined
    assert re.search(r"merge-base --is-ancestor", joined)  # the tag's commit is on main
    assert "gh attestation verify" in body
    assert "oci://ghcr.io/qasirdev/daily-briefing-demo:" in body
    assert "--repo qasirdev/daily-briefing-claude" in body
    rules = body.split("## Rules")[1]
    for command in ("git tag", "git push --tags", "gh release"):
        assert command in rules  # named as never run by the skill

from __future__ import annotations

import re

from test_plugin_structure import PLUGIN, frontmatter

SKILL = PLUGIN / "skills" / "release-check" / "SKILL.md"


def test_release_check_skill_lists_public_repo_requirement() -> None:
    fm = frontmatter(SKILL)
    assert fm["name"] == "release-check"
    assert fm["description"]
    body = SKILL.read_text()
    before = body.split("## Before the tag")[1].split("## After the release")[0]
    after = body.split("## After the release")[1].split("## Rules")[0]
    joined = "\n".join(re.findall(r"^- \[ \] (.+)$", before, re.M))
    assert re.search(r"repo(sitory)? is public", joined)
    assert "main" in joined and "green" in joined
    assert "CHANGELOG.md" in joined
    # Both the CHANGELOG and the plugin version are read from the commit being tagged.
    changelog = next(line for line in joined.splitlines() if "CHANGELOG" in line)
    assert "git show <commit>:CHANGELOG.md" in changelog
    assert "origin/main" not in changelog
    # The plugin version is read from the commit being tagged, not the working tree.
    assert "git show <commit>:plugins/fde-harness/.claude-plugin/plugin.json" in joined
    assert re.search(r"merge-base --is-ancestor", joined)  # the tag's commit is on main
    assert "release.yml" in joined  # the workflow refuses it too (defence in depth)
    # The GHCR package exists only after the first push, so it is checked after the release.
    assert "GHCR" not in before
    assert re.search(r"^- \[ \] .*GHCR package .*public", after, re.M)
    assert "gh attestation verify" in body
    assert "oci://ghcr.io/qasirdev/daily-briefing-demo:" in body
    assert "--repo qasirdev/daily-briefing-claude" in body
    rules = body.split("## Rules")[1]
    for command in ("git tag", "git push --tags", "gh release"):
        assert command in rules  # named as never run by the skill

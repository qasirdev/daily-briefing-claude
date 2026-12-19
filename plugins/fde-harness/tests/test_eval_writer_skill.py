from __future__ import annotations

import re

from test_plugin_structure import PLUGIN, frontmatter

SKILL = PLUGIN / "skills" / "eval-writer" / "SKILL.md"


def test_eval_writer_skill_forbids_real_export_paths() -> None:
    fm = frontmatter(SKILL)
    assert fm["name"] == "eval-writer"
    assert fm["description"]
    body = SKILL.read_text()
    reads = re.search(r"## What it reads\n(.*?)\n## ", body, re.S)
    assert reads is not None
    section = reads.group(1)
    assert re.search(r"[Oo]nly a file whose name ends in `\.shape\.jsonl`", section)
    assert "Never any other file under `~/.daily-briefing/`" in section
    assert "`<date>.jsonl`" in section  # the text export is named as off limits
    rules = body.split("## Rules")[1]
    assert "backend/app/features/evals/golden/<slug>.yaml" in rules
    assert "Never commit" in rules
    assert "# draft: human to finish" in body
    assert "Example " in body and "example.com" in body

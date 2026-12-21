from __future__ import annotations

import re

from test_plugin_structure import PLUGIN, frontmatter

SKILL = PLUGIN / "skills" / "eval-writer" / "SKILL.md"
DRAFTS = "backend/app/features/evals/drafts/"


def section(body: str, heading: str) -> str:
    found = re.search(rf"## {heading}\n(.*?)(?=\n## |\Z)", body, re.S)
    assert found is not None, heading
    return found.group(1)


def test_eval_writer_skill_forbids_real_export_paths() -> None:
    fm = frontmatter(SKILL)
    assert fm["name"] == "eval-writer"
    assert fm["description"]
    body = SKILL.read_text()
    reads = section(body, "What it reads")
    assert re.search(r"[Oo]nly these three", reads)
    assert "`.shape.jsonl`" in reads
    assert "text the human types" in reads
    assert re.search(r"existing golden cases .*invented data", reads)  # step 4 is now listed
    assert "Never any other file under `~/.daily-briefing/`" in reads
    assert "`<date>.jsonl`" in reads  # the text export is named as off limits
    bans = section(body, "Never")
    for ban in ("cli feedback export", "database", "the app or its pages", "~/.daily-briefing/"):
        assert ban in bans, ban
    rules = section(body, "Rules")
    assert f"{DRAFTS}<slug>.yaml" in rules
    assert "golden" in rules and "move" in rules  # the human promotes a finished draft
    assert "Never commit" in rules
    assert "# draft: human to finish" in body
    assert "Example " in body and "example.com" in body


def test_eval_writer_never_writes_into_the_golden_dir() -> None:
    body = SKILL.read_text()
    assert "evals/golden/<slug>.yaml" not in body
    assert "the evals drafts dir (this repo: `backend/app/features/evals/drafts/`)" in body

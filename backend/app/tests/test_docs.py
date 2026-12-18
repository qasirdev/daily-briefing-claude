"""Spec 016: README reliability claims point into the matrix; the setup guide keeps its order."""

import re
from pathlib import Path

ROOT = Path(__file__).parents[3]
README = ROOT / "README.md"
SPEC = ROOT / "specs" / "016-reliability.md"
GUIDE = ROOT / "docs" / "final-setup.md"
START, END = "<!-- reliability:start -->", "<!-- reliability:end -->"
ID = re.compile(r"\bI(\d+)\b")


def test_readme_reliability_claims_are_in_matrix() -> None:
    text = README.read_text(encoding="utf-8")
    assert text.count(START) == 1 and text.count(END) == 1
    section = text.split(START, 1)[1].split(END, 1)[0]
    matrix_ids = {
        f"I{n}"
        for n in re.findall(r"^\|\s*I(\d+)\s*\|", SPEC.read_text(encoding="utf-8"), re.MULTILINE)
    }
    assert matrix_ids == {f"I{n}" for n in range(1, 11)}
    claims = [line for line in section.splitlines() if line.strip()]
    assert claims
    for line in claims:
        ids = {f"I{n}" for n in ID.findall(line)}
        assert len(ids) == 1, f"claim must name exactly one id: {line}"
        assert ids <= matrix_ids, f"unknown id in: {line}"


def test_setup_guide_switches_to_production_before_real_auth() -> None:
    text = GUIDE.read_text(encoding="utf-8")
    step = text.split("## 9. ", 1)[1].split("\n## ", 1)[0]
    production = step.index("In production")
    real_auth = step.index("google-auth")
    assert production < real_auth
    assert "calendar_auth" in step

"""Spec 016: the README story and reliability claims; the setup guide order and coverage."""

import json
import re
from pathlib import Path

ROOT = Path(__file__).parents[3]
README = ROOT / "README.md"
SPEC = ROOT / "specs" / "016-reliability.md"
GUIDE = ROOT / "docs" / "final-setup.md"
START, END = "<!-- reliability:start -->", "<!-- reliability:end -->"
ID = re.compile(r"\bI(\d+)\b")


def test_readme_reliability_claims_are_in_matrix() -> None:
    _assert_reliability_claims_in_matrix()


def _assert_reliability_claims_in_matrix() -> None:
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


# The README story (Phase 3, spec 016 checks 8-15): a stranger reads these sections in this order.
SECTIONS = [
    "What it is",
    "Try the demo",
    "Demo video",
    "What a morning looks like",
    "Why it is safe",
    "Reliability evidence",
    "Architecture",
    "How it was built",
    "Install the plugin in your repo",
    "Verify a release",
    "Run it for real",
    "Repo map",
]
MARKETPLACE = ROOT / ".claude-plugin" / "marketplace.json"
REPO = "qasirdev/daily-briefing-claude"
MARKETING = ("revolutionary", "seamless", "blazing", "cutting-edge", "world-class", "game-chang")


def _section(text: str, heading: str) -> str:
    return text.split(f"\n## {heading}\n", 1)[1].split("\n## ", 1)[0]


def test_readme_sections_in_order() -> None:
    text = README.read_text(encoding="utf-8")
    headings = re.findall(r"^## (.+)$", text, re.MULTILINE)
    assert headings == SECTIONS
    intro = text.split("\n## ", 1)[0]
    assert intro.startswith("# daily-briefing-claude\n")
    assert len([line for line in intro.splitlines()[1:] if line.strip()]) == 3
    assert len([line for line in _section(text, "What it is").splitlines() if line.strip()]) == 3


def test_readme_demo_section_holds_the_block_and_the_video_slot() -> None:
    text = README.read_text(encoding="utf-8")
    demo = _section(text, "Try the demo")
    assert "<!-- demo:start -->" in demo and "<!-- demo:end -->" in demo
    assert "git clone https://github.com/qasirdev/daily-briefing-claude" in demo
    assert "make demo-down && make demo" in demo
    video = _section(text, "Demo video")
    assert "<!-- demo-video -->" in video
    assert "http" not in video  # the owner fills the link; no placeholder URL


def test_readme_mermaid_block_present() -> None:
    text = README.read_text(encoding="utf-8")
    assert text.count("```mermaid") == 1
    block = _section(text, "Architecture").split("```mermaid\n", 1)[1].split("\n```", 1)[0]
    assert len(block.splitlines()) <= 30
    for node in ("launchd", "load_inputs", "classify", "judge", "decide", "persist", "Postgres"):
        assert node in block, node
    for part in ("FastAPI", "confirm cards", "executor", "off by default", "make demo"):
        assert part in block, part


def test_readme_plugin_install_matches_marketplace() -> None:
    section = _section(README.read_text(encoding="utf-8"), "Install the plugin in your repo")
    market = json.loads(MARKETPLACE.read_text(encoding="utf-8"))
    plugin = market["plugins"][0]["name"]
    commands = re.findall(r"^/\S.*$", section, re.MULTILINE)
    assert commands == [
        f"/plugin marketplace add {REPO}",
        f"/plugin install {plugin}@{market['name']}",
        f"/{plugin}:setup",
    ]
    assert "git config core.hooksPath .githooks" in section
    assert "plugins/fde-harness/README.md" in section


def test_readme_verify_release_names_every_artifact() -> None:
    section = _section(README.read_text(encoding="utf-8"), "Verify a release")
    verifies = re.findall(r"^gh attestation verify (\S+) --repo (\S+)$", section, re.MULTILINE)
    assert [repo for _, repo in verifies] == [REPO] * 3
    subjects = [subject for subject, _ in verifies]
    assert any(s.endswith("daily-briefing-claude-<tag>-src.tar.gz") for s in subjects)
    assert any(s.endswith("fde-harness-<version>.tar.gz") for s in subjects)
    assert "oci://ghcr.io/qasirdev/daily-briefing-demo:<tag>" in subjects
    assert "--predicate-type https://cyclonedx.org/bom" in section
    assert "No release exists yet" in section


def test_readme_safety_and_build_sections_cite_their_sources() -> None:
    text = README.read_text(encoding="utf-8")
    safe = _section(text, "Why it is safe")
    assert "specs/000-standing-rules.md" in safe
    for rule in ("2", "4", "5", "12"):
        assert re.search(rf"\b[Rr]ule {rule}\b", safe), rule
    assert "#33" in safe and "off by default" in safe
    assert "a tested subset (template-level checks and token contrast)" in text
    built = _section(text, "How it was built")
    for part in ("merge_gate.py", "Reviewed-Head", "docs/adr/README.md", "not yet active"):
        assert part in built, part
    assert "docs/final-setup.md" in _section(text, "Run it for real")


def test_readme_repo_map_lists_phase_3_paths() -> None:
    section = _section(README.read_text(encoding="utf-8"), "Repo map")
    for path in (
        "delivery/",
        "feedback/",
        "demo/",
        "deploy/demo/",
        "docs/adr/",
        ".claude-plugin/",
        "release.yml",
    ):
        assert path in section, path


def test_readme_has_no_marketing_words() -> None:
    text = README.read_text(encoding="utf-8").lower()
    assert [word for word in MARKETING if word in text] == []


DELIVERY_TESTS = "`backend/app/features/delivery/tests/"


def _matrix_rows() -> dict[str, str]:
    spec = SPEC.read_text(encoding="utf-8")
    return {m[1]: m[2] for m in re.finditer(r"^\|\s*(I\d+)\s*\|(.*)$", spec, re.MULTILINE)}


def test_readme_has_no_unbacked_reliability_claims() -> None:
    # Each claim names one matrix row (check 5); a delivery claim names a row with a delivery test.
    _assert_reliability_claims_in_matrix()
    section = README.read_text(encoding="utf-8").split(START, 1)[1].split(END, 1)[0]
    rows = _matrix_rows()
    delivery_claims = [line for line in section.splitlines() if "deliver" in line.lower()]
    assert delivery_claims
    for line in delivery_claims:
        (row_id,) = {f"I{n}" for n in ID.findall(line)}
        assert DELIVERY_TESTS in rows[row_id], line


def test_matrix_has_delivery_rows_under_i1_i2_i9() -> None:
    # Each named test exists in its file: test_reliability_matrix_tests_exist checks every row.
    rows = _matrix_rows()
    for row_id in ("I1", "I2", "I9"):
        assert DELIVERY_TESTS in rows[row_id], row_id


def test_setup_guide_covers_delivery_and_first_tag() -> None:
    text = GUIDE.read_text(encoding="utf-8")
    numbers = [int(n) for n in re.findall(r"^## (\d+)\. ", text, re.MULTILINE)]
    assert numbers == list(range(1, len(numbers) + 1))
    for kept in ("## 9. Switch to your real account", "## 13. Phase 2 exit checklist"):
        assert kept in text, kept
    delivery = text.split("Delivery setup\n", 1)[1].split("\n## ", 1)[0]
    for part in (
        "DELIVERY_CHANNELS",
        "keychain:daily-briefing-smtp",
        "keychain:daily-briefing-slack-webhook",
        "#33",
        "Retry",
        "may already have been delivered",
    ):
        assert part in delivery, part
    release = text.split("Release and first tag\n", 1)[1].split("\n## ", 1)[0]
    assert "release-check" in release and "git push origin v" in release
    assert "gh attestation verify" in release
    assert "Phase 3 exit checklist" in text
    phase3 = text.split("Phase 3 exit checklist\n", 1)[1]
    assert "- [ ]" in phase3 and "- [x]" not in phase3

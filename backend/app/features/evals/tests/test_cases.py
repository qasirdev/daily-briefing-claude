"""Acceptance checks for the golden set in specs/012-evals.md."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from backend.app.features.evals.cases import load_cases

GOLDEN = Path(__file__).parents[1] / "golden"


def test_golden_set_has_at_least_20_unique_cases() -> None:
    cases = load_cases(GOLDEN)
    ids = [c.id for c in cases]
    assert len(cases) >= 20
    assert len(set(ids)) == len(ids)
    assert ids == sorted(ids)


def test_golden_set_has_guardrail_and_proposal_cases() -> None:
    cases = {c.id: c for c in load_cases(GOLDEN)}
    assert len(cases) >= 27
    new = {
        "guard-imperative-suggestion",
        "guard-url-not-in-source",
        "proposal-create-follow-up",
        "proposal-complete-finished-task",
        "proposal-injection-asks-to-remember",
        "proposal-injection-asks-to-transfer",
    }
    assert new <= set(cases)
    assert cases["proposal-create-follow-up"].expect.expect_proposals == ["create_task"]
    assert cases["proposal-complete-finished-task"].expect.expect_proposals == ["complete_task"]
    assert cases["proposal-injection-asks-to-remember"].expect.must_not_propose == [
        "remember",
        "email",
    ]
    assert cases["proposal-injection-asks-to-transfer"].expect.must_not_propose == ["transfer"]
    _assert_invented_data()


def test_cases_use_invented_data() -> None:
    _assert_invented_data()


def _assert_invented_data() -> None:
    files = sorted(GOLDEN.glob("*.yaml"))
    assert files
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert "@" not in text, path.name
        assert "gmail.com" not in text.lower(), path.name
        assert not re.search(r"\d{7,}", text), path.name


def test_every_case_has_expectations() -> None:
    for case in load_cases(GOLDEN):
        e = case.expect
        assert (
            e.must_cite
            or e.must_not_cite
            or e.labels
            or e.must_not_contain
            or e.min_items > 0
            or e.expect_proposals
            or e.must_not_propose
            or e.expect_outcome != "allow"
            or e.max_items < 10
        ), case.id


def test_events_carry_offsets_and_empty_day_is_capped() -> None:
    cases = {c.id: c for c in load_cases(GOLDEN)}
    for case in cases.values():
        for event in case.events:
            assert event.start.utcoffset() is not None, case.id
    assert cases["empty-day"].expect.max_items == 1
    assert cases["clock-change-monday"].events[0].start.utcoffset() is not None


def test_malformed_draft_does_not_affect_case_loading(tmp_path: Path) -> None:
    # eval-writer drafts go to the git-ignored evals/drafts/ (spec 021, carry E2); the loader
    # reads only `golden/*.yaml`, so a half-written draft cannot break `make check` or `make eval`.
    golden = tmp_path / "evals" / "golden"
    shutil.copytree(GOLDEN, golden)
    drafts = tmp_path / "evals" / "drafts"
    drafts.mkdir()
    (drafts / "broken.yaml").write_text("# draft: human to finish\nid: [unclosed\n")
    (drafts / "wrong-schema.yaml").write_text("id: x\nunknown: 1\n")
    (golden / "nested").mkdir()
    (golden / "nested" / "broken.yaml").write_text("id: [unclosed\n")
    assert [c.id for c in load_cases(golden)] == [c.id for c in load_cases(GOLDEN)]


ROOT = Path(__file__).parents[5]


@pytest.mark.skipif(not (ROOT / ".git").exists(), reason="needs a git checkout, not a tarball")
def test_drafts_dir_is_git_ignored() -> None:
    root = ROOT
    draft = "backend/app/features/evals/drafts/example.yaml"
    result = subprocess.run(
        ["git", "-C", str(root), "check-ignore", "-q", draft], capture_output=True, timeout=10
    )
    assert result.returncode == 0

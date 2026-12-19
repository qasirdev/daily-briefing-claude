"""Spec 016: the reliability matrix names real tests, and CI runs them with Postgres."""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).parents[3]
SPEC = ROOT / "specs" / "016-reliability.md"
CI = ROOT / ".github" / "workflows" / "ci.yml"
TEST_REF = re.compile(r"`([\w/.\-]+\.py)::(\w+)`")
ROW = re.compile(r"^\|\s*(I\d+)\s*\|")


def _rows() -> dict[str, str]:
    rows: dict[str, str] = {}
    for line in SPEC.read_text(encoding="utf-8").splitlines():
        match = ROW.match(line)
        if match:
            assert match.group(1) not in rows, f"duplicate row {match.group(1)}"
            rows[match.group(1)] = line
    return rows


def _check_row(criterion: str, line: str) -> None:
    refs = TEST_REF.findall(line)
    assert refs, f"{criterion} has no test"
    assert line.count("::") == len(refs), f"{criterion} has a malformed test reference"
    for path, name in refs:
        source = ROOT / path
        assert source.is_file(), f"{criterion}: {path} does not exist"
        pattern = rf"^\s*(async )?def {re.escape(name)}\("
        assert re.search(pattern, source.read_text(encoding="utf-8"), re.MULTILINE), (
            f"{criterion}: {path} has no test {name}"
        )


def test_malformed_matrix_row_fails() -> None:
    ref = "backend/app/tests/test_docs.py::test_readme_reliability_claims_are_in_matrix"
    good = f"| I1 | c | m | `{ref}` |"
    _check_row("I1", good)
    for bad in (
        good + " `backend/app/tests/test_docs.py::no_such_test`",
        good + " backend/app/tests/test_docs.py::test_x",
        "| I1 | c | m | no tests |",
    ):
        try:
            _check_row("I1", bad)
        except AssertionError:
            continue
        raise AssertionError(f"accepted a bad row: {bad}")


def test_reliability_matrix_tests_exist() -> None:
    rows = _rows()
    assert list(rows) == [f"I{n}" for n in range(1, 11)]
    for criterion, line in rows.items():
        _check_row(criterion, line)


def test_ci_runs_postgres_tests() -> None:
    workflow = yaml.safe_load(CI.read_text(encoding="utf-8"))
    job = workflow["jobs"]["check"]
    assert "postgres" in job["services"]
    assert job["env"]["TEST_DATABASE_URL"]
    assert any(step.get("run") == "make check" for step in job["steps"])


def test_ci_triggers_on_pull_request() -> None:
    workflow = yaml.safe_load(CI.read_text(encoding="utf-8"))
    triggers = workflow.get("on", workflow.get(True))  # PyYAML reads the bare `on` key as True
    assert "pull_request" in triggers
    assert not (triggers["pull_request"] or {}).get("paths")

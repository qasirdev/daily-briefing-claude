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


def test_reliability_matrix_tests_exist() -> None:
    rows = _rows()
    assert list(rows) == [f"I{n}" for n in range(1, 11)]
    for criterion, line in rows.items():
        refs = TEST_REF.findall(line)
        assert refs, f"{criterion} has no test"
        for path, name in refs:
            source = ROOT / path
            assert source.is_file(), f"{criterion}: {path} does not exist"
            pattern = rf"^\s*(async )?def {re.escape(name)}\("
            assert re.search(pattern, source.read_text(encoding="utf-8"), re.MULTILINE), (
                f"{criterion}: {path} has no test {name}"
            )


def test_ci_runs_postgres_tests() -> None:
    workflow = yaml.safe_load(CI.read_text(encoding="utf-8"))
    job = workflow["jobs"]["check"]
    assert "postgres" in job["services"]
    assert job["env"]["TEST_DATABASE_URL"]
    assert any(step.get("run") == "make check" for step in job["steps"])

import subprocess
import sys
from pathlib import Path

import pytest
from check_context_budget import find_violations
from scaffold import next_number, scaffold_feature

TEMPLATES = Path(__file__).parent.parent / "templates"
SCRIPT = Path(__file__).parent.parent / "scripts" / "scaffold.py"


def touch(directory: Path, *names: str) -> None:
    for name in names:
        (directory / name).write_text("")


def run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args], capture_output=True, text=True, timeout=30
    )


def test_next_number_empty(tmp_path: Path) -> None:
    assert next_number(tmp_path, 3) == "001"


def test_next_number_after_gap(tmp_path: Path) -> None:
    touch(tmp_path, "000-a.md", "007-b.md", "notes.md")
    assert next_number(tmp_path, 3) == "008"


def test_next_number_missing_dir(tmp_path: Path) -> None:
    assert next_number(tmp_path / "none", 4) == "0001"


def test_next_number_width_is_minimum(tmp_path: Path) -> None:
    touch(tmp_path, "999-a.md")
    assert next_number(tmp_path, 3) == "1000"


def test_next_number_counts_directories(tmp_path: Path) -> None:
    (tmp_path / "004-x").mkdir()
    assert next_number(tmp_path, 3) == "005"


def test_scaffold_creates_files(tmp_path: Path) -> None:
    paths = scaffold_feature(tmp_path, "schedule", TEMPLATES)
    feature = tmp_path / "backend/app/features/schedule"
    assert (feature / "CLAUDE.md").read_text() == "@AGENTS.md\n"
    assert len(paths) == 4
    assert all(p.is_file() for p in paths)
    assert (feature / "__init__.py").read_text() == ""
    assert (feature / "tests/__init__.py").read_text() == ""


@pytest.mark.parametrize("bad", ["Schedule", "1x", "a-b", "../x", "", "a\n"])
def test_scaffold_rejects_bad_names(tmp_path: Path, bad: str) -> None:
    with pytest.raises(ValueError):
        scaffold_feature(tmp_path, bad, TEMPLATES)
    assert list(tmp_path.iterdir()) == []


def test_scaffold_refuses_existing(tmp_path: Path) -> None:
    scaffold_feature(tmp_path, "a", TEMPLATES)
    with pytest.raises(ValueError):
        scaffold_feature(tmp_path, "a", TEMPLATES)


def test_scaffolded_feature_passes_budget(tmp_path: Path) -> None:
    scaffold_feature(tmp_path, "a", TEMPLATES)
    assert find_violations(tmp_path) == []


def test_cli_next_number(tmp_path: Path) -> None:
    touch(tmp_path, "002-x.md")
    result = run("next-number", str(tmp_path), "3")
    assert (result.returncode, result.stdout) == (0, "003\n")


def test_cli_feature(tmp_path: Path) -> None:
    result = run("feature", str(tmp_path), "digest")
    assert result.returncode == 0
    lines = result.stdout.splitlines()
    assert len(lines) == 4
    assert all(Path(line).is_file() for line in lines)


def test_cli_bad_name(tmp_path: Path) -> None:
    result = run("feature", str(tmp_path), "Bad")
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr.strip()

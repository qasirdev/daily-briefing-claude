import subprocess
import sys
from pathlib import Path

from check_context_budget import find_violations

SCRIPT = Path(__file__).parent.parent / "scripts" / "check_context_budget.py"


def write(path: Path, n: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x\n" * n)


def test_root_claude_md_at_limit_passes(tmp_path: Path) -> None:
    write(tmp_path / "CLAUDE.md", 80)
    assert find_violations(tmp_path) == []


def test_root_claude_md_over_limit(tmp_path: Path) -> None:
    write(tmp_path / "CLAUDE.md", 81)
    v = find_violations(tmp_path)
    assert [(x.lines, x.limit) for x in v] == [(81, 80)]


def test_root_agents_md_over_limit(tmp_path: Path) -> None:
    write(tmp_path / "AGENTS.md", 81)
    assert find_violations(tmp_path)[0].limit == 80


def test_nested_agents_md_over_limit(tmp_path: Path) -> None:
    write(tmp_path / "backend/app/features/x/AGENTS.md", 61)
    assert find_violations(tmp_path)[0].limit == 60


def test_nested_claude_md_must_import_sibling_agents(tmp_path: Path) -> None:
    write(tmp_path / "f/AGENTS.md", 3)
    (tmp_path / "f/CLAUDE.md").write_text("# notes\n")
    assert find_violations(tmp_path)[0].reason == "missing @AGENTS.md import"


def test_nested_claude_md_with_import_passes(tmp_path: Path) -> None:
    write(tmp_path / "f/AGENTS.md", 3)
    (tmp_path / "f/CLAUDE.md").write_text("@AGENTS.md\n")
    assert find_violations(tmp_path) == []


def test_nested_claude_md_over_limit(tmp_path: Path) -> None:
    (tmp_path / "f").mkdir()
    (tmp_path / "f/CLAUDE.md").write_text("x\n" * 6)
    assert find_violations(tmp_path)[0].limit == 5


def test_rules_file_over_limit(tmp_path: Path) -> None:
    write(tmp_path / ".claude/rules/python.md", 41)
    assert find_violations(tmp_path)[0].limit == 40


def test_vendor_dirs_ignored(tmp_path: Path) -> None:
    for d in ["node_modules/p", ".venv/p", ".git/p", "docs/assets/p"]:
        write(tmp_path / d / "AGENTS.md", 500)
    assert find_violations(tmp_path) == []


def test_no_trailing_newline_and_crlf_count_like_splitlines(tmp_path: Path) -> None:
    (tmp_path / "CLAUDE.md").write_bytes(b"a\r\n" * 79 + b"last")
    assert find_violations(tmp_path) == []


def test_cli_exit_codes(tmp_path: Path) -> None:
    ok = subprocess.run(
        [sys.executable, str(SCRIPT), str(tmp_path)], capture_output=True, text=True, timeout=30
    )
    assert ok.returncode == 0
    write(tmp_path / "CLAUDE.md", 81)
    bad = subprocess.run(
        [sys.executable, str(SCRIPT), str(tmp_path)], capture_output=True, text=True, timeout=30
    )
    assert bad.returncode == 1
    assert "81 lines > 80" in bad.stdout


def test_cli_missing_import_message(tmp_path: Path) -> None:
    (tmp_path / "f").mkdir()
    (tmp_path / "f/AGENTS.md").write_text("x\n")
    (tmp_path / "f/CLAUDE.md").write_text("x\n")
    bad = subprocess.run(
        [sys.executable, str(SCRIPT), str(tmp_path)], capture_output=True, text=True, timeout=30
    )
    assert bad.returncode == 1
    assert f"{tmp_path / 'f/CLAUDE.md'}: missing @AGENTS.md import" in bad.stdout
    assert "lines >" not in bad.stdout

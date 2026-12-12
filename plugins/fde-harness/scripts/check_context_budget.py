#!/usr/bin/env python3
"""Check that agent context files stay within their line budgets."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

SKIP_PARTS = {".git", "node_modules", ".venv"}
ROOT_LIMIT = 80
NESTED_AGENTS_LIMIT = 60
NESTED_CLAUDE_LIMIT = 5
RULES_LIMIT = 40
MISSING_IMPORT = "missing @AGENTS.md import"


@dataclass(frozen=True)
class Violation:
    path: Path
    lines: int
    limit: int
    reason: str


def _skipped(rel: Path) -> bool:
    return bool(SKIP_PARTS & set(rel.parts)) or rel.parts[:2] == ("docs", "assets")


def _candidates(root: Path) -> list[Path]:
    found = set(root.rglob("CLAUDE.md")) | set(root.rglob("AGENTS.md"))
    found |= set(root.rglob(".claude/rules/*.md"))
    return sorted(p for p in found if p.is_file() and not _skipped(p.relative_to(root)))


def find_violations(root: Path) -> list[Violation]:
    violations: list[Violation] = []
    for path in _candidates(root):
        rel = path.relative_to(root)
        text = path.read_text(encoding="utf-8", errors="replace")
        lines = len(text.splitlines())
        is_root = len(rel.parts) == 1
        if rel.parts[-2:-1] == ("rules",) and rel.parts[-3:-2] == (".claude",):
            limit, reason = RULES_LIMIT, "rules file"
        elif path.name == "AGENTS.md":
            limit = ROOT_LIMIT if is_root else NESTED_AGENTS_LIMIT
            reason = "root AGENTS.md" if is_root else "nested AGENTS.md"
        else:
            limit = ROOT_LIMIT if is_root else NESTED_CLAUDE_LIMIT
            reason = "root CLAUDE.md" if is_root else "nested CLAUDE.md"
        if lines > limit:
            violations.append(Violation(path, lines, limit, reason))
        elif (
            path.name == "CLAUDE.md"
            and not is_root
            and (path.parent / "AGENTS.md").exists()
            and "@AGENTS.md" not in text
        ):
            violations.append(Violation(path, lines, limit, MISSING_IMPORT))
    return sorted(violations, key=lambda v: v.path)


def main(argv: list[str]) -> int:
    root = Path(argv[1]) if len(argv) > 1 else Path.cwd()
    violations = find_violations(root)
    for v in violations:
        if v.reason == MISSING_IMPORT:
            print(f"{v.path}: {MISSING_IMPORT}")
            continue
        print(f"{v.path}: {v.lines} lines > {v.limit} ({v.reason})")
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

#!/usr/bin/env python3
"""Check that every `uses:` in GitHub workflows is pinned to a commit SHA."""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path

USES = re.compile(r"""^\s*(?:-\s+)?uses:\s*(?P<value>.*)$""")
SHA_REF = re.compile(r"@[0-9a-f]{40}$")
DOCKER_DIGEST = re.compile(r"^docker://\S+@sha256:[0-9a-f]{64}$")


@dataclass(frozen=True)
class Unpinned:
    file: Path
    line: int
    ref: str


def _extract_ref(value: str) -> str:
    value = value.split(" #", 1)[0].split("\t#", 1)[0].strip()
    if value[:1] in {'"', "'"} and value[-1:] == value[:1] and len(value) >= 2:
        value = value[1:-1]
    return value.strip()


def _is_pinned(ref: str) -> bool:
    if ref.startswith("./"):
        return True
    if ref.startswith("docker://"):
        return bool(DOCKER_DIGEST.match(ref))
    return bool(SHA_REF.search(ref))


def find_unpinned(workflows_dir: Path) -> list[Unpinned]:
    if not workflows_dir.is_dir():
        return []
    files = sorted(
        p for p in workflows_dir.iterdir() if p.is_file() and p.suffix in {".yml", ".yaml"}
    )
    found: list[Unpinned] = []
    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        for number, line in enumerate(text.splitlines(), start=1):
            match = USES.match(line)
            if not match:
                continue
            ref = _extract_ref(match.group("value"))
            if ref and not _is_pinned(ref):
                found.append(Unpinned(path, number, ref))
    return found


def main(argv: list[str]) -> int:
    directory = Path(argv[1]) if len(argv) > 1 else Path(".github/workflows")
    problems = find_unpinned(directory)
    for u in problems:
        print(f"{u.file}:{u.line}: {u.ref} is not pinned to a commit SHA")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

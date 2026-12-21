#!/usr/bin/env python3
"""Numbering and feature scaffolding for the fde-harness skills.

scaffold.py next-number DIR WIDTH   print the next NNN for files in DIR
scaffold.py feature ROOT NAME       create <features_dir>/NAME under ROOT

`features_dir` comes from ROOT/.claude/fde-harness.json (default `backend/app/features`).
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parent))

from hooklib import load_config  # noqa: E402

NUMBER_PREFIX = re.compile(r"^(\d+)-")
NAME_PATTERN = re.compile(r"[a-z][a-z0-9_]*")
DEFAULT_FEATURES_DIR = "backend/app/features"


def features_dir(root: Path) -> str:
    """`features_dir` from the repo config: a relative path inside ROOT, else ValueError."""
    value = load_config(root).get("features_dir", DEFAULT_FEATURES_DIR)
    if not isinstance(value, str):
        raise ValueError("features_dir in .claude/fde-harness.json must be a string")
    path = PurePosixPath(value)
    if not value.strip() or path.is_absolute() or ".." in path.parts or "\\" in value:
        raise ValueError(f"features_dir {value!r} must be a relative path inside the repo")
    return value


def next_number(directory: Path, width: int) -> str:
    """Highest `^\\d+-` prefix in `directory` plus one, zero-padded to at least `width`."""
    highest = 0
    if directory.is_dir():
        for entry in directory.iterdir():
            match = NUMBER_PREFIX.match(entry.name)
            if match:
                highest = max(highest, int(match.group(1)))
    return str(highest + 1).zfill(width)


def scaffold_feature(
    root: Path, name: str, templates: Path, features: str = DEFAULT_FEATURES_DIR
) -> list[Path]:
    """Create `features/name` under root with AGENTS.md, CLAUDE.md and empty package files."""
    if not NAME_PATTERN.fullmatch(name):
        raise ValueError(f"invalid feature name {name!r}: use lowercase letters, digits, _")
    feature = root / features / name
    if feature.exists():
        raise ValueError(f"feature already exists: {feature}")
    agents_text = (templates / "AGENTS.md").read_text()
    (feature / "tests").mkdir(parents=True)
    contents = {
        feature / "__init__.py": "",
        feature / "AGENTS.md": agents_text,
        feature / "CLAUDE.md": "@AGENTS.md\n",
        feature / "tests" / "__init__.py": "",
    }
    for path, text in contents.items():
        path.write_text(text)
    return list(contents)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    number = sub.add_parser("next-number")
    number.add_argument("directory", type=Path)
    number.add_argument("width", type=int)
    feature = sub.add_parser("feature")
    feature.add_argument("root", type=Path)
    feature.add_argument("name")
    args = parser.parse_args(argv)
    if args.command == "next-number":
        print(next_number(args.directory, args.width))
        return 0
    templates = Path(__file__).resolve().parent.parent / "templates"
    try:
        created = scaffold_feature(args.root, args.name, templates, features_dir(args.root))
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    for path in created:
        print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())

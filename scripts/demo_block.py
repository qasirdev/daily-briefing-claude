#!/usr/bin/env python3
"""Print the commands of the README demo block: the single source for the CI `stranger` job.

The block lies between `<!-- demo:start -->` and `<!-- demo:end -->`. Only lines inside a
```bash fence there are commands; prose around the fence is for the reader. Standard library
only. Usage: `python3 scripts/demo_block.py [README.md]`.
"""

from __future__ import annotations

import sys
from pathlib import Path

START = "<!-- demo:start -->"
END = "<!-- demo:end -->"


class DemoBlockError(ValueError):
    """The README has no usable demo block."""


def extract(markdown: str) -> list[str]:
    """The non-empty command lines inside ```bash fences between the demo markers."""
    if markdown.count(START) != 1 or markdown.count(END) != 1:
        raise DemoBlockError("README needs exactly one demo:start and one demo:end marker")
    block = markdown.split(START, 1)[1]
    if END not in block:
        raise DemoBlockError("demo:end comes before demo:start")
    block = block.split(END, 1)[0]
    commands: list[str] = []
    fence: str | None = None
    for line in block.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            fence = None if fence is not None else stripped[3:].strip()
            continue
        if fence == "bash" and stripped and not stripped.startswith("#"):
            commands.append(stripped)
    if fence is not None:
        raise DemoBlockError("unclosed code fence in the demo block")
    if not commands:
        raise DemoBlockError("the demo block has no bash commands")
    return commands


def main(argv: list[str]) -> int:
    path = Path(argv[1]) if len(argv) > 1 else Path("README.md")
    try:
        commands = extract(path.read_text(encoding="utf-8"))
    except (OSError, DemoBlockError) as error:
        print(f"demo_block: {error}", file=sys.stderr)
        return 1
    print("\n".join(commands))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

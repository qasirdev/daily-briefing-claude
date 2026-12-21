"""Architecture decision records: structure, index and links (plan task 7)."""

import re
from pathlib import Path

ROOT = Path(__file__).parents[3]
ADR_DIR = ROOT / "docs" / "adr"
INDEX = ADR_DIR / "README.md"
NAME = re.compile(r"^(\d{4})-[a-z0-9]+(?:-[a-z0-9]+)*\.md$")
TITLE = re.compile(r"^# (\d{4})\. (\S.*)$")
DATE = re.compile(r"^Date: (\d{4})-(\d{2})-(\d{2})$")
STATUS = re.compile(r"^(Proposed|Accepted|Superseded by \d{4})$")
SECTIONS = ("Status", "Context", "Decision", "Consequences")
LINK = re.compile(r"(?<!!)\[[^\]]*\]\(\s*<?([^)\s>]+)>?(?:\s+[\"'][^)]*[\"'])?\s*\)")
REF_DEF = re.compile(r"^\s{0,3}\[[^\]]+\]:\s*<?(\S+?)>?(?:\s+.*)?$", re.MULTILINE)
ROW = re.compile(
    r"^\|\s*(\d{4})\s*\|\s*\[([^\]]+)\]\(([^)]+)\)\s*\|\s*([^|]+?)\s*\|"
    r"\s*(\d{4}-\d{2}-\d{2})\s*\|$"
)


def _adrs() -> list[Path]:
    return sorted(p for p in ADR_DIR.glob("*.md") if p.name != "README.md")


def _section(text: str, name: str) -> str:
    parts = re.split(r"^## ", text, flags=re.MULTILINE)
    for part in parts[1:]:
        head, _, body = part.partition("\n")
        if head.strip() == name:
            return body.strip()
    return ""


def test_adrs_have_required_sections_and_date() -> None:
    files = _adrs()
    assert [NAME.match(p.name) is not None for p in files] == [True] * len(files)
    numbers = [int(p.name[:4]) for p in files]
    assert numbers == list(range(1, len(files) + 1)), "numbering starts at 0001 with no gaps"
    assert len(files) >= 9
    for path in files:
        lines = path.read_text(encoding="utf-8").splitlines()
        title = TITLE.match(lines[0])
        assert title and title.group(1) == path.name[:4], f"{path.name}: title"
        assert DATE.match(lines[2]), f"{path.name}: Date line must sit under the title"
        month, day = int(lines[2][11:13]), int(lines[2][14:16])
        assert 1 <= month <= 12 and 1 <= day <= 31, f"{path.name}: date"
        text = path.read_text(encoding="utf-8")
        for name in SECTIONS:
            assert re.search(rf"^## {name}$", text, re.MULTILINE), f"{path.name}: ## {name}"
            assert _section(text, name), f"{path.name}: ## {name} is empty"
        assert STATUS.match(_section(text, "Status").splitlines()[0]), f"{path.name}: status"
        assert len(lines) <= 80, f"{path.name}: {len(lines)} lines"


def test_adr_index_lists_every_adr_in_order() -> None:
    rows = [m for line in INDEX.read_text(encoding="utf-8").splitlines() if (m := ROW.match(line))]
    files = _adrs()
    assert [m.group(1) for m in rows] == [p.name[:4] for p in files]
    for match, path in zip(rows, files, strict=True):
        text = path.read_text(encoding="utf-8")
        title = TITLE.match(text.splitlines()[0])
        assert title
        assert match.group(2) == title.group(2), f"{path.name}: index title"
        assert match.group(3) == path.name, f"{path.name}: index link"
        status = _section(text, "Status").splitlines()[0]
        assert match.group(4) == status, f"{path.name}: index status"
        assert match.group(5) == text.splitlines()[2].removeprefix("Date: "), f"{path.name}: date"
    assert "/fde-harness:adr" in INDEX.read_text(encoding="utf-8")


def _targets(text: str) -> list[str]:
    return LINK.findall(text) + REF_DEF.findall(text)


def test_link_extraction_covers_titles_and_reference_definitions() -> None:
    text = '[a](x.md "t") [b](<y.md> \'u\') [c](z.md)\n[ref]: w.md "t"\n![i](img.png)'
    assert _targets(text) == ["x.md", "y.md", "z.md", "w.md"]


def test_adr_links_resolve() -> None:
    checked = 0
    for path in [INDEX, *_adrs()]:
        for target in _targets(path.read_text(encoding="utf-8")):
            if re.match(r"^[a-z][a-z0-9+.-]*:", target) or target.startswith("#"):
                continue
            resolved = (path.parent / target.split("#", 1)[0]).resolve()
            assert resolved.is_file(), f"{path.name}: broken link {target}"
            checked += 1
    assert checked >= 9

"""Read the user's preferences file (spec 015). Read only; this module never writes."""

import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

MAX_BYTES = 4096
PREFERENCES_FILE = "preferences.md"
MARKER_RE = re.compile(r"\s*<!-- k:[0-9a-f]{12} -->$")
# `<!-- k:` + 12 hex digits + ` -->`. The marker is searched only in a line's last
# characters, so the leading `\s*` can never scan a long run of blanks (linear time).
_MARKER_LEN = len("<!-- k:") + 12 + len(" -->")

MemoryStatus = Literal["ok", "absent", "unavailable"]


@dataclass(frozen=True)
class MemoryRead:
    text: str
    status: MemoryStatus
    truncated: bool = False


def _keep(char: str) -> bool:
    return char in "\n\t" or unicodedata.category(char) != "Cc"


def _strip_marker(line: str) -> str:
    tail = line.rstrip()
    if len(tail) >= _MARKER_LEN and MARKER_RE.search(tail[-_MARKER_LEN:]):
        return tail[:-_MARKER_LEN].rstrip()
    return line


def clean_text(text: str) -> str:
    """Drop control characters (not newline or tab), then the end-of-line markers."""
    kept = "".join(c for c in text if _keep(c))
    return "\n".join(_strip_marker(line) for line in kept.split("\n"))


def _cut_at_line(data: bytes) -> bytes:
    """`data` is MAX_BYTES + 1 bytes: keep whole lines within the first MAX_BYTES."""
    if data[MAX_BYTES] == 0x0A:
        return data[:MAX_BYTES]
    # A newline byte never sits inside a UTF-8 character, so the cut is safe.
    return data[: max(data.rfind(b"\n", 0, MAX_BYTES), 0)]


class MemoryFile:
    def __init__(self, directory: Path) -> None:
        self._path = directory / PREFERENCES_FILE

    def read(self) -> MemoryRead:
        try:
            with self._path.open("rb") as handle:
                data = handle.read(MAX_BYTES + 1)
        except FileNotFoundError:
            return MemoryRead("", "absent")
        except OSError:
            return MemoryRead("", "unavailable")
        truncated = len(data) > MAX_BYTES
        if truncated:
            data = _cut_at_line(data)
        try:
            text = clean_text(data.decode("utf-8"))
        except UnicodeDecodeError:
            return MemoryRead("", "unavailable")
        return MemoryRead(text if text.strip() else "", "ok", truncated)

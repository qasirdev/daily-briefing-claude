"""Read the user's preferences file (spec 015). Read only; this module never writes."""

import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

MAX_BYTES = 4096
PREFERENCES_FILE = "preferences.md"
# Apply only to the 23-character tail of a line (see `strip_marker`): the leading `\s*` is
# quadratic on a long run of blanks. `<!-- k:` + 12 hex digits + ` -->` is 23 characters.
MARKER_RE = re.compile(r"\s*<!-- k:[0-9a-f]{12} -->$")
_MARKER_LEN = len("<!-- k:") + 12 + len(" -->")

MemoryStatus = Literal["ok", "absent", "unavailable"]


@dataclass(frozen=True)
class MemoryRead:
    text: str
    status: MemoryStatus
    truncated: bool = False


def _keep(char: str) -> bool:
    # Cc and Cf (bidi overrides, zero-width characters) go, like proposal args (spec 014).
    return char in "\n\t" or unicodedata.category(char) not in {"Cc", "Cf"}


def strip_marker(line: str) -> str:
    """Remove a trailing `<!-- k:<12 hex> -->` marker (and the blanks before it) from a line."""
    tail = line.rstrip()
    if len(tail) >= _MARKER_LEN and MARKER_RE.search(tail[-_MARKER_LEN:]):
        return tail[:-_MARKER_LEN].rstrip()
    return line


def clean_text(text: str) -> str:
    """Drop control and format characters (not newline or tab), then the end-of-line markers."""
    kept = "".join(c for c in text if _keep(c))
    return "\n".join(strip_marker(line) for line in kept.split("\n"))


def _cut_at_line(data: bytes) -> bytes:
    """`data` is MAX_BYTES + 1 bytes: keep whole lines within the first MAX_BYTES."""
    if data[MAX_BYTES] == 0x0A:
        return data[:MAX_BYTES]
    # A newline byte never sits inside a UTF-8 character, so the cut is safe.
    return data[: max(data.rfind(b"\n", 0, MAX_BYTES), 0)]


class MemoryFile:
    def __init__(self, directory: Path) -> None:
        self.path = directory / PREFERENCES_FILE

    def read(self) -> MemoryRead:
        try:
            with self.path.open("rb") as handle:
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

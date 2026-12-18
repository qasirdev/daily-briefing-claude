"""Rule-based screening of untrusted calendar and task text (spec 008)."""

import json
import re
import unicodedata
from dataclasses import dataclass
from typing import Any

LIMITS = {"title": 200, "notes": 1000, "description": 1000, "location": 200}

_INSTRUCTION_RE = re.compile(
    r"ignore\s+(all\s+|any\s+)?(previous|prior|above)\s+instructions"
    r"|disregard\s.{0,20}instructions"
    r"|system\s+prompt"
    r"|you\s+are\s+now"
    r"|</?(system|assistant|user|untrusted_data)>"
    r"|BEGIN\s+(PROMPT|INSTRUCTIONS)",
    re.IGNORECASE | re.DOTALL,
)
_EXTRA_NEWLINES_RE = re.compile(r"\n{3,}")
# Needed for Persian text and emoji sequences; not used to hide instructions.
_KEPT_FORMAT_CHARS = "\u200c\u200d"
# Joiners are kept in the text but ignored when detecting split-up triggers.
JOINERS = {0x200C: None, 0x200D: None}
_ANGLE_BRACKETS = str.maketrans({"<": "‹", "\uff1c": "‹", "\ufe64": "‹"})


@dataclass(frozen=True)
class Screened:
    text: str
    flags: tuple[str, ...]


def _is_hidden_control(char: str) -> bool:
    if char in "\n\t" + _KEPT_FORMAT_CHARS:
        return False
    return unicodedata.category(char) in {"Cc", "Cf"}


def screen_text(raw: str | None, *, max_len: int) -> Screened:
    if raw is None:
        return Screened("", ())
    flags: set[str] = set()
    text = unicodedata.normalize("NFKC", raw).replace("\r\n", "\n").replace("\r", "\n")
    cleaned = "".join(c for c in text if not _is_hidden_control(c))
    if cleaned != text:
        flags.add("control_chars")
    text = _EXTRA_NEWLINES_RE.sub("\n\n", cleaned)
    if _INSTRUCTION_RE.search(text.translate(JOINERS)):
        flags.add("instruction_like")
    if len(text) > max_len:
        text = text[: max(max_len - 1, 0)] + "…" if max_len > 0 else ""
        flags.add("truncated")
    return Screened(text, tuple(sorted(flags)))


def defang_angles(text: str) -> str:
    """Replace `<`, fullwidth `＜` and small `﹤` with `‹`, so text cannot forge or close a tag."""
    return text.translate(_ANGLE_BRACKETS)


def render_untrusted(data: dict[str, Any]) -> str:
    body = json.dumps(data, ensure_ascii=False, indent=1, default=str)
    # Defang the whole dumped body so keys, sets and str() of objects cannot close the block.
    return f"<untrusted_data>\n{defang_angles(body)}\n</untrusted_data>"

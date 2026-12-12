"""Rule-based screening of untrusted calendar and task text (spec 008)."""

import json
import re
import unicodedata
from dataclasses import dataclass
from typing import Any

LIMITS = {"title": 200, "notes": 1000, "description": 1000, "location": 200}

_INSTRUCTION_RE = re.compile(
    r"ignore (all |any )?(previous|prior|above) instructions"
    r"|disregard .{0,20}instructions"
    r"|system prompt"
    r"|you are now"
    r"|</?(system|assistant|user|untrusted_data)>"
    r"|BEGIN (PROMPT|INSTRUCTIONS)",
    re.IGNORECASE,
)
_EXTRA_NEWLINES_RE = re.compile(r"\n{3,}")


@dataclass(frozen=True)
class Screened:
    text: str
    flags: tuple[str, ...]


def _is_hidden_control(char: str) -> bool:
    if char in "\n\t":
        return False
    return unicodedata.category(char) in {"Cc", "Cf"}


def screen_text(raw: str | None, *, max_len: int) -> Screened:
    if raw is None:
        return Screened("", ())
    flags: set[str] = set()
    text = unicodedata.normalize("NFKC", raw)
    cleaned = "".join(c for c in text if not _is_hidden_control(c))
    if cleaned != text:
        flags.add("control_chars")
    text = _EXTRA_NEWLINES_RE.sub("\n\n", cleaned)
    if _INSTRUCTION_RE.search(text):
        flags.add("instruction_like")
    if len(text) > max_len:
        text = text[: max(max_len - 1, 0)] + "…" if max_len > 0 else ""
        flags.add("truncated")
    return Screened(text, tuple(sorted(flags)))


def _defang(value: Any) -> Any:
    if isinstance(value, str):
        return value.replace("<", "‹")
    if isinstance(value, dict):
        return {key: _defang(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_defang(item) for item in value]
    return value


def render_untrusted(data: dict[str, Any]) -> str:
    body = json.dumps(_defang(data), ensure_ascii=False, indent=1, default=str)
    return f"<untrusted_data>\n{body}\n</untrusted_data>"

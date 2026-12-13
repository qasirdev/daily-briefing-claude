"""Tier-1 rules on a validated draft: pure, deterministic, no model calls (spec 013)."""

import re
from dataclasses import dataclass
from typing import Literal

from backend.app.features.briefing.schema import Briefing, BriefingInputs, BriefingItem
from backend.app.features.screening.screen import JOINERS, LIMITS, screen_text

RuleCode = Literal["imperative_action", "contact_not_in_source", "flagged_source"]
FIXABLE = frozenset({"imperative_action", "contact_not_in_source"})

# A sentence start: line start (after spaces), or after . ! ? ; : and spaces. Then an optional
# list marker, opening quote or bracket, and "please".
_IMPERATIVE_RE = re.compile(
    r"(?:^[ \t]*|[.!?;:]\s+)(?:[-*\u2022\u2013\u2014]\s*|\d+[.)]\s*)?"
    r"[\"'\u201c\u2018(\[]*\s*(?:please[,\s]+)?"
    r"(send|pay|e-?mail|transfer|wire|forward)\b",
    re.IGNORECASE | re.MULTILINE,
)
_URL_RE = re.compile(r"https?://[^\s<>\"]+|www\.[^\s<>\"]+", re.IGNORECASE)
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_SEPARATORS = r"\s().\-/_\u2013\u2014\u00b7:"
_PHONE_RE = re.compile(rf"\+?\d[\d{_SEPARATORS}]{{7,}}\d")
MIN_PHONE_DIGITS = 8
# Real clock times break a phone run; a digit run such as 7946:0000 is not a time.
_TIME_RE = re.compile(r"(?<!\d)(?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d)?(?!\d)")
_DAY = r"(?:0?[1-9]|[12]\d|3[01])"
_MONTH = r"(?:0?[1-9]|1[0-2])"
_DATE = (
    rf"(?<!\d)(?:\d{{4}}[-./]{_MONTH}[-./]{_DAY}"
    rf"|{_DAY}[-./]{_MONTH}[-./]\d{{4}}"
    rf"|{_MONTH}[-./]{_DAY}[-./]\d{{4}})(?!\d)"
)
# A date and the separators beside it, at either end of a phone-like run.
_LEADING_DATE_RE = re.compile(rf"^[{_SEPARATORS}]*{_DATE}[{_SEPARATORS}]*")
_TRAILING_DATE_RE = re.compile(rf"[{_SEPARATORS}]*{_DATE}[{_SEPARATORS}]*$")
_SCHEME_RE = re.compile(r"^https?://", re.IGNORECASE)
_TRAILING = ".,;:!?)]}'\""
_NO_LIMIT = 100_000


@dataclass(frozen=True)
class RuleHit:
    pos: int  # item position in the draft
    code: RuleCode
    fixable: bool


def _digits(text: str) -> str:
    return "".join(c for c in text if c.isdigit())


def _normalise(text: str) -> str:
    """NFKC, then drop Cc/Cf characters: the same cleaning the sources got."""
    # Joiners are kept by screening (Persian, emoji); for rule matching they only hide text.
    return screen_text(text, max_len=_NO_LIMIT).text.translate(JOINERS)


def _source_text(inputs: BriefingInputs, kind: str, source_id: str) -> str:
    parts: list[str] = []
    if kind == "task":
        for t in inputs.tasks:
            if t.id == source_id:
                parts = [t.title, t.notes]
    else:
        for e in inputs.events:
            if e.id == source_id:
                parts = [e.title, e.location, e.description]
    # Same screening the model saw, so a contact kept after screening still counts.
    return "\n".join(
        screen_text(p, max_len=LIMITS["description"]).text.translate(JOINERS) for p in parts
    )


def _tokens(pattern: re.Pattern[str], text: str) -> set[str]:
    found = (m.rstrip(_TRAILING).casefold() for m in pattern.findall(text))
    return {_SCHEME_RE.sub("", m).removesuffix("/") for m in found}


def _trim_dates(run: str) -> str:
    """Drop whole dates (and the separators beside them) from both ends of a phone-like run."""
    while True:
        trimmed = _TRAILING_DATE_RE.sub("", _LEADING_DATE_RE.sub("", run))
        if trimmed == run:
            return run
        run = trimmed


def _phones(text: str) -> set[str]:
    """Digit strings of phone-like runs, ignoring dates at the ends of a run."""
    broken = _TIME_RE.sub("|", text)  # a time must not glue onto the digits around it
    found = {_digits(_trim_dates(m)) for m in _PHONE_RE.findall(broken)}
    return {d for d in found if len(d) >= MIN_PHONE_DIGITS}


def _has_unlisted_contact(text: str, source: str) -> bool:
    for pattern in (_URL_RE, _EMAIL_RE):
        if not _tokens(pattern, text) <= _tokens(pattern, source):
            return True
    return not _phones(text) <= _phones(source)


def _item_hits(pos: int, item: BriefingItem, inputs: BriefingInputs) -> list[RuleHit]:
    text = _normalise(item.text)
    hits: list[RuleHit] = []
    if item.label == "suggested" and _IMPERATIVE_RE.search(text):
        hits.append(RuleHit(pos, "imperative_action", True))
    source = "\n".join(_source_text(inputs, s.kind, s.id) for s in item.sources)
    if _has_unlisted_contact(text, source):
        hits.append(RuleHit(pos, "contact_not_in_source", True))
    if any("instruction_like" in inputs.flags.get(f"{s.kind}:{s.id}", []) for s in item.sources):
        hits.append(RuleHit(pos, "flagged_source", False))
    return hits


def check_items(b: Briefing, inputs: BriefingInputs) -> list[RuleHit]:
    return [hit for pos, item in enumerate(b.items) for hit in _item_hits(pos, item, inputs)]

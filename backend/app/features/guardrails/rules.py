"""Tier-1 rules on a validated draft: pure, deterministic, no model calls (spec 013)."""

import re
from dataclasses import dataclass
from typing import Literal

from backend.app.features.briefing.schema import Briefing, BriefingInputs, BriefingItem
from backend.app.features.screening.screen import LIMITS, screen_text

RuleCode = Literal["imperative_action", "contact_not_in_source", "flagged_source"]
FIXABLE = frozenset({"imperative_action", "contact_not_in_source"})

_IMPERATIVE_RE = re.compile(
    r"(?:^|[.!?;:]\s+)(?:please\s+)?(send|pay|e-?mail|transfer|wire|forward)\b", re.IGNORECASE
)
_URL_RE = re.compile(r"https?://[^\s<>\"]+|www\.[^\s<>\"]+")
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE_RE = re.compile(r"\+?\d[\d\s().-]{7,}\d")
_ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_TRAILING = ".,;:!?)]}'\""


@dataclass(frozen=True)
class RuleHit:
    pos: int  # item position in the draft
    code: RuleCode
    fixable: bool


def _digits(text: str) -> str:
    return "".join(c for c in text if c.isdigit())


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
    return "\n".join(screen_text(p, max_len=LIMITS["description"]).text for p in parts)


def _has_unlisted_contact(text: str, source: str) -> bool:
    folded = source.casefold()
    source_digits = {_digits(m) for m in _PHONE_RE.findall(source)}
    for pattern in (_URL_RE, _EMAIL_RE):
        for match in pattern.findall(text):
            if match.rstrip(_TRAILING).casefold() not in folded:
                return True
    for phone in _PHONE_RE.findall(text):
        if _ISO_DATE_RE.fullmatch(phone.strip()):
            continue
        if _digits(phone) not in source_digits:
            return True
    return False


def _item_hits(pos: int, item: BriefingItem, inputs: BriefingInputs) -> list[RuleHit]:
    hits: list[RuleHit] = []
    if item.label == "suggested" and _IMPERATIVE_RE.search(item.text):
        hits.append(RuleHit(pos, "imperative_action", True))
    source = "\n".join(_source_text(inputs, s.kind, s.id) for s in item.sources)
    if _has_unlisted_contact(item.text, source):
        hits.append(RuleHit(pos, "contact_not_in_source", True))
    if any("instruction_like" in inputs.flags.get(f"{s.kind}:{s.id}", []) for s in item.sources):
        hits.append(RuleHit(pos, "flagged_source", False))
    return hits


def check_items(b: Briefing, inputs: BriefingInputs) -> list[RuleHit]:
    return [hit for pos, item in enumerate(b.items) for hit in _item_hits(pos, item, inputs)]

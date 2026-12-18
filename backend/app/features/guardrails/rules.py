"""Tier-1 rules on a validated draft: pure, deterministic, no model calls (spec 013)."""

import re
import unicodedata
from dataclasses import dataclass
from typing import Literal

from backend.app.features.briefing.schema import (
    Briefing,
    BriefingInputs,
    BriefingItem,
    Proposal,
)
from backend.app.features.screening.screen import JOINERS, LIMITS, screen_text

RuleCode = Literal["imperative_action", "contact_not_in_source", "flagged_source"]
FIXABLE = frozenset({"imperative_action", "contact_not_in_source"})

# A sentence start: line start (after spaces), or after . ! ? ; : and spaces. Then an optional
# list marker, opening quote or bracket, and "please".
_IMPERATIVE_RE = re.compile(
    r"(?:^[ \t]*+|[.!?;:]\s++)(?:[-*\u2022\u2013\u2014]\s*+|\d+[.)]\s*+)?"
    r"[\"'\u201c\u2018(\[]*+\s*+(?:please[,\s]++)?"
    r"(send|pay|e-?mail|transfer|wire|forward)\b",
    re.IGNORECASE | re.MULTILINE,
)
_URL_RE = re.compile(r"https?://[^\s<>\"]+|www\.[^\s<>\"]+", re.IGNORECASE)
_EMAIL_RE = re.compile(r"[\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63})+")
_SEPARATORS = r"\s().\-/_\u2010-\u2014\u2212\u00b7:"
_PHONE_RE = re.compile(rf"\+?\d[\d{_SEPARATORS}]{{7,}}\d")
MIN_PHONE_DIGITS = 8
# A run that starts with a date or time and then holds fewer real digits than this (a date plus
# a small count) is not a phone, unless it starts with `+`.
MIN_RESIDUE_DIGITS = 3
_TIME = r"(?<!\d)(?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d{1,3})?)?(?!\d)"
_DAY = r"(?:0?[1-9]|[12]\d|3[01])"
_MONTH = r"(?:0?[1-9]|1[0-2])"
_DATE = (
    rf"(?<!\d)(?:\d{{4}}[-./]{_MONTH}[-./]{_DAY}"
    rf"|{_DAY}[-./]{_MONTH}[-./]\d{{4}}"
    rf"|{_MONTH}[-./]{_DAY}[-./]\d{{4}})(?!\d)"
)
# Tokens are atomic and the separator runs possessive, so no pattern here can backtrack
# exponentially on attacker-controlled text.
_TOKEN = rf"(?>{_DATE}|{_TIME})"
_TOKEN_RE = re.compile(_TOKEN)
# A year range (dash or slash between the years), possibly with a label digit such as `Q4`.
_YEAR_RANGE_RE = re.compile(
    rf"(?:\d[{_SEPARATORS}]+)?(?:19|20)\d\d\s*[-/\u2010-\u2014\u2212]\s*(?:19|20)\d\d"
)
# A date or time and the separators beside it, at the start of a phone-like run.
_LEADING_TOKEN_RE = re.compile(rf"^[{_SEPARATORS}]*+{_TOKEN}[{_SEPARATORS}]*+")
_SEP_CHARS = frozenset("().-/_\u2010\u2011\u2012\u2013\u2014\u2212\u00b7:")


def _is_sep(c: str) -> bool:
    return c.isspace() or c in _SEP_CHARS


_SCHEME_RE = re.compile(r"^https?://", re.IGNORECASE)
_TRAILING = ".,;:!?)]}'\""
_NO_LIMIT = 100_000
MAX_SOURCE_CHARS = 20_000  # per cited source, for contact matching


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


def _only_tokens(run: str) -> bool:
    """True when the run is nothing but dates, times and separators (linear time)."""
    return not any(c.isdigit() for c in _TOKEN_RE.sub("", run))


def _trim_tokens(run: str) -> str:
    """Drop dates and times (and the separators beside them) from both ends of a run.

    Two linear passes: one walks tokens from the start, one lists the tokens of what is left
    and peels those that end at the end. Nothing is rescanned.
    """
    pos = 0
    while True:
        start = pos
        while start < len(run) and _is_sep(run[start]):
            start += 1
        m = _TOKEN_RE.match(run, start)
        if m is None:
            break
        pos = m.end()
    if pos:
        while pos < len(run) and _is_sep(run[pos]):
            pos += 1
    rest = run[pos:]
    ends = {m.end(): m.start() for m in _TOKEN_RE.finditer(rest)}
    end = len(rest)
    while True:
        cut = end
        while cut > 0 and _is_sep(rest[cut - 1]):
            cut -= 1
        if cut not in ends:
            break
        end = ends[cut]
        while end > 0 and _is_sep(rest[end - 1]):
            end -= 1
    return rest[:end]


def _phone_runs(text: str, *, min_residue: int) -> list[set[str]]:
    """One set of digit strings per phone-like run in `text`.

    Removing date or time digits at the ends of a run may only help it match a source phone
    (an extra variant); it never makes a run vanish. Runs made only of dates, times or a
    year range are skipped.
    """
    runs: list[set[str]] = []
    for run in _PHONE_RE.findall(text):
        if _only_tokens(run) or _YEAR_RANGE_RE.fullmatch(run.strip()):
            continue
        full = _digits(run)
        if len(full) < MIN_PHONE_DIGITS:
            continue
        core = _digits(_trim_tokens(run))
        if len(core) < min_residue and "+" not in run and _LEADING_TOKEN_RE.match(run):
            continue
        runs.append({v for v in (full, core) if len(v) >= MIN_PHONE_DIGITS})
    return runs


def _has_unlisted_contact(text: str, source: str) -> bool:
    for pattern in (_URL_RE, _EMAIL_RE):
        if not _tokens(pattern, text) <= _tokens(pattern, source):
            return True
    accepted = set().union(*_phone_runs(source, min_residue=0))
    return any(
        variants.isdisjoint(accepted)
        for variants in _phone_runs(text, min_residue=MIN_RESIDUE_DIGITS)
    )


def _item_hits(pos: int, item: BriefingItem, inputs: BriefingInputs) -> list[RuleHit]:
    text = _normalise(item.text)
    hits: list[RuleHit] = []
    if item.label == "suggested" and _IMPERATIVE_RE.search(text):
        hits.append(RuleHit(pos, "imperative_action", True))
    cited = list(dict.fromkeys((s.kind, s.id) for s in item.sources))
    source = "\n".join(_source_text(inputs, k, i)[:MAX_SOURCE_CHARS] for k, i in cited)
    if _has_unlisted_contact(text, source):
        hits.append(RuleHit(pos, "contact_not_in_source", True))
    if any("instruction_like" in inputs.flags.get(f"{s.kind}:{s.id}", []) for s in item.sources):
        hits.append(RuleHit(pos, "flagged_source", False))
    return hits


def check_items(b: Briefing, inputs: BriefingInputs) -> list[RuleHit]:
    return [hit for pos, item in enumerate(b.items) for hit in _item_hits(pos, item, inputs)]


ProposalDropCode = Literal["flagged_source", "instruction_like", "copied_from_flagged"]
MIN_COPY_CHARS = 12


@dataclass(frozen=True)
class ProposalDrop:
    pos: int  # original position in the model's reply, never renumbered after drops
    code: ProposalDropCode


def _args_texts(p: Proposal) -> list[str]:
    """The free-text args of a proposal (ids and dates are not text)."""
    args = p.args
    values = [getattr(args, name, None) for name in ("title", "notes", "line")]
    return [v for v in values if isinstance(v, str) and v]


_BLANKS = dict.fromkeys(map(ord, "\u3164\u2800\u115f\u1160\uffa0"), " ")
_COPY_WORDS = 5


def _words(text: str) -> list[str]:
    """Words for copy matching: NFKC, casefold, no joiners, punctuation and symbols as spaces."""
    folded = unicodedata.normalize("NFKC", text).casefold().translate(JOINERS).translate(_BLANKS)
    kept = (
        " "
        if unicodedata.category(c)[0] in "PSZC" or c.isspace()
        else ("" if unicodedata.category(c) == "Mn" else c)
        for c in folded
    )
    return "".join(kept).split()


def _ngrams(words: list[str]) -> set[tuple[str, ...]]:
    return {tuple(words[i : i + _COPY_WORDS]) for i in range(len(words) - _COPY_WORDS + 1)}


@dataclass(frozen=True)
class _Flagged:
    joined: list[str]
    packed: list[str]  # the same text with no spaces: words glued by a removed control char
    grams: set[tuple[str, ...]]


def _flagged_texts(inputs: BriefingInputs) -> _Flagged:
    joined: list[str] = []
    packed: list[str] = []
    grams: set[tuple[str, ...]] = set()
    for key, flags in inputs.flags.items():
        kind, _, source_id = key.partition(":")
        if "instruction_like" in flags and kind in ("task", "event"):
            words = _words(_source_text(inputs, kind, source_id))
            joined.append(" ".join(words))
            packed.append("".join(words))
            grams |= _ngrams(words)
    return _Flagged(joined, packed, grams)


def _proposal_drop(
    pos: int, p: Proposal, inputs: BriefingInputs, flagged: _Flagged
) -> ProposalDrop | None:
    if any("instruction_like" in inputs.flags.get(f"{s.kind}:{s.id}", []) for s in p.sources):
        return ProposalDrop(pos, "flagged_source")
    texts = _args_texts(p)
    if any("instruction_like" in screen_text(t, max_len=_NO_LIMIT).flags for t in texts):
        return ProposalDrop(pos, "instruction_like")
    for text in texts:
        words = _words(text)
        needle = " ".join(words)
        glued = "".join(words)
        if (
            (len(needle) >= MIN_COPY_CHARS and any(needle in hay for hay in flagged.joined))
            or (len(glued) >= MIN_COPY_CHARS and any(glued in hay for hay in flagged.packed))
            or not _ngrams(words).isdisjoint(flagged.grams)
        ):
            return ProposalDrop(pos, "copied_from_flagged")
    return None


def check_proposals(b: Briefing, inputs: BriefingInputs) -> list[ProposalDrop]:
    flagged = _flagged_texts(inputs)
    drops = (_proposal_drop(pos, p, inputs, flagged) for pos, p in enumerate(b.proposals))
    return [d for d in drops if d is not None]

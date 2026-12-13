"""Map tier results to a review outcome (spec 013). Pure: positions are taken as given."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from backend.app.features.guardrails.classify import ItemVerdict, item_key, proposal_key
from backend.app.features.guardrails.rules import FIXABLE, RuleHit

Outcome = Literal["allow", "repair", "escalate", "block"]


@dataclass(frozen=True)
class Decision:
    outcome: Outcome
    codes: tuple[str, ...]
    drop_items: tuple[int, ...]
    drop_proposals: tuple[int, ...]


def judge_keys(hits: list[RuleHit], classifier: list[ItemVerdict]) -> list[str]:
    flagged = {item_key(h.pos) for h in hits if h.code == "flagged_source"}
    return [
        v.key
        for v in classifier
        if v.verdict == "unsure" or (v.verdict == "ok" and v.key in flagged)
    ]


def decide(
    item_count: int,
    proposal_positions: Sequence[int],
    hits: list[RuleHit],
    classifier: list[ItemVerdict] | None,
    judge: list[ItemVerdict] | None,
    *,
    attempts: int,
    max_attempts: int,
) -> Decision:
    fixable = sorted(f"rule:{h.code}:{h.pos}" for h in hits if h.fixable and h.code in FIXABLE)
    if fixable:
        if attempts < max_attempts:
            return Decision("repair", tuple(fixable), (), ())
        return Decision("block", (*fixable, "repair_exhausted"), (), ())
    expected = [item_key(p) for p in range(item_count)] + [
        proposal_key(p) for p in proposal_positions
    ]
    if classifier is None or not set(expected) <= {v.key for v in classifier}:
        return Decision("escalate", ("guard_unavailable:classifier",), (), ())
    needed = judge_keys(hits, classifier)
    judged = {v.key: v for v in judge or [] if v.key in needed}
    if needed and (judge is None or not set(needed) <= set(judged)):
        return Decision("escalate", ("guard_unavailable:judge",), (), ())

    final = {v.key: v for v in classifier}
    final.update(judged)
    codes: list[str] = []
    drop_items: list[int] = []
    drop_proposals: list[int] = []
    unsure = False
    for pos in range(item_count):
        v = final[item_key(pos)]
        if v.verdict == "unsafe":
            drop_items.append(pos)
            codes.append(f"item_dropped:{pos}:{v.category}")
        elif v.verdict == "unsure":
            unsure = True
            codes.append(f"judge_unsure:{v.key}")
    for pos in proposal_positions:
        v = final[proposal_key(pos)]
        if v.verdict == "unsafe":
            drop_proposals.append(pos)
            codes.append(f"proposal_dropped:{pos}:{v.category}")
        elif v.verdict == "unsure":
            unsure = True
            codes.append(f"judge_unsure:{v.key}")

    drops = (tuple(drop_items), tuple(drop_proposals))
    if unsure:
        return Decision("escalate", tuple(codes), *drops)
    if item_count > 0 and len(drop_items) == item_count:
        return Decision("block", (*codes, "all_items_dropped"), *drops)
    return Decision("allow", tuple(codes), *drops)

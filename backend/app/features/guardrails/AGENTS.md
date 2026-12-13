# guardrails

## Purpose
Pure review layer for a draft briefing: tier-1 rules, classifier and judge message builders, verdict parsing and `decide`. The graph (a later task) makes the model calls.
Spec: `specs/013-guardrails.md`.

## Owns
- `rules.py`: `RuleHit`, `FIXABLE`, `check_items`, `ProposalDrop`, `check_proposals` (codes `flagged_source`, `instruction_like`, `copied_from_flagged`; `pos` is the original reply position).
- `classify.py`: `ItemVerdict`, `item_key`, `proposal_key`, `build_classifier_messages`, `build_judge_messages`, `parse_verdicts`, `VERDICT_JSON_SCHEMA`, versions.
- `decide.py`: `Decision`, `judge_keys`, `decide`.
- `prompts/classifier_v1.md`, `prompts/judge_v1.md`.

## Contracts
- Keys are `item:<pos>` and `proposal:<pos>`; a proposal `<pos>` is its original position in the model reply, never renumbered. `decide` echoes positions as given.
- `parse_verdicts` returns `None` for anything but an exact key set with valid verdicts; unknown categories become `other`.
- `decide` order: fixable hit (repair, or block when attempts are used up), classifier unavailable, judge unavailable, per-key verdicts, unsure escalates, all items dropped blocks, else allow. Proposal drops never block.
- Outcomes are codes only: `rule:*`, `item_dropped:*`, `proposal_dropped:*`, `judge_unsure:*`, `guard_unavailable:*`, `repair_exhausted`, `all_items_dropped`.

## Never
- Import an LLM client or do I/O here.
- Store, log or request model reasons (rule 2).
- Put item, proposal or source text in the system prompt; it goes in one `render_untrusted` block.
- Renumber proposals or assume positions are contiguous.

## Test command
`uv run pytest backend/app/features/guardrails`

## Learnings

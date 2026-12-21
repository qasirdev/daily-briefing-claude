# 0004. Tiered guardrails: rules, classifier, judge

Date: 2026-12-13

## Status
Accepted

## Context
Calendar and task text is untrusted input (rule 4), so a draft briefing can carry injected instructions, invented
contacts or imperative actions. Phase 2 had to review every draft without doubling the cost of a run, and a
failed review must never let a draft through. The Phase 2 design
([section 4](../superpowers/specs/2026-12-13-phase-2-guardrails-approvals-design.md)) compared three shapes.

## Decision
We will review each draft in tiers, as graph nodes, and record every decision with a reason code
([spec 013](../../specs/013-guardrails.md)).
1. **Rules first.** Free and explainable: an imperative action in a suggested item, or a URL, email or phone
   absent from the cited sources. A fixable hit goes to repair while attempts remain.
2. **One classifier call** reviews all items and proposals. `LLM_CLASSIFIER_MODEL` must be a different model from
   the briefing chain and from the judge; its default happens to be a different provider.
3. **The judge** decides only entries the classifier calls `unsure`, plus items citing a source flagged
   `instruction_like` (`test_flagged_source_ok_forces_judge`).
`decide` returns `allow`, `repair`, `escalate` or `block`. If the classifier or judge is unavailable, or the judge
is `unsure`, the briefing is held for review (`test_classifier_unavailable_escalates`, `test_judge_unsure_escalates`). Reasons are codes only; model
reasons are never requested, stored or logged.

Alternatives considered:
- **Guardrails in the prompt only.** Cheapest, but there is no independent check and it fails exactly when the
  input is adversarial. Rejected.
- **A judge on every briefing.** Simplest code, but it roughly doubles cost per run and adds latency for no gain on
  the clear cases. Rejected; kept as an eval-time scorer only.

## Consequences
- Cost stays near the Phase 1 budget, and each verdict is explainable from its codes. The usual worst path is 5
  calls against a limit of 10 (design section 10).
- Failing safe has a price: an outage of the classifier or judge holds the day's briefing for the owner instead of
  publishing it.
- The classifier model must not be in the briefing chain and must differ from the judge. `run` and live evals refuse otherwise (design section 3).
- Rules are heuristics. Item text is normalised before matching and matching cost is bounded (spec 013), and
  PR #16 later hardened phone separators and date trimming.
- Tiers add three model roles to record, replay and eval ([ADR 0007](0007-recorded-replies-for-evals-and-demo.md)).

## References
- Merged: PR #13 (Phase 2 design), PR #15 (tiered guardrails), PR #16 (hardening), PR #17 (publish or discard a held briefing).
- Specs: [013](../../specs/013-guardrails.md), [008](../../specs/008-screening.md), [016](../../specs/016-reliability.md) (row I8).

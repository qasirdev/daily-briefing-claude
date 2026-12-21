# 0005. Confirm cards with idempotent execute and undo

Date: 2026-12-13

## Status
Accepted

## Context
Rule 5 says the agent proposes and the owner approves; any write goes through a confirm card. Phase 2 let the
model suggest up to 5 proposals in total (`MAX_PROPOSALS`): changes to the owner's own tasks (`create_task`,
`update_task`, `complete_task`) or a `remember` line. Writes may be repeated by a double click, a retry, or a lost response, and rule 7 requires them to
be safe to repeat ([design section 3](../superpowers/specs/2026-12-13-phase-2-guardrails-approvals-design.md)).

## Decision
We will store proposals as data and execute them in a small executor in the web process
([spec 014](../../specs/014-approvals.md)).
- Proposals move `proposed -> approved -> executed | failed | unknown`, or `rejected` or `expired` (end of the
  briefing's day). Approval is one conditional update (`test_concurrent_approves_apply_once`).
- The idempotency key is the SHA-256 of the proposal id and canonical args. `action_executions` is unique on it,
  and the domain write and the execution row commit in one transaction.
- If a commit's outcome is unknown the row is `unknown`, and Retry looks the key up first
  (`test_lost_response_after_commit_not_applied_twice`).
- Each execution stores its inverse. Undo works within 24 hours (`test_undo_after_24h_refused`), and only if the row still matches the stored
  `after` snapshot (`test_undo_refused_when_changed_since`).
- Saving a proposal never executes it (`test_proposals_never_execute_without_approval`).

Alternatives considered:
- **Interrupt and resume inside the graph.** Rejected: resuming a graph from the web process needs the LLM
  client there, which breaks least privilege ([ADR 0003](0003-keychain-references-and-least-privilege.md)).
  A held briefing is instead a persisted `needs_review` state.
- **Proposing calendar writes or sends.** Excluded by the design: the agent may propose changes to the owner's
  own tasks and memory lines only, at most 5 proposals in total.

## Consequences
- The web process executes database writes and the memory write only. It never needs the model key, and the agent
  run stays short.
- Repeating an approve, a retry or a response lost after commit cannot apply a change twice. An ambiguous commit
  is shown as `unknown` for the owner to retry, not guessed.
- `remember` writes a file, which a database transaction cannot cover, so it needs two phases and a marker line to recover from a crash (spec 014).
- Undo is bounded: after 24 hours, or after any later edit, it is refused rather than forced.
- A proposal expires at end of day in `BRIEFING_TZ`, or when another run replaces the briefing. Executed ones stay as history.

## References
- Merged: PR #13 (design), PR #18 (action proposals), PR #24 (approvals: executor, confirm cards, audit),
  PR #25 (memory execution).
- Specs: [014](../../specs/014-approvals.md), [015](../../specs/015-memory.md), [016](../../specs/016-reliability.md) (rows I2 and I5).

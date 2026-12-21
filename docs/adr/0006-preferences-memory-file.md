# 0006. Preferences as a plain memory file outside the repo

Date: 2026-12-13

## Status
Accepted

## Context
The owner wants the briefing to remember tone, order and focus. Phase 2 states the goal: a small `.md` memory
shapes the briefing, and the agent can add to it only through a confirm card
([design section 2](../superpowers/specs/2026-12-13-phase-2-guardrails-approvals-design.md)). The file holds personal
text, and its contents are instructions-like, so it must not be able to override the rules or be committed.

## Decision
We will keep preferences in one plain file, `preferences.md`, in `MEMORY_DIR` (default
`~/.daily-briefing/memory`), outside the repo and never committed ([spec 015](../../specs/015-memory.md)).
- Each run reads it once, up to 4096 bytes, with control and format characters removed, and keeps the snapshot
  in the graph state, so a resumed run does not re-read it (`test_preferences_kept_in_state_for_resume`). The cap is covered by `test_oversized_file_cut_at_line_within_4kb`.
- The text goes to the model in its own `<user_preferences>` block, outside the untrusted-data block, with a
  fixed line that preferences shape tone, order and focus only and never override the rules.
- A missing file means no preferences and is not degraded. An unreadable file degrades the run with `memory=degraded`
  (`test_unreadable_file_is_unavailable`).
- The agent can only propose a `remember` line. Approved lines are written atomically (temp file, `fsync`, rename)
  with a trailing marker so recovery and Undo can find them ([ADR 0005](0005-confirm-cards-idempotent-execute-and-undo.md)).
- Preference text never reaches logs, spans or step details (`test_preferences_text_never_logged_or_traced`).
- Demo mode ignores `MEMORY_DIR` and uses a constant path, so a seed can never touch the real file ([spec 019](../../specs/019-demo.md);
  `test_demo_ignores_memory_dir_setting`).

Alternatives considered:
- **Vector memory or RAG.** Listed as non-goals for Phase 2 (design section 2).
- **The agent writing memory itself.** Excluded: it may only add a line through a confirm card (design section 2).
- **Storing the file in the repo.** Ruled out by the design: the location is outside the repo and never committed.

## Consequences
- The owner can read and edit the file by hand, and `/memory` shows it. There is no schema or migration to maintain.
- The file is capped at 4096 bytes. A write that would exceed the cap fails with `memory_full`.
- A file write cannot join a database transaction, so `remember` needs the two-phase executor and a marker line (spec 014).
- Preferences are user-owned text that reaches the model. They sit apart from untrusted data, and the prompt
  states they cannot override the rules; that separation is a prompt-level control, not a hard guarantee.
- Nothing about the file is a secret, so the web process can read it (design section 10).

## References
- Merged: PR #13 (design), PR #25 (memory: preferences block, remember execution, memory page), PR #28 (isolation tests).
- Specs: [015](../../specs/015-memory.md), [014](../../specs/014-approvals.md), [002](../../specs/002-config.md).

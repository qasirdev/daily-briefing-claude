# Architecture decision records

The decisions that shaped daily-briefing-claude, one record each. They follow
`plugins/fde-harness/templates/adr.md`, plus a `Date:` line under the title: the day the decision was first
adopted (the merge date of the PR that recorded or first carried it out). Each record cites the specs and PRs
that back it.

| No. | Title | Status | Date |
|---|---|---|---|
| 0001 | [LangGraph orchestration with a Postgres checkpointer](0001-langgraph-and-postgres-checkpointer.md) | Accepted | 2026-12-12 |
| 0002 | [One OpenRouter client with a model fallback chain](0002-openrouter-fallback-chain.md) | Accepted | 2026-12-12 |
| 0003 | [Keychain references and least-privilege secrets](0003-keychain-references-and-least-privilege.md) | Accepted | 2026-12-12 |
| 0004 | [Tiered guardrails: rules, classifier, judge](0004-tiered-guardrails.md) | Accepted | 2026-12-13 |
| 0005 | [Confirm cards with idempotent execute and undo](0005-confirm-cards-idempotent-execute-and-undo.md) | Accepted | 2026-12-13 |
| 0006 | [Preferences as a plain memory file outside the repo](0006-preferences-memory-file.md) | Accepted | 2026-12-13 |
| 0007 | [Recorded replies for offline evals and the demo](0007-recorded-replies-for-evals-and-demo.md) | Accepted | 2026-12-12 |
| 0008 | [Merge gate: green CI plus a fresh-context review of the exact head](0008-merge-gate-fresh-context-review.md) | Accepted | 2026-12-12 |
| 0009 | [Delivery as owner-configured output, not an agent send](0009-delivery-as-owner-configured-output.md) | Proposed | 2026-12-19 |

To add one, run `/fde-harness:adr <title>`. It takes the next number from `scaffold.py next-number`. ADRs are
append-only: to change a decision, write a new ADR and mark the old one `Superseded by <NNNN>`. Add the row above, and keep
the `Date:` line under the title.

# 0001. LangGraph orchestration with a Postgres checkpointer

Date: 2026-12-12

## Status
Accepted

## Context
A briefing run reads tasks and calendar events, asks a model for cited items and saves the result. A run that
fails part-way must resume from its last confirmed step without repeating finished work (Phase 1 goal), and
Phase 2 adds review tiers that branch the flow (guardrails, repair, escalation). The Phase 1 design
([section 4](../superpowers/specs/2026-12-12-phase-1-thin-briefing-design.md)) weighed three ways to orchestrate it.

## Decision
We will build the briefing agent as a LangGraph `StateGraph` and keep its checkpoints in Postgres, the same
database as the app tables. `postgres_checkpointer` wraps `AsyncPostgresSaver` and runs its `setup()`
([spec 010](../../specs/010-briefing.md)). A run resumes with `python -m backend.app.cli run --resume <run-id>`,
and finished nodes are not re-run (`test_resume_skips_finished_nodes`). LangGraph only orchestrates: the model
client is the `openai` SDK, with no LangChain model wrappers (design section 7).

Alternatives considered:
- **Hand-written loop.** Smallest and most transparent, but we would own about 200 lines of loop and resume
  logic. Rejected in favour of built-in durable checkpoints.
- **MCP servers per tool.** A clean process boundary for tokens, but more moving parts at 09:00 on a Mac and
  harder CI. Not adopted; kept as a later option behind the `CalendarSource` interface.
- **Pausing the graph for approvals (`interrupt()`).** Considered again in Phase 2 and rejected there, because
  resuming from the web process would need the LLM client in it ([ADR 0005](0005-confirm-cards-idempotent-execute-and-undo.md)).

## Consequences
- Resume and retry come built in. The graph stays small and explicit, so the Phase 2 tiers are graph nodes.
- The checkpoint tables live in the app's database, so the agent is tied to Postgres. LangGraph's own tables are
  created by its setup and are ignored by the migration check ([spec 003](../../specs/003-db.md)). Running without
  Postgres is not supported, which is also why the demo uses Postgres ([ADR 0007](0007-recorded-replies-for-evals-and-demo.md)).
- Checkpoints hold raw task and event text. They are pruned only when a new run starts, and a run whose
  checkpoint was deleted cannot be resumed (`test_old_checkpoints_pruned`, spec 010).
- A framework dependency has to be explained in the README (design section 4).
- Saved state never holds tokens (`test_state_never_holds_tokens`).

## References
- Merged: PR #3 (Phase 1 design), PR #10 (LangGraph briefing agent, CLI and pages), PR #14 (resume and run limits).
- Specs: [010](../../specs/010-briefing.md), [003](../../specs/003-db.md), [016](../../specs/016-reliability.md) (rows I3 and I4).

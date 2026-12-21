# 0007. Recorded replies for offline evals and the demo

Date: 2026-12-12

## Status
Accepted

## Context
Two needs share one problem. The eval gate must score the agent, and a stranger should be able to try the app
with no keys or accounts. Live model calls need a key and cost money. `make check` stays offline (Phase 1 design section 7), and the demo must run from invented data only.

## Decision
We will replay recorded model replies through the same `FakeLlm` mechanism in both places.
- **Evals.** `eval --live --record` saves raw replies. Offline runs replay `recordings/<case-id>.json`, a list of
  `{role, reply}` for the briefing, classifier and judge roles, through one `FakeLlm` per role at zero cost
  ([spec 012](../../specs/012-evals.md)). Offline reports carry `mode: "offline"` and `gate_active: false`;
  only a live run can pass the gate (`passed` requires `mode == "live"`). Golden cases use invented data only (`test_cases_use_invented_data`).
- **Demo.** `demo.replay.role_llms(path)` builds the same per-role fakes from a hand-written demo recording of
  invented data ([spec 019](../../specs/019-demo.md)). Docker Compose runs Postgres and the app image, then migrates, seeds,
  replays one run and serves. The demo refuses to start with any `keychain:` reference, real secret, Google
  calendar, delivery channel or non-demo database (`test_demo_refuses_real_secrets_google_delivery_or_non_demo_db`).

Alternatives considered (demo runtime, [Phase 3 design section 4](../superpowers/specs/2026-12-19-phase-3-polish-demo-design.md)):
- **SQLite in-process.** Rejected: the checkpointer, row locks and migrations are Postgres-specific, so it would
  demo a different system ([ADR 0001](0001-langgraph-and-postgres-checkpointer.md)).
- **A hosted demo.** Rejected: it adds hosting and auth surface and costs money, and it is a non-goal.

## Consequences
- The deterministic scorers and the demo run in `make check` and the CI `stranger` job without a key.
- Recordings drift from live models. Replayed replies prove the pipeline, not today's model behaviour, so
  offline results never count as the gate and the live eval stays the authority (spec 012).
- A recording is tied to its inputs. The demo re-localises fixture events to today's wall-clock time, so the
  replies' local `HH:MM` still validate on both sides of a DST change (spec 019, design section 11).
- A role with no recorded reply scores its case as an error, not a pass (spec 012).
- The demo is one more surface to guard, hence the refusal checks and a constant demo database name.

## References
- Merged: PR #3 (design: `--record` mode), PR #11 (golden set and CI eval gate), PR #26 (evals for guardrails and proposals, per-role recordings),
  PR #30 (Phase 3 design), PR #35 (demo mode, container, `stranger` job).
- Specs: [012](../../specs/012-evals.md), [019](../../specs/019-demo.md), [007](../../specs/007-llm.md).

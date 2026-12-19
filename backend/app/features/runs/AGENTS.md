# runs

## Purpose
Records each briefing run (steps, models, tokens, cost, verdict) and traces steps with OpenTelemetry spans that never carry personal text.
Spec: `specs/009-runs.md`.

## Owns
- `repo.py`: `RunStore`, `RunView`, `StepView`, `RunState`, `RunSummary`.
- `tracing.py`: `app_span`, `traced_step`, `StepResult`, `StepStatus`, `RUN_DEADLINE`, `set_attrs`, `ALLOWED_ATTRIBUTE_KEYS`, `StepRecorder`, `disable_third_party_tracing` (forces LangSmith off; called by the CLI and `create_app`).
- `limits.py`: `RunLimits`, `limited_call`, `BudgetExceededError`, `TERMINAL_ERROR_CODES`, `LimitRecorder`, `MemoryLimitRecorder`.

## Contracts
- `RunStore(sessionmaker)`: `create_run`, `record_step`, `reserve_llm_call`, `add_usage` (returns cumulative cost), `finish_run` (overwrites an earlier outcome), `find_run_for_day`, `has_succeeded_run` (degraded runs do not count), `mark_degraded(id, degraded=True)`, `reopen_run` (conditional: failed and not terminal → `in_progress`), `run_ids_before(cutoff)` (no lower bound), `run_exists`, `run_state`, `get_run`, `list_runs(before, *, before_id=None, limit=20) -> list[RunSummary]` (`started_at DESC, id DESC`; with `before_id` the cursor is the composite `(started_at, id) <`). One short session per call.
- `RunView.last_confirmed_step`: the latest `ok` step (steps ordered by `started_at`, `id`), derived in `_view`.
- `reserve_llm_call` is one conditional `UPDATE … RETURNING`, so the call cap holds under concurrency. A failed call keeps its reservation.
- `add_usage` updates in SQL (no read-modify-write); `models` keeps first-seen order, no duplicates.
- `app_span(name, *, tracer=None)`: span with no exception text; ERROR status without description on failure, re-raises. Every app span uses it.
- `traced_step(recorder, run_id, name, *, tracer=None, result=None)` uses `app_span`, yields the span, records `result.status`/`result.detail`; failures record `timeout` (deadline passed or `exc.timeout is True`) or `error`, and re-raise.
- `set_attrs` drops keys outside `ALLOWED_ATTRIBUTE_KEYS`.

## Never
- Put task/event text, titles, notes, emails or tokens in span attributes or step detail (standing rule 2).
- Call `trace.set_tracer_provider` in tests.
- Import from other features' internals other than `db.models`, `llm.client.LlmUsage`/`LlmReply` and `config.settings.Settings` (type only).

## Test command
`uv run pytest backend/app/features/runs` (db tests need `TEST_DATABASE_URL`)

## Learnings
- None yet.

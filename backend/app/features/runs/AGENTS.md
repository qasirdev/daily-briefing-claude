# runs

## Purpose
Records each briefing run (steps, models, tokens, cost, verdict) and traces steps with OpenTelemetry spans that never carry personal text.
Spec: `specs/009-runs.md`.

## Owns
- `repo.py`: `RunStore`, `RunView`, `StepView`.
- `tracing.py`: `app_span`, `traced_step`, `set_attrs`, `ALLOWED_ATTRIBUTE_KEYS`, `StepRecorder`, `disable_third_party_tracing` (forces LangSmith off; called by the CLI and `create_app`).

## Contracts
- `RunStore(sessionmaker)`: `create_run`, `record_step`, `add_usage`, `finish_run` (overwrites an earlier outcome), `find_run_for_day`, `run_ids_before(cutoff)` (no lower bound), `run_exists`, `get_run`. One short session per call.
- `add_usage` updates in SQL (no read-modify-write); `models` keeps first-seen order, no duplicates.
- `app_span(name, *, tracer=None)`: span with no exception text; ERROR status without description on failure, re-raises. Every app span uses it.
- `traced_step(recorder, run_id, name, *, tracer=None)` uses `app_span`, yields the span; failures record an `error` step and re-raise.
- `set_attrs` drops keys outside `ALLOWED_ATTRIBUTE_KEYS`.

## Never
- Put task/event text, titles, notes, emails or tokens in span attributes or step detail (standing rule 2).
- Call `trace.set_tracer_provider` in tests.
- Import from other features' internals other than `db.models` and `llm.client.LlmUsage`.

## Test command
`uv run pytest backend/app/features/runs` (db tests need `TEST_DATABASE_URL`)

## Learnings
- None yet.

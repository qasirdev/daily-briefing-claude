# runs

## Purpose
Records each briefing run (steps, models, tokens, cost, verdict) and traces steps with OpenTelemetry spans that never carry personal text.
Spec: `specs/009-runs.md`.

## Owns
- `repo.py`: `RunStore`, `RunView`, `StepView`.
- `tracing.py`: `traced_step`, `set_attrs`, `ALLOWED_ATTRIBUTE_KEYS`, `StepRecorder`.

## Contracts
- `RunStore(sessionmaker)`: `create_run`, `record_step`, `add_usage`, `finish_run`, `find_run_for_day`, `get_run`. One short session per call.
- `add_usage` updates in SQL (no read-modify-write); `models` keeps first-seen order, no duplicates.
- `traced_step(recorder, run_id, name, *, tracer=None)` yields the span; failures record an `error` step and re-raise.
- `set_attrs` drops keys outside `ALLOWED_ATTRIBUTE_KEYS`.

## Never
- Put task/event text, titles, notes, emails or tokens in span attributes or step detail (standing rule 2).
- Call `trace.set_tracer_provider` in tests.
- Import from other features' internals other than `db.models` and `llm.client.LlmUsage`.

## Test command
`uv run pytest backend/app/features/runs` (db tests need `TEST_DATABASE_URL`)

## Learnings
- None yet.

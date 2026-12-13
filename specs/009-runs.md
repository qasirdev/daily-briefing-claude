# Run records and tracing

## What
Every briefing run is recorded (steps, models, tokens, cost, verdict; standing rule 6) and traced with OpenTelemetry spans. Spans carry ids, counts and codes only, never personal text (standing rule 2).

## Constraints
- `RunStore` wraps a sessionmaker; each method uses one short session and commits.
- `add_usage` adds tokens and cost atomically in SQL so concurrent calls never lose an update; `models` is a comma-separated list in first-seen order without duplicates.
- `get_run` returns a frozen `RunView` with `steps` ordered by `started_at`, then id.
- `traced_step(recorder, run_id, name, *, tracer=None)` opens span `briefing.<name>` with `run.id` and `step.name`, records the step (`ok`/`error`) on exit, and on exception records `error` with detail `{"error": <exception class name>}`, sets span status ERROR and re-raises.
- `ALLOWED_ATTRIBUTE_KEYS` = `run.id`, `step.name`, `llm.model`, `llm.input_tokens`, `llm.output_tokens`, `llm.cost_usd`, `items.count`, `problems.count`, `flags.count`. `set_attrs` drops other keys; underscores map to dots (`llm_model` -> `llm.model`); values must be str/int/float/bool (Decimal becomes float). Keyword names are mapped through an explicit table built from the allow-list.
- `get_run` reads the run and its steps in one transaction (single snapshot).

## Acceptance checks
1. `test_span_and_step_recorded`: a span `briefing.<name>` with `run.id` and `step.name` exists and an `ok` step is recorded.
2. `test_error_marks_step_error_and_reraises`: the exception propagates, the step is `error`, the span status is ERROR.
3. `test_disallowed_attributes_dropped`: `title="x"` never appears on the span.
4. `test_usage_accumulates` (db): two usages sum tokens, cost `Decimal("0.003")`, models `"a,b"`.
5. `test_finish_and_find_latest` (db): `finish_run` sets status, verdict and `finished_at`; `find_run_for_day` returns the latest.
6. `test_get_run_includes_steps_in_order` (db): steps come back ordered.
7. `test_all_allowed_attributes_set`: every allow-listed key lands on the span under its dotted name.
8. `test_record_failure_does_not_mask_original_error`: if recording the step fails, the original exception still propagates.
9. `test_cancellation_recorded_as_error_and_reraised`: `CancelledError` is recorded as an `error` step and re-raised.
10. `test_unknown_run_raises` (db): `add_usage` and `finish_run` on an unknown run id raise `LookupError`.
11. `test_exception_message_not_on_span`: a raised exception's message appears nowhere on the span, its events or a parent span; status is `ERROR` without a description.
12. `test_app_span_marks_error_without_text`: `app_span(name, *, tracer=None)` marks a failure ERROR with no description and no exception event, and re-raises; `traced_step` uses it.
13. `test_finish_run_overwrites_previous_outcome` (db): finishing a resumed run replaces an earlier `failed` status, verdict and error code.
14. `test_run_ids_before` (db): `run_ids_before(cutoff)` returns every run with `run_date < cutoff`, including one 30 days older, and no others.
15. `test_run_exists` (db): `run_exists(id)` is `True` for a created run and `False` for an unknown id.
16. `test_has_succeeded_run` (db): `has_succeeded_run(day)` is `True` when any run for the date succeeded, even if a later run failed, and `False` otherwise.

## Out of scope
- Exporters and collector configuration; run listing endpoints.

## Assumptions
- Tests use their own `TracerProvider`; the global provider is never set in tests.

# Run records and tracing

## What
Every briefing run is recorded (steps, models, tokens, cost, verdict; standing rule 6) and traced with OpenTelemetry spans. Spans carry ids, counts and codes only, never personal text (standing rule 2).

## Constraints
- `RunStore` wraps a sessionmaker; each method uses one short session and commits.
- `add_usage` adds tokens and cost atomically in SQL so concurrent calls never lose an update; `models` is a comma-separated list in first-seen order without duplicates.
- `get_run` returns a frozen `RunView` with `steps` ordered by `started_at`, then id.
- `traced_step(recorder, run_id, name, *, tracer=None, result: StepResult | None = None)` opens span `briefing.<name>` with `run.id` and `step.name`, sets span status ERROR on an exception and re-raises. Step statuses are `ok`, `error`, `timeout`, `unknown` (`StepStatus`). On a normal exit it records `result.status` and `result.detail`. On an exception it records `{**result.detail, "error": <code>}` with status `timeout` and code `run_timeout` when the exception is `CancelledError`/`TimeoutError` and the run deadline (`RUN_DEADLINE`, a `time.monotonic()` value) has passed; `timeout` and the class name when the exception has `timeout is True`; else `error` and the class name.
- `ALLOWED_ATTRIBUTE_KEYS` = `run.id`, `step.name`, `llm.model`, `llm.input_tokens`, `llm.output_tokens`, `llm.cost_usd`, `items.count`, `problems.count`, `flags.count`, `hits.count`, `llm.role`, `llm.calls`, `llm.attempts`, `guard.outcome`, `drops.count`, `degraded.count`, `proposals.count`. `set_attrs` drops other keys; underscores map to dots (`llm_model` -> `llm.model`); values must be str/int/float/bool (Decimal becomes float). Keyword names are mapped through an explicit table built from the allow-list.
- `get_run` reads the run and its steps in one transaction (single snapshot). `RunView` carries `llm_calls`, `degraded` and `last_confirmed_step` (the name of the latest `ok` step, derived in `_view`; `None` when no step is `ok`).
- `mark_degraded(run_id, degraded=True)` sets `runs.degraded` (unknown run → `LookupError`); `False` clears a stale flag. `reopen_run(run_id) -> bool` is one conditional UPDATE that sets a `failed` run whose error code is not terminal back to `in_progress` and clears `error_code`, `verdict` and `finished_at`; any other run (in progress, succeeded, budget-failed, unknown) is untouched and it returns `False`. `has_succeeded_run(day)` counts only runs with `status = 'succeeded' AND degraded = false`, so a later run can produce the full briefing.
- Per-run limits (`limits.py`): `RunLimits(max_llm_calls=10, max_cost_usd=0.05, timeout_s=300)`, built from settings by `RunLimits.from_settings`. `limited_call(recorder, run_id, limits, call)` reserves a call first (refused → `BudgetExceededError("budget_calls"|"budget_cost")` and `call` is never awaited), awaits it, records usage, and raises `BudgetExceededError("budget_cost")` when the cumulative cost is over the cap. A call that raises keeps its reservation. One reservation covers the client's own retries and local fallback. `TERMINAL_ERROR_CODES = {"budget_calls", "budget_cost"}`: such runs are never resumed. `MemoryLimitRecorder` keeps the counters in memory for graphs without a run store.
- `RunStore.reserve_llm_call(run_id, max_calls, max_cost)` is one conditional `UPDATE … RETURNING` (`llm_calls < max_calls AND cost_usd < max_cost`); with no row updated a SELECT picks the code (calls first; unknown run → `LookupError`). `add_usage` returns the cumulative `cost_usd`. `run_state(run_id)` returns `RunState(status, error_code)` or `None`. Counters are cumulative across resumes.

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
16. `test_has_succeeded_run` (db): `has_succeeded_run(day)` is `True` when any full run for the date succeeded, even if a later run failed, and `False` otherwise.
17. `test_run_limits_from_settings`: `RunLimits.from_settings` copies the three settings; the defaults are 10, `0.05`, 300; `TERMINAL_ERROR_CODES` is `budget_calls`, `budget_cost`.
18. `test_limited_call_refuses_when_calls_spent`: a `budget_calls` refusal raises `BudgetExceededError` with that code (message = code); the call is never awaited.
19. `test_limited_call_fails_when_cost_crosses_cap`: a cumulative cost of `Decimal("0.051")` raises `budget_cost` after the call, with the usage recorded.
20. `test_limited_call_at_cap_returns_reply`: a cumulative cost equal to the cap returns the reply.
21. `test_failed_call_counts_toward_budget`: a call raising `LlmError` keeps its one reservation and the error is re-raised.
22. `test_memory_recorder_enforces_calls_and_cost`: `MemoryLimitRecorder` refuses the third call of two with `budget_calls`, and refuses with `budget_cost` once the cost reaches the cap.
23. `test_reserve_llm_call_counts_and_caps` (db): 10 × `ok`, the 11th `budget_calls`, `llm_calls == 10`; an unknown run raises `LookupError`.
24. `test_reserve_refuses_when_cost_spent` (db): with cost 0.05 spent → `budget_cost`, no call counted.
25. `test_add_usage_returns_cumulative_cost` (db): 0.001 then 0.002 → `Decimal("0.003")`.
26. `test_run_state` (db): `RunState("in_progress", None)`, then `("failed", "run_timeout")` after finishing; `None` for an unknown id.
27. `test_step_timeout_when_run_deadline_passed`: past the deadline, `CancelledError` → `timeout`, `{"error": "run_timeout"}`, re-raised.
28. `test_cancel_before_deadline_is_error`: a cancel before the deadline is still `error`/`CancelledError`.
29. `test_llm_timeout_recorded_as_timeout`: `LlmError(timeout=True)` → `timeout`, the result detail plus `error: LlmError`.
30. `test_step_result_status_and_detail_recorded`: a body setting `status = "error"` and `detail = {"outcome": "unavailable"}` without raising records exactly that.
31. `test_get_run_names_last_confirmed_step` (db): steps `load_inputs` ok, `screen` ok, `generate` error → `last_confirmed_step == "screen"`; `None` before any step.
32. `test_degraded_run_does_not_count_as_done` (db): a degraded succeeded run is `degraded` and `has_succeeded_run` stays `False` until a full run succeeds; `mark_degraded(id, False)` clears the flag; `mark_degraded` on an unknown id raises `LookupError`.
33. `test_reopen_run_only_reopens_resumable_failure` (db): a `run_timeout` run is reopened (`in_progress`, no error code, no verdict, no `finished_at`) once; budget-failed, succeeded and unknown runs are not.

## Out of scope
- Exporters and collector configuration; run listing endpoints.

## Assumptions
- Tests use their own `TracerProvider`; the global provider is never set in tests.

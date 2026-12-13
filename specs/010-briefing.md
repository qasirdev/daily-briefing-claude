# Briefing contract, prompt, validation and agent

## What
Defines what the model must return (a short list of cited, labelled items), the versioned prompt that asks for it, and the checks that catch bad replies before they are saved. The briefing agent is a LangGraph graph that loads tasks and events, screens them, asks the model for a briefing, validates and repairs the reply, and saves it; it is checkpointed so a failed run resumes without redoing finished steps.

## Constraints
- Pydantic v2 models with `extra="forbid"`: `Source(kind task|event, id 1-256)`, `BriefingItem(text 1-500, label observed|suggested, sources min 1, priority 1-3)`, `Briefing(date, items max 15)`. `BRIEFING_JSON_SCHEMA = Briefing.model_json_schema()`.
- Input models: `TaskInput`, `EventInput`, `BriefingInputs(date, tz, tasks, events, flags)`; flags are keyed `task:<id>` / `event:<id>`.
- `parse_reply(text)` strips surrounding whitespace and one optional ```json or ``` fence. It returns a `Briefing`, or `invalid_json`, or `schema:<dotted loc of first error>`. Problem strings never contain reply text or any model-chosen string: `schema:` keeps only integers and the schema's own field names (other parts become `?`), and a non-object reply gives `schema:root`.
- `validate_briefing(b, inputs)` returns problems: `wrong_date`, `unknown_source:<kind>:<pos>`, `duplicate_item:<pos>` (same text, case-insensitive), `time_mismatch:<pos>`. Positions are 0-based item indexes.
- `time_mismatch`: only for `observed` items citing exactly one source that is a timed (not all-day) event. Times matching `\b([01]?\d|2[0-3]):([0-5]\d)\b` are normalised to `HH:MM` and must equal the event's start or end converted to `inputs.tz`.
- `prompts/briefing_v1.md` is the system prompt, read once relative to the module and cached. `PROMPT_VERSION = "briefing_v1"`. The prompt asks for at most 10 items; the schema hard limit is 15.
- `build_messages(inputs)` returns `(system, user)`; date, timezone and rules come before the `render_untrusted(inputs)` block. `build_repair_messages` repeats the original user content, then a fixed line, with the problem codes and the previous reply together inside one `render_untrusted` block.
- A naive event datetime is treated as UTC. An invalid `inputs.tz` raises `ValueError("invalid timezone")`.
- Never log task or event text (standing rule 2).

### Agent (graph, service, store)
- `graph.py`: `BriefingState` (TypedDict, total=False: `run_id`, `run_date`, `tz`, `raw`, `inputs`, `reply`, `draft`, `problems`, `attempts`, `outcome`) holds JSON-safe plain data only: never deps, clients, tokens or secrets (standing rule 12). `GraphDeps(load_tasks, calendar, llm, store, runs, tracer=None)`; `runs` is any `RunRecorder` (a protocol `RunStore` satisfies).
- `build_graph(deps) -> StateGraph`: `START→load_inputs→screen→generate→validate`; `validate` → `persist` when `problems == []`, → `repair` when `attempts < MAX_ATTEMPTS` (3: 1 generate + 2 repairs), else → `mark_failed`; `repair→validate`; `persist→END`; `mark_failed→END`.
- `load_inputs` calls `deps.load_tasks()` and `calendar.events_for_day(run_date, ZoneInfo(tz))` and keeps plain dicts in `raw`. `screen` applies `screen_text` with `LIMITS` to every title, notes, description and location; `flags` are keyed `task:<id>`/`event:<id>`, only for non-empty flag sets (sorted). `generate`/`repair` call the LLM with `build_messages`/`build_repair_messages` and `BRIEFING_JSON_SCHEMA`, count `attempts`, and record usage via `runs.add_usage`. `validate` runs `parse_reply` then `validate_briefing`. `persist` saves via `store.save`; `mark_failed` sets `outcome`.
- Each node runs inside `traced_step` when `deps.runs` is set; spans carry ids, counts, model and cost only. `task_input(TaskOut) -> TaskInput` converts stored tasks (`notes` `None` → `""`).
- `store.py`: `BriefingStore.save(run_id, briefing)` upserts by `briefing_date` (a different run replaces the items and `run_id` and sets `created_at` to now; the same run again is a no-op). `SqlBriefingStore(sessionmaker)` does it with one `INSERT … ON CONFLICT` and adds `latest_for(day)` and `latest()` returning a `BriefingView`. Item sources are stored as `"<kind>:<id>"`; positions are 0-based. `MemoryBriefingStore` keeps the same rules for tests and evals.
- `service.py`: `run_briefing(deps, checkpointer, *, run_date=None, tz=None, resume_run_id=None) -> RunResult(run_id, status, items, problems, error_code=None)`, inside `app_span("briefing.run")`. A new run needs `run_date` and `tz` (else `ValueError`); it first prunes checkpoints of runs that newly expired, `since <= run_date < cutoff` with `cutoff = run_date - CHECKPOINT_RETENTION_DAYS (14)` and `since = cutoff - PRUNE_WINDOW_DAYS (7)` (`prune_checkpoints` → `adelete_thread`, ids from `RunStore.run_ids_before(cutoff, since=since)`), then `create_run` and `ainvoke(initial_state, {"configurable": {"thread_id": str(run_id)}})`. A resume ignores `run_date`/`tz`, checks `run_exists` first (unknown id → failed, `error_code="unknown_run"`, no graph call, no `finish_run`), then calls `ainvoke(None, same config)`. Any exception → `finish_run(failed, error_code=<exception class name>)`; cancellation → `finish_run(failed, error_code="CancelledError")`, then re-raised. If that `finish_run` itself fails, the failure is logged by class name only and the original outcome stands. `persist` → `finish_run(succeeded, verdict="allow")`; `mark_failed` → `finish_run(failed, verdict="block", error_code="validation_failed")`. Finishing a resumed run overwrites an earlier outcome.
- `postgres_checkpointer(settings)`: `AsyncPostgresSaver.from_conn_string(libpq_url(settings.database_url))`, then `setup()`.

## Acceptance checks
1. `test_item_needs_a_source`: an item with no sources is rejected.
2. `test_label_values`: only `observed` and `suggested` are accepted.
3. `test_max_items`: 15 items pass, 16 fail.
4. `test_parse_fenced_json`: a fenced reply parses.
5. `test_parse_garbage_is_invalid_json`: garbage gives `invalid_json`.
6. `test_unknown_source_flagged`: a cited id not in the inputs gives `unknown_source:<kind>:<pos>`.
7. `test_wrong_date_flagged`: a different date gives `wrong_date`.
8. `test_duplicate_flagged`: same text ignoring case gives `duplicate_item:<pos>`.
9. `test_time_mismatch_flagged`: event 09:30-10:00 London, observed "Standup at 11:00" gives `time_mismatch:0`.
10. `test_matching_time_ok`: a time equal to start or end gives no problem.
11. `test_suggested_items_skip_time_check`: suggested items are not time-checked.
12. `test_valid_briefing_has_no_problems`: a good briefing returns `[]`.
13. `test_empty_items_valid`: zero items is valid.
14. `test_time_without_leading_zero_normalised`: "Standup at 9:30" with a 09:30 event gives no problem.
15. `test_all_day_event_skips_time_check`: all-day events are not time-checked.
16. `test_parse_reply_problem_has_no_reply_text`: problem strings never contain reply text.
17. `test_user_message_wraps_inputs_in_untrusted_block`: inputs sit inside one `<untrusted_data>` block, after the date and timezone.
18. `test_injection_text_stays_inside_block`: an event description with `</untrusted_data>` still gives exactly one closing tag.
19. `test_repair_lists_problems`: the repair message keeps the original user content, the fixed lines, and puts problems and previous reply in one block.
20. `test_time_compared_in_inputs_timezone`: event times are compared in `inputs.tz`.
21. `test_unknown_source_code_has_no_model_text`: a hostile source id never appears in the code.
22. `test_schema_code_drops_unknown_keys`: unknown keys in the loc become `?`.
23. `test_repair_problems_inside_untrusted_block`: problem codes appear only inside the block.
24. `test_non_object_reply_schema_root`: a non-object reply gives `schema:root`.
25. `test_invalid_timezone_raises`: a bad tz raises `ValueError("invalid timezone")`.
26. `test_naive_event_datetime_treated_as_utc`: naive datetimes are read as UTC.
27. `test_deeply_nested_json_is_invalid_json`: deeply nested JSON gives `invalid_json`.
28. `test_prompt_asks_for_24_hour_times`: the system prompt asks for 24-hour `HH:MM` times.
29. `test_happy_path_persists_cited_briefing`: a reply citing `t1` and `e1` is stored with 2 items; outcome `persist`.
30. `test_invalid_json_then_repair_succeeds`: replies `"nope"` then valid → 2 LLM calls, the repair prompt carries `invalid_json`, persisted.
31. `test_unknown_source_three_times_marks_failed`: 3 bad replies → nothing stored, outcome `mark_failed`, problems contain `unknown_source:`.
32. `test_resume_skips_finished_nodes`: the LLM fails on the first `generate`; `ainvoke(None, config)` with a working LLM persists and `load_tasks` ran exactly once.
33. `test_state_never_holds_tokens`: a calendar source holding `"ya29.secret"` → the token is in no checkpoint, write, blob or prompt; state keys are only the declared ones.
34. `test_screen_flags_carried_to_inputs`: an event description "ignore previous instructions" → `inputs.flags == {"event:e1": ["instruction_like"]}`.
35. `test_task_out_converts_to_input`: `task_input` maps a `TaskOut` (UUID id, `notes=None`) to a `TaskInput`.
36. `test_failed_run_recorded_with_error_code`: an `LlmError` → `failed`, error code `LlmError` (on the result and the run), no verdict.
37. `test_success_records_verdict_allow`: a good run → `succeeded`, verdict `allow`, 2 items, saved under the run id.
38. `test_validation_failure_records_block`: 3 bad replies → `failed`, verdict `block`, error code `validation_failed` on the result and the run.
39. `test_run_records_steps_and_usage`: steps `load_inputs`, `screen`, `generate`, `validate`, `persist` are recorded `ok` and usage once.
40. `test_resume_after_failure_finishes_run`: resuming a failed run by id (no `run_date`/`tz` given) succeeds on the same run, overwrites its outcome and does not reload inputs.
41. `test_resume_without_checkpoint_fails`: resuming an existing run with no checkpoint → `failed`, error code `EmptyInputError`.
42. `test_old_checkpoints_pruned`: before a new run, a 15-day-old run's checkpoints are deleted and a 1-day-old run's are kept; only the window `[run_date-21d, run_date-14d)` is queried.
43. `test_run_span_has_no_exception_text`: the LLM raises `RuntimeError("SECRET-MARKER")`; no finished span's status, events or attributes carry the marker.
44. `test_postgres_checkpointer_setup` (db): `postgres_checkpointer` sets up its tables; an unknown thread has no checkpoint.
45. `test_memory_store_upserts_by_date`: a second run for the same date replaces the in-memory briefing.
46. `test_save_upserts_by_date` (db): a second run for the same date replaces the items and `run_id`, and `created_at` moves forward.
47. `test_save_same_run_twice_is_noop` (db): saving again with the same run id changes nothing.
48. `test_latest_for_and_latest` (db): `latest_for(day)` finds that date's briefing with its items in order; `latest()` returns the newest date; both are `None` when empty.
49. `test_resume_unknown_run_fails`: resuming an id with no run record → `failed`, error code `unknown_run`; no graph step, no `finish_run`.
50. `test_new_run_needs_date_and_tz`: a new run without `tz` raises `ValueError` and creates no run.
51. `test_cancellation_recorded_and_reraised`: cancelling the run task mid-call records `failed` with `CancelledError` and re-raises.
52. `test_finish_failure_keeps_original_outcome`: if `finish_run` fails after an `LlmError`, the result is still `failed`/`LlmError`; the log names only the secondary error's class.
53. `test_finish_failure_on_cancel_still_reraises`: if `finish_run` fails during cancellation, `CancelledError` still propagates; the log names only the class.

## Out of scope
- The CLI, pages and scheduling (spec 011); scoring (evals).

## Assumptions
- `inputs.tz` is a valid IANA name. Times are compared by clock value only, not by date.
- Checkpoints (raw task and event text) are pruned only when a new run starts; a run already deleted cannot be resumed.

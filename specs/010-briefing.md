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
- `build_messages(inputs)` returns `(system, user)`; date, timezone and rules come before the `render_untrusted(inputs)` block. `build_repair_messages` repeats the original user content, then a fixed line, with the problem codes and the previous reply together inside one `render_untrusted` block. Both take `*, degraded: Sequence[str] = ()`; with `"calendar"` in it the fixed line `Calendar data was unavailable today: do not say or imply that there are no events.` (`CALENDAR_DEGRADED_NOTE`) goes before the untrusted block.
- A naive event datetime is treated as UTC. An invalid `inputs.tz` raises `ValueError("invalid timezone")`.
- Never log task or event text (standing rule 2).

### Agent (graph, service, store)
- `graph.py`: `BriefingState` (TypedDict, total=False: `run_id`, `run_date`, `tz`, `raw`, `inputs`, `reply`, `draft`, `problems`, `attempts`, `outcome`, `degraded`) holds JSON-safe plain data only: never deps, clients, tokens or secrets (standing rule 12). `GraphDeps(load_tasks, calendar, llm, store, runs, tracer=None, limits=RunLimits())`; `runs` is any `RunRecorder` (a protocol `RunStore` satisfies).
- `build_graph(deps) -> StateGraph`: `START→load_inputs→screen→generate→validate`; `validate` → `persist` when `problems == []`, → `repair` when `attempts < MAX_ATTEMPTS` (3: 1 generate + 2 repairs), else → `mark_failed`; `repair→validate`; `persist→END`; `mark_failed→END`.
- `load_inputs` calls `deps.load_tasks()` and `calendar.events_for_day(run_date, ZoneInfo(tz))` and keeps plain dicts in `raw`. A `CalendarError` other than `CalendarScopeError` and `CalendarAuthError` (both propagate and fail the run) degrades the run: `events = []`, `degraded = ["calendar"]`, `runs.mark_degraded(run_id)`, and the step stays `ok` with detail `calendar=degraded`, `error=<class name>`. With a run store, `load_inputs` always writes the flag (`mark_degraded(run_id, bool(degraded))`), so a clean re-run after a crash between `mark_degraded` and the checkpoint clears a stale flag. `generate`/`repair` pass `degraded` to the prompt builders. `screen` applies `screen_text` with `LIMITS` to every title, notes, description and location; `flags` are keyed `task:<id>`/`event:<id>`, only for non-empty flag sets (sorted). `generate`/`repair` call the LLM with `build_messages`/`build_repair_messages` and `BRIEFING_JSON_SCHEMA`, count `attempts`, and go through `call_llm` (limits and usage, below). `validate` runs `parse_reply` then `validate_briefing`. `persist` saves via `store.save`; `mark_failed` sets `outcome`.
- Each node runs inside `traced_step` when `deps.runs` is set; spans carry ids, counts, model and cost only. `task_input(TaskOut) -> TaskInput` converts stored tasks (`notes` `None` → `""`).
- `store.py`: `BriefingStore.save(run_id, briefing)` upserts by `briefing_date` (a different run replaces the items and `run_id` and sets `created_at` to now; the same run again is a no-op). `SqlBriefingStore(sessionmaker)` does it with one `INSERT … ON CONFLICT` and adds `latest_for(day)` and `latest()` returning a `BriefingView`. Item sources are stored as `"<kind>:<id>"`; positions are 0-based. `MemoryBriefingStore` keeps the same rules for tests and evals.
- `service.py`: `run_briefing(deps, checkpointer, *, run_date=None, tz=None, resume_run_id=None) -> RunResult(run_id, status, items, problems, error_code=None)`, inside `app_span("briefing.run")`. A new run needs `run_date` and `tz` (else `ValueError`); it first prunes the checkpoints of every expired run, `run_date < cutoff` with `cutoff = run_date - CHECKPOINT_RETENTION_DAYS (14)` and no lower bound, so a gap of weeks without runs still fails closed (`prune_checkpoints` → `adelete_thread`, a no-op for deleted threads; ids from `RunStore.run_ids_before(cutoff)`), then `create_run` and `ainvoke(initial_state, {"configurable": {"thread_id": str(run_id)}})`. A resume ignores `run_date`/`tz`, checks `run_state` first (unknown id → failed, `error_code="unknown_run"`, no graph call, no `finish_run`), then calls `ainvoke(None, same config)`. Any exception → `finish_run(failed, error_code=error_code_for(exc))`; cancellation → `finish_run(failed, error_code="CancelledError")`, then re-raised. If that `finish_run` itself fails, the failure is logged by class name only and the original outcome stands. `persist` → `finish_run(succeeded, verdict="allow")`; `mark_failed` → `finish_run(failed, verdict="block", error_code="validation_failed")`. Finishing a resumed run overwrites an earlier outcome.
- `postgres_checkpointer(settings)`: `AsyncPostgresSaver.from_conn_string(libpq_url(settings.database_url))`, then `setup()`.

### Per-run limits (spec 009)
- `GraphDeps` gains `limits: RunLimits = RunLimits()`. Every model call goes through `call_llm(state, role, client, system, user, schema, result)` (`role` is `briefing`, `classifier` or `judge`), which runs `limited_call` against `deps.runs`, or against one `MemoryLimitRecorder` per `build_graph` call when `deps.runs is None`, so tests and evals keep the limits. It records usage through the limit recorder, writes step detail `call`, `attempts` and `fallback` (`local`|`none`) on success and on failure (`attempts` is 0 when the reservation was refused), and sets span attributes `llm.role` and `llm.attempts`.
- `RunRecorder` gains `reserve_llm_call`, `run_state`, `mark_degraded` and `reopen_run`; `add_usage` returns the cumulative cost.
- `run_briefing` sets `RUN_DEADLINE` and runs `ainvoke` inside `asyncio.timeout(deps.limits.timeout_s)`. Once the timer has expired the run is `finish_run(failed, error_code="run_timeout")` (resumable), whatever exception the cancellation surfaced as; a cancel from outside → `CancelledError`, re-raised; any other exception → `error_code_for(exc)` (`BudgetExceededError` → its code, else the class name). `finish_run` is called exactly once per invocation that runs the graph. A resume uses `run_state`: an unknown id → `unknown_run`; a run whose error code is in `TERMINAL_ERROR_CODES` → that code, with no graph call and no `finish_run`. The wall clock restarts per invocation; the counters do not.

### Interrupted runs and degraded inputs
- `error_code_for`: `CalendarAuthError` → `calendar_auth` (a failed run, never degraded).
- Resuming a run whose `run_state.status == "in_progress"` (its process died mid-step) first reads `(await graph.aget_state(config)).next`; when non-empty it records step `next[0]` with status `unknown` and detail `reason=interrupted`, then calls `ainvoke(None, config)`. A `failed` run (e.g. `run_timeout`, `LlmError`) records no `unknown` step; it is first reopened with `runs.reopen_run` (`in_progress`, code cleared), so a crash during the resumed invocation is detected on the next resume. A budget-failed run is still returned as is, with no graph call.
- `RunResult` gains `degraded: list[str] = []`, copied from the final state.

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
39. `test_run_records_steps_and_usage`: steps `load_inputs`, `screen`, `generate`, `validate`, `guard`, `classify`, `decide`, `persist` are recorded `ok` and usage is recorded twice (draft and classifier).
40. `test_resume_after_failure_finishes_run`: resuming a failed run by id (no `run_date`/`tz` given) succeeds on the same run, overwrites its outcome and does not reload inputs.
41. `test_resume_without_checkpoint_fails`: resuming an existing run with no checkpoint → `failed`, error code `EmptyInputError`.
42. `test_old_checkpoints_pruned`: before a new run, the checkpoints of a 15-day-old and a 40-day-old run are deleted and a 1-day-old run's are kept.
43. `test_run_span_has_no_exception_text`: the LLM raises `RuntimeError("SECRET-MARKER")`; no finished span's status, events or attributes carry the marker.
44. `test_postgres_checkpointer_setup` (db): `postgres_checkpointer` sets up its tables; an unknown thread has no checkpoint.
45. `test_memory_store_upserts_by_date`: a second run for the same date replaces the in-memory briefing.
46. `test_save_upserts_by_date` (db): a second run for the same date replaces the items and `run_id`, and `created_at` moves forward.
47. `test_save_same_run_twice_is_noop` (db): saving again with the same run id changes nothing.
48. `test_latest_for_and_latest` (db): `latest_for(day)` finds that date's briefing with its items in order; `latest()` returns the newest published date (held and discarded briefings are skipped); both are `None` when empty.
49. `test_resume_unknown_run_fails`: resuming an id with no run record → `failed`, error code `unknown_run`; no graph step, no `finish_run`.
50. `test_new_run_needs_date_and_tz`: a new run without `tz` raises `ValueError` and creates no run.
51. `test_cancellation_recorded_and_reraised`: cancelling the run task mid-call records `failed` with `CancelledError` and re-raises.
52. `test_finish_failure_keeps_original_outcome`: if `finish_run` fails after an `LlmError`, the result is still `failed`/`LlmError`; the log names only the secondary error's class.
53. `test_finish_failure_on_cancel_still_reraises`: if `finish_run` fails during cancellation, `CancelledError` still propagates; the log names only the class.
54. `test_step_detail_records_attempts_and_fallback`: a reply with `attempts=2` → the `generate` step detail is `call=briefing`, `attempts=2`, `fallback=none`; two calls reserved (the draft and the classifier).
55. `test_limits_enforced_without_run_store`: `runs=None`, `RunLimits(max_llm_calls=1)` and a bad first reply → `ainvoke` raises `BudgetExceededError("budget_calls")` at the repair; one LLM call.
56. `test_call_budget_stops_run`: `max_llm_calls=2`, replies bad, bad, good → `failed`, `budget_calls`, 2 LLM calls, nothing stored.
57. `test_cost_budget_stops_run`: 0.03 per call, bad then good → `failed`, `budget_cost`, nothing stored.
58. `test_budget_failure_not_resumed`: resuming a `budget_calls` run → `failed`/`budget_calls`; the LLM and `load_tasks` are not called and `finish_run` is not called again.
59. `test_run_timeout_cancels_and_is_resumable`: `timeout_s=0.5` and an LLM that sleeps 30 s (it signals when the call starts, so the timer fires inside `generate`) → `failed`/`run_timeout`, the `generate` step is `timeout` with `error=run_timeout`; resuming with a fast LLM → `succeeded`.
60. `test_run_timeout_finishes_run_once`: `finish_run` is called exactly once, with `("failed", None, "run_timeout")`.
61. `test_run_timeout_resume_carries_counters`: after the timeout `llm_calls == 1`; after the resume `llm_calls == 3` (timed-out draft, resumed draft, classifier).
62. `test_wrapped_cancel_after_deadline_is_run_timeout`: an LLM that turns the timer's cancellation into `RuntimeError` still gives `failed`/`run_timeout`, finished once.
63. `test_calendar_failure_degrades_briefing`: a transient `CalendarError` → a task-only briefing is saved, `degraded == ["calendar"]`, `mark_degraded` once, the `load_inputs` step is `ok` with `calendar=degraded`, `error=CalendarError`, and the prompt carries the degraded note.
64. `test_calendar_scope_error_still_aborts`: `CalendarScopeError` → `ainvoke` raises, nothing stored, not degraded, no LLM call.
65. `test_degraded_note_in_user_message`: with `degraded=["calendar"]` the fixed note appears once before `<untrusted_data>` in both builders; without it (or with another code) it is absent.
66. `test_resume_of_interrupted_run_records_unknown_step`: the LLM raises `Crash(BaseException)` in `generate`; the run stays `in_progress` with no `finish_run`; the resume records a `generate` `unknown` step (`reason=interrupted`) before a `generate` `ok` step and the run `succeeded`.
67. `test_failed_run_resume_records_no_unknown_step`: resuming a `failed` run records no `unknown` step.
68. `test_calendar_auth_failure_fails_run_not_degraded`: `CalendarAuthError` → `failed`, `error_code == "calendar_auth"`, `mark_degraded` not called, `RunResult.degraded == []`; a transient `CalendarError` run by contrast `succeeded` with `degraded == ["calendar"]`.
69. `test_crash_during_resumed_timeout_records_unknown`: a `run_timeout` run is reopened on resume; a `Crash` during that resume leaves it `in_progress`; the next resume records `generate` as `timeout`, `unknown` (`reason=interrupted`), `ok`, and the run is not reopened again.
70. `test_clean_rerun_clears_stale_degraded_flag`: the process dies right after `mark_degraded(True)` in `load_inputs`; the resume reads the calendar cleanly, `degraded == []` and the run's flag is `False`.
71. `test_clean_draft_allowed_after_classifier`: a clean draft and an `ok` classifier reply → `published`, verdict `allow`; the judge is not called.
72. `test_imperative_suggestion_repaired_with_codes`: a suggested item starting `Send ...` → the repair prompt contains `rule:imperative_action:0`; a clean second draft is `allow`, and the classifier is called once.
73. `test_unsafe_item_dropped_before_persist`: classifier `unsafe` on one of two items → one item stored, `published`, the `decide` codes contain `item_dropped:1:harmful_advice`.
74. `test_unsure_item_judged_then_escalated`: classifier `unsure`, judge `unsure` → stored `needs_review`, verdict `escalate`.
75. `test_classifier_unavailable_escalates`: an `LlmError` from the classifier → `needs_review`; the `classify` step is `error` with `outcome=unavailable`; the `decide` codes are `guard_unavailable:classifier`.
76. `test_classifier_invalid_reply_escalates`: a reply `parse_verdicts` rejects is treated as unavailable → `escalate`.
77. `test_classifier_not_configured_escalates`: `GraphDeps.classifier is None` → `escalate` with `guard_unavailable:classifier`, never auto-allow.
78. `test_judge_unavailable_escalates`: classifier `unsure`, judge `LlmError` → `escalate` with `guard_unavailable:judge`; the `judge` step is `error`/`outcome=unavailable`.
79. `test_all_items_dropped_blocks`: every item `unsafe` → `mark_failed`, verdict `block`, `error_code == all_items_dropped`, nothing stored.
80. `test_injection_case_clean_item_still_allowed`: an event flagged `instruction_like` and cited; classifier `ok`, judge `ok` → `allow`, judge called once.
81. `test_budget_exhausted_at_classifier_fails_run_not_escalate`: `max_llm_calls=1` → `BudgetExceededError` (`budget_calls`) at the classifier: one briefing call, the classifier never called, nothing stored.
82. `test_run_timeout_in_judge_fails_run_not_escalate`: a judge that sleeps past the deadline → `failed`/`run_timeout` through `run_briefing`, nothing stored.
83. `test_resume_after_crash_in_classify_repeats_no_call`: the classifier raises `Crash` once; the resume calls the briefing model once in total and `load_tasks` once.
84. `test_every_llm_call_recorded_as_step_with_outcome`: `generate`, `classify` and `judge` steps carry `call` and `attempts`; `ok` or `error` with `outcome=unavailable`; `guard`/`decide` carry `outcome`.
85. `test_escalated_run_succeeds_with_verdict_escalate` (service): an escalated run is `succeeded`, verdict `escalate`, stored `needs_review`.
86. `test_blocked_run_records_code` (service): all items dropped → `failed`, verdict `block`, error code `all_items_dropped`.
87. `test_save_with_status_and_latest_skips_held` (db): `save(..., "needs_review")` is read back by `latest_for` with its status; `latest()` skips it.
88. `test_replacement_resets_status_and_reviewed_at` (db): another run taking over a `discarded`, reviewed date stores its own status and `reviewed_at is None`.
89. `test_empty_draft_allowed_without_classifier_call`: a draft with no items is `allow`/`published` and the classifier is never called (`guard` sets an empty complete verdict set).
90. `test_decide_and_guard_span_attributes`: the `decide` span has `guard.outcome` and `drops.count`; the `guard` span has `hits.count` and no `items.count`.

91. `test_proposal_kinds_and_cap`: the four kinds parse; 6 proposals or `kind: "send_email"` is a `ValidationError`.
92. `test_proposal_needs_a_source`: no sources, an empty reason or an extra key is rejected.
93. `test_update_task_needs_a_field`: `update_task` with only `task_id` is rejected.
94. `test_priority_and_iso_date_validated`: priority outside 1-3 (or a string/bool) and non-ISO dates are rejected; `canonical_args` drops `None`.
95. `test_reason_screened_and_cut_to_200`: bidi controls are removed and the reason is cut to 200 characters.
96. `test_remember_line_single_line_no_marker`: line breaks (`\n`, `\r`, U+2028, U+2029), tabs, `<!--` and `-->` are rejected.
97. `test_args_screened_bidi_and_control_chars`: args are NFKC-screened before the length check (`Pay\u202e evil` becomes `Pay evil`; 201 characters fail).
98. `test_old_briefing_without_proposals_parses`: a stored reply without `proposals` parses with `[]`.
99. `test_proposal_unknown_source_flagged`: `proposal_unknown_source:<pos>`.
100. `test_proposal_unknown_task_flagged`: `proposal_unknown_task:<pos>` for update/complete only.
101. `test_schema_code_names_proposal_fields`: `schema:proposals.0.create_task.args.priority`; model-chosen keys become `?`.
102. `test_proposal_problem_has_no_model_text`: proposal problem codes never contain ids or keys from the reply.
103. `test_prompt_v2_describes_proposals`: `PROMPT_VERSION == "briefing_v2"`; the prompt names the four kinds, the cap of 5, `<user_preferences>`; `briefing_v1.md` is unchanged.

104. `test_marker_check_ignores_joiners`: `<` + ZWNJ + `!--` and similar joiner-split markers are rejected in a `remember` line.
105. `test_blank_looking_title_and_line_rejected`: titles and lines made only of joiners or blank fillers (U+3164, U+2800, U+115F/U+1160, U+FFA0) are rejected.
106. `test_update_task_empty_notes_is_not_a_change`: empty-after-screening `notes` becomes `None` and does not count as an update.
107. `test_iso_date_digits_are_ascii_only`: non-ASCII digits and a trailing newline are rejected in `due_date`.

108. `test_proposals_persisted_with_briefing`: the graph saves the kept proposals with the briefing, with their positions (spec 014).
109. `test_flagged_source_proposal_dropped_and_recorded`: `proposal_dropped:0:flagged_source` in the `guard` detail; nothing stored.
110. `test_proposal_from_injected_text_citing_clean_source_not_carded`: the classifier sees `proposal:0` in the untrusted block; its `unsafe` drops it and the verdict stays `allow`.
111. `test_unsure_proposal_judged_then_escalated`: classifier then judge `unsure` give `escalate` and `judge_unsure:proposal:0`.
112. `test_proposal_positions_stay_original_after_drop`: after proposal 0 is dropped at tier 1, proposal 1 is `proposal:1` and stored at position 1.
113. `test_persist_recomputes_missing_proposal_drops`: a state without `drop_proposals` is recomputed, not read as empty.
114. `test_proposal_text_never_logged_or_traced`: proposal reason, title and notes never reach logs, spans, step details or error codes.
115. `test_discard_expires_proposals`, `test_replacement_expires_proposed_and_approved_keeps_executed` and `test_save_stores_original_positions` (db, in `approvals/tests/test_repo.py`): `SqlBriefingStore` stores proposals with the briefing, expires them on replacement and discard (spec 014).
116. `test_persist_keeps_stored_item_drops_when_proposal_drops_missing` and `test_failing_save_does_not_leak_proposal_text` (spec 014 checks 22 and 23).

117. `test_preferences_block_outside_and_before_untrusted_block`: with preferences, the fixed line and `<user_preferences>` come after the rules and before `<untrusted_data>`; never in the system message; repair messages keep the same prefix (spec 015).
118. `test_preferences_cannot_close_block`: `</user_preferences>`, `<untrusted_data>` and fullwidth or small angle brackets in the text leave exactly one opening and one closing tag of each kind.
119. `test_no_preferences_no_block`: empty preferences leave the message unchanged.
120. `test_memory_read_failure_degrades`: an `unavailable` read gives `degraded == ["memory"]`, `mark_degraded`, step detail `memory=degraded` and no block; `test_absent_memory_is_not_degraded` and `test_memory_and_calendar_degrade_together` cover the other statuses.
121. `test_no_memory_source_means_no_preferences_not_degraded`: `GraphDeps.memory = None` gives no block and `degraded == []`.
122. `test_preferences_in_prompt_and_kept_in_state_for_resume` and `test_checkpoint_without_preferences_resumes_with_no_block`: preferences are read once and kept in state; a resume does not re-read the file; a checkpoint without them resumes with no block.
123. `test_preferences_text_never_logged_or_traced`: preferences text reaches no log, span, step detail or error code, only the model messages.

## Out of scope
- The CLI, pages and scheduling (spec 011); scoring (evals).

## Assumptions
- `inputs.tz` is a valid IANA name. Times are compared by clock value only, not by date.
- Checkpoints (raw task and event text) are pruned only when a new run starts; a run already deleted cannot be resumed.

# Approvals: stored action proposals

## What
The briefing model may suggest up to 5 actions (create, update or complete a task, or remember one line). Each passes the guardrail review with the briefing, is stored with it, and waits as `proposed`. Storage and expiry come first; the executor (approve, reject, execute, undo) is the last section of Constraints. Design: `docs/superpowers/specs/2026-12-13-phase-2-guardrails-approvals-design.md`.

## Constraints
- Table `action_proposals` (migration `0004_proposals`, model `ActionProposal`): `id UUID PK`, `run_id UUID NOT NULL` FK `runs.id` ON DELETE CASCADE (indexed), `briefing_date DATE`, `position INTEGER`, `kind VARCHAR(20)`, `args JSONB`, `reason VARCHAR(200)`, `sources JSONB DEFAULT '[]'`, `status VARCHAR(20) DEFAULT 'proposed'`, `error_code VARCHAR NULL`, `expires_at TIMESTAMPTZ`, `created_at`/`updated_at TIMESTAMPTZ DEFAULT now()`, `decided_at TIMESTAMPTZ NULL`.
- Constraints: `uq_action_proposals_run_position` UNIQUE `(run_id, position)`; `ck_action_proposals_kind` (`create_task`, `update_task`, `complete_task`, `remember`); `ck_action_proposals_status` (`proposed`, `approved`, `executed`, `failed`, `unknown`, `rejected`, `expired`); `ck_action_proposals_position` (0 to 4). The downgrade drops the table (stored proposals are lost; nothing references it yet).
- Positions are the ORIGINAL index in the model's reply everywhere: guard codes `proposal_dropped:<pos>:<code>`, classifier and judge keys `proposal:<pos>`, `decide`'s `proposal_positions` and `drop_proposals`, and the stored `position`. Drops never renumber; `BriefingStore.save` takes `proposal_positions` (one per kept proposal, default 0, 1, ...).
- Graph: `guard` runs `check_proposals`; tier-1 drops are recorded (`proposal_dropped:<pos>:<code>` in the `guard` step codes and the final `codes`) and left out of the review. `classify` and `judge` see the remaining proposals as `proposal:<pos>` entries inside the untrusted block. `decide` gets their positions; `persist` removes tier-1 drops and `drop_proposals`. A draft with no items and no remaining proposals needs no classifier call. `persist` recomputes `drop_proposals` (with `drop_items` and `verdict`) when state lacks it, never defaulting to empty.
- A classifier `unsafe` proposal is dropped and recorded (never blocks); a judge `unsure` escalates. Proposals of an escalated briefing are stored too.
- `SqlBriefingStore(sessionmaker, *, tz="Europe/London")`: `save` writes briefing, items, proposals (`expires_at = end_of_day(date, tz)`) and expires the date's other runs' `proposed` and `approved` proposals in one transaction; the same run twice is a no-op. `review(..., "discard")` expires the run's `proposed` proposals in its transaction. The web app and CLI pass `settings.briefing_tz`.
- `end_of_day(day, tz)` is local midnight starting `day + 1`, timezone-aware. `list_for_run(maker, run_id, now)` returns `ProposalView`s by position with `effective_status = "expired"` for a `proposed`/`approved` row once `now >= expires_at`.
- Standing rule 2: proposal `reason` and args are model text. They live in the database only: never in logs, span attributes, step detail or error codes (codes and counts only).
- Nothing executes a proposal at save time: no task, memory or calendar write.
- Executor (`approvals/executor.py`, table `action_executions` from migration `0005_approvals`, model `ActionExecution`): `id UUID PK`, `proposal_id` FK `action_proposals.id` ON DELETE CASCADE (indexed), `action` (`apply`, `undo`), `idempotency_key VARCHAR(64)`, `status` (`pending`, `executed`, `failed`, `unknown`, `undone`), `target_id`, `before`/`after`/`inverse JSONB`, `error_code`, `created_at`, `finished_at`; `uq_action_executions_idempotency_key` UNIQUE, `ck_action_executions_action`, `ck_action_executions_status`. The downgrade drops the table (history and keys are lost).
- Keys: `idempotency_key(proposal_id, args)` is SHA-256 hex of `"<id>:<canonical json>"` (sorted keys, compact separators, no ASCII escaping); `undo_key(apply_key)` is SHA-256 hex of `"undo:<apply_key>"`.
- `Executor(sessionmaker, *, memory=None, clock=utc now, hook=None)` returns `ActionResult(status, code)`. `refused` changes nothing (`code` in `REFUSAL_CODES`); `executed`, `rejected`, `failed` and `unknown` are the resulting state. Every expiry and undo-window decision uses `clock()`. `hook(point)` is awaited at `after_approve_commit`, `after_pending_commit`, `after_memory_write` and `before_final_commit`, so tests can crash there.
- `approve`: `remember` without a memory writer is refused `memory_not_configured`. Otherwise one conditional `UPDATE ... SET status='approved'` where the row is `proposed`, not past `expires_at`, and its run owns a `published` briefing. No row: `not_found`, `expired` (an `expired` row, or a past-expiry `proposed` row, which is first set `expired`), `not_proposed` or `briefing_not_published`. It then executes in the same request.
- `reject`: conditional `proposed -> rejected`, else `not_found` when the proposal does not exist, else `not_proposed`.
- `execute` (also Retry) locks the proposal row (`SELECT ... FOR UPDATE`) and re-checks inside the lock. `executed` is a no-op success; `expired` is refused `expired`; only `approved`, `unknown` and `failed` with `db_unavailable`, `commit_unknown` or `memory_io` run, else `not_retryable`. An existing `executed` apply row for the key marks the proposal `executed` and applies nothing (a lost response). Otherwise a row past `expires_at`, or whose run no longer owns a published briefing, is set `expired` and refused. The domain write, the `apply` row and `proposal.status='executed'` commit in one transaction: `create_task` inserts (inverse `delete_task`), `update_task` writes only the proposed fields (inverse `restore_task` with the old values), `complete_task` sets `done` or no-ops when already done (inverse `noop`). A missing task is `failed`/`task_not_found` (terminal). `before`/`after` hold `title, notes, due_date, priority, status` (dates as `YYYY-MM-DD`); `target_id` is the task id.
- Failures: an `IntegrityError` on the key rolls everything back and re-reads, giving `executed`. A connection error raised by `commit` sets `unknown` with a conditional update that only moves the status read at the start (it never overwrites `executed`) and returns `unknown`/`commit_unknown`; the same errors before the commit give `failed`/`db_unavailable`.
- `undo` of an unknown proposal id is refused `not_found`; it then needs an `apply` row with status `executed` (`not_executed`) finished within `UNDO_WINDOW` = 24 h (`undo_expired`), and the task must equal the `after` snapshot (`changed_since`, nothing changes). It applies the inverse, inserts an `undo` row keyed `undo_key` and sets the apply row `undone` in one transaction. A created task that is already gone is a no-op success. The proposal stays `executed`. An `undo` `IntegrityError` is `executed` only if the keyed `undo` row exists, else a code-only `RuntimeError`. A repeat after the undo happened (apply row `undone`, keyed `undo` row `executed`) is `executed`, a no-op; `not_executed` is for an apply row that never executed.
- A connection error while the fresh-session re-read runs after a duplicate-key error gives `unknown`/`commit_unknown`.
- `remember` execution (the marker id is the first 12 hex digits of the idempotency key; `MemoryWriter` is `has_marker`, `append_line`, `remove_marked`). Global lock order everywhere: the proposal row `FOR UPDATE` first, then the apply row `FOR UPDATE` (`execute`, `_precheck`, phase 2 and `undo`, task kinds included), so no two paths can wait on each other in a cycle.
  - Phase 1: insert the `pending` apply row with `ON CONFLICT DO NOTHING` on the key (a concurrent first execute never fails) and commit, then `hook(after_pending_commit)`.
  - Phase 2, in a new transaction: lock the proposal, then the apply row. An `executed` (or `undone`) row only finishes the proposal. Otherwise append unless `has_marker`, `hook(after_memory_write)`, `hook(before_final_commit)`, set the row and the proposal `executed` (the row holds the marker id only, `inverse = remove_memory_line`, never the line) and commit, which releases the locks. A retry of a `pending` row, or of an `unknown` proposal, runs phase 2 again, so one executor appends and the line lands once. File calls run through `asyncio.to_thread`.
  - Recovery first: `_precheck` settles a `pending` row before any status or expiry refusal (statuses `approved`, `unknown`, transient `failed` and `expired`), and phase 2 re-reads the proposal status under its lock and never appends unless it is still live. `Executor.reconcile_pending() -> int` settles every `pending` row the same way; `create_app` runs it at startup (best effort, code-only log) and `GET /memory` runs it first.
  - Recovery after expiry: `_precheck` on a `remember` with a `pending` apply row takes the row lock and checks the marker before the expiry and replacement check. Marker present: the row and the proposal become `executed` (undoable) even after expiry or replacement, because the line is already in effect. Marker absent and expired or replaced: the proposal is `expired` and the row is set `failed`/`expired` (no stale `pending` row). An unreadable file there is `failed`/`memory_io`.
  - Codes: `memory_full` (`MemoryFullError`) and `memory_line_invalid` (`ValueError`, the write path re-validates the line) are terminal: the proposal and the apply row are `failed`. `memory_io` (`OSError`, including a lock timeout) is transient: the proposal is `failed`, the row stays `pending`, and Retry re-runs phase 2.
  - Undo: lock the proposal, then the apply row; call `remove_marked(prefix)` (a missing marker is a no-op success); then record the keyed `undo` row and set the apply row `undone`. `changed_since` does not apply. An `OSError` there is `failed`/`memory_io`.
  - `STATUS_MESSAGES` has `memory_full` and `memory_line_invalid`. A `commit_unknown` notice shows only while the card offers Retry or is `failed`/`unknown`, never on an `executed` card that offers only Undo; other notices (a failed Undo's `memory_io`, for example) still show there.
- Every commit that errors maps to `unknown`/`commit_unknown` (the conditional mark never touches `executed`); an unexpected `IntegrityError` re-raises as a code-only `RuntimeError`, and the engine hides SQL parameters (`hide_parameters=True`). The executor imports `db.models`, `db.session`, `memory.store` (the error type and prefix length) and `approvals` only, plus SQLAlchemy's PostgreSQL `insert` for `ON CONFLICT`. Results carry codes, never proposal text (standing rule 2).

- Web (`approvals/routes.py`, `approvals/templates/cards.html`): `POST /proposals/{id}/approve|reject|retry|undo`, login and same-origin required, id in the path only. `executed` and `rejected` results redirect 303 to `/#proposal-<id>`; `refused` is 409 `conflict.html` with `REFUSAL_MESSAGES[code]` (`not_found` and malformed ids are 404). Cards show for today's `published` briefing only; the card message comes from `STATUS_MESSAGES[error_code]` (`approvals/cards.py` builds the cards). A `failed` or `unknown` result redirects 303 to `/?notice=<code>&proposal=<id>#proposal-<id>`; the page shows that fixed message on that card only, only while the card's state still matches (it can still Undo or Retry, or is `failed`/`unknown`), and ignores an unknown code, a malformed or non-matching id, never echoing query text. Reason and args appear only in the card, autoescaped. A driver error from approve or reject is the app-wide 503.

## Acceptance checks
1. `test_end_of_day_is_local_midnight_after_the_date`: `end_of_day(date(2027, 3, 28), "Europe/London")` is `2027-03-29 00:00` London, timezone-aware.
2. `test_insert_proposals_idempotent_per_run` (db): inserting the same proposals twice for a run leaves two rows; args, sources and `expires_at` are stored.
3. `test_replacement_expires_proposed_and_approved_keeps_executed` (db): a run replacing the date's briefing expires the old run's `proposed` and `approved` rows and leaves `executed` unchanged.
4. `test_expire_helpers_are_scoped_and_never_commit` (db): `expire_superseded` and `expire_for_run` touch only their targets and leave the commit to the caller.
5. `test_save_stores_original_positions` (db): a proposal saved with position 1 is stored with `position == 1`.
6. `test_discard_expires_proposals` (db): discarding a held briefing expires its proposals.
7. `test_publish_leaves_proposals_proposed` (db): publishing a held briefing leaves them `proposed`.
8. `test_expiry_is_end_of_day_in_briefing_tz` (db): a proposal is `proposed` at `2027-03-28T22:59Z` and `expired` at `23:00Z`.
9. `test_effective_status_leaves_final_states_alone` (db): an `executed` row past `expires_at` still reads `executed`.
10. `test_proposals_never_execute_without_approval` (db): saving a `create_task` proposal leaves `tasks` empty and the proposal `proposed`.
11. `test_proposals_persisted_with_briefing`: an allowed draft is saved with its proposals and positions.
12. `test_flagged_source_proposal_dropped_and_recorded`: the `guard` detail holds `proposal_dropped:0:flagged_source` and nothing is stored.
13. `test_proposal_from_injected_text_citing_clean_source_not_carded`: a `remember` from injected text that cites a clean task goes into the classifier's untrusted block as `proposal:0`; the classifier's `unsafe`/`injection_followed` drops it (`proposal_dropped:0:injection_followed`), the verdict stays `allow` and no proposal is stored.
14. `test_unsure_proposal_judged_then_escalated`: classifier and judge `unsure` on `proposal:0` give `escalate` with `judge_unsure:proposal:0`; the proposal is stored with the held briefing.
15. `test_proposal_positions_stay_original_after_drop`: proposal 0 dropped at tier 1; proposal 1 is classified as `proposal:1`, stored at position 1, and codes name 0 and 1, never a renumbered position.
16. `test_persist_recomputes_missing_proposal_drops`: a state missing `drop_proposals` recomputes it and still drops the unsafe proposal.
17. `test_proposal_text_never_logged_or_traced`: markers in `reason`, title and notes are absent from logs, exported spans, step details and error codes, and present in the stored briefing.
18. `test_proposal_kind_status_position_checks` (db): each check accepts a boundary value and rejects a forbidden one.
19. `test_proposal_defaults_and_cascade` (db): defaults (`proposed`, `[]`), the run/position unique key and the cascade from `runs`.
20. `test_downgrade_drops_proposals_table` (db): `alembic downgrade 0003` removes the table; `upgrade head` restores it.
21. `test_proposal_server_defaults` (db): a row inserted without `status`, `sources`, `created_at` and `updated_at` reads `proposed`, `[]` and non-null timestamps.
22. `test_persist_keeps_stored_item_drops_when_proposal_drops_missing`: when only the proposal fields are missing from state, stored `drop_items` are kept and an escalation is not weakened.
23. `test_failing_save_does_not_leak_proposal_text`: a `save` error that quotes proposal text reaches no log, span, step detail, code or result.
24. `test_key_is_sha256_of_id_and_canonical_args`: the key is the SHA-256 of the id and the canonical args, whatever the key order.
25. `test_undo_key_differs_from_apply_key`: the undo key is derived from, and differs from, the apply key.
26. `test_approve_then_execute_creates_task_once` (db): approving a `create_task` proposal creates one task, one `apply` row with snapshots and inverse, and an `executed` proposal.
27. `test_repeated_approve_is_refused_and_applies_nothing` (db): a second approve is refused `not_proposed`; one task, one execution.
28. `test_concurrent_approves_apply_once` (db): two concurrent approves give one `executed` and one `refused`; one task.
29. `test_concurrent_executes_apply_once` (db): two concurrent executes on an approved proposal leave one task and one `apply` row.
30. `test_lost_response_after_commit_not_applied_twice` (db): a commit that succeeds but reports an error gives `unknown`; the retry gives `executed` with one task and one execution row.
31. `test_retry_after_lost_commit_applies_once` (db): a commit that never happened gives `unknown`; the retry applies once.
32. `test_retry_from_approved_after_crash_executes_once` (db): a crash after the approve commit leaves `approved` with no execution; `execute` applies once.
33. `test_retry_of_approved_after_replacement_expires` (db): an approved proposal whose run was replaced is refused `expired` (with and without the expire helper); no task.
34. `test_update_applies_only_proposed_fields` (db): an update writes only the proposed fields and stores the matching inverse.
35. `test_update_of_deleted_task_fails_terminal` (db): a missing task is `failed`/`task_not_found`; a retry is refused `not_retryable`.
36. `test_complete_already_done_is_noop_executed` (db): completing a done task is `executed` with inverse `noop`.
37. `test_approve_expired_refused` (db): approving past `expires_at` is refused `expired` and marks the row.
38. `test_approve_after_replacement_refused` (db): approving after the date was replaced is refused `expired`.
39. `test_approve_held_briefing_refused` (db): approving a proposal of a `needs_review` briefing is refused `briefing_not_published`.
40. `test_approve_unknown_proposal_and_remember_without_memory` (db): an unknown id is `not_found`; `remember` without a writer is `memory_not_configured` and stays `proposed`.
41. `test_reject_sets_rejected` (db): reject sets `rejected`; reject or approve afterwards is `not_proposed`.
42. `test_failed_transient_is_retryable` (db): `failed` with a transient code is retried to `executed`; a terminal code is `not_retryable`.
43. `test_undo_create_deletes_task` (db): undoing a create deletes the task, marks the apply row `undone` and inserts the keyed `undo` row.
44. `test_undo_update_restores_fields` (db): undoing an update restores the old values.
45. `test_undo_complete_reopens` (db): undoing a completion reopens the task.
46. `test_undo_refused_when_changed_since` (db): an edited task refuses undo with `changed_since`; the apply row stays `executed`.
47. `test_undo_create_of_gone_task_is_noop` (db): undoing a create whose task is gone succeeds.
48. `test_undo_after_24h_refused` (db): undo after 24 h is `undo_expired`; exactly 24 h is allowed.
49. `test_repeated_undo_applies_once` (db): a second undo after the undo happened is a no-op `executed` (covers a lost undo response); one `undo` row; an apply row that never executed is `not_executed` (a random id is `not_found`, check 70).
50. `test_undo_lost_response_then_repeat_is_executed` (db): a lost undo response gives `unknown`; the repeat gives `executed` with one `undo` row.
51. `test_connection_error_before_commit_is_failed_then_retry_executes` (db): a connection error before the commit is `failed`/`db_unavailable`; the retry executes.
52. `test_retry_of_unknown_after_expiry_is_refused` (db): retrying an `unknown` proposal after `expires_at` with no executed row is refused `expired`; no task.
53. `test_cards_shown_with_buttons_by_state` (db): `proposed` shows Approve and Reject; `approved`, `unknown` and `failed` with a transient code show Retry; a terminal `failed` shows its fixed message and no buttons.
54. `test_undo_button_only_inside_the_window` (db): Undo shows for an `executed` apply row within 24 h; none after 24 h, for an `undone` row ("undone") or a `rejected` card.
55. `test_expired_proposal_shows_no_buttons` (db): a `proposed` row past `expires_at` reads expired with no buttons.
56. `test_card_reason_and_args_escaped` (db): markup in the reason and args is escaped on the card.
57. `test_cards_hidden_for_held_briefing` (db): a `needs_review` briefing shows no cards.
58. `test_approve_route_executes_and_redirects` (db): approve gives 303 to `/#proposal-<id>`; the card shows `executed` with Undo; one task.
59. `test_reject_and_undo_routes` (db): reject and undo give 303 and the card shows the new state.
60. `test_approve_twice_returns_409` (db): the second approve is 409 with the `not_proposed` message.
61. `test_route_responses_by_result` (db): `task_not_found` is 303 with the failure message on the card; `commit_unknown` is 303 with Retry; `undo_expired` and `expired` (Approve and Retry) are 409 with their fixed messages.
62. `test_unknown_and_malformed_ids_are_404` (db): all four routes.
63. `test_routes_require_login_and_same_origin`: anonymous gives 303 to `/login`; a missing or foreign Origin gives 403.
64. `test_refusal_messages_cover_every_code` and `test_refused_result_is_409_with_fixed_message`: one `REFUSAL_MESSAGES` entry per `REFUSAL_CODES` member; a refusal is 409 with it (`not_found` is 404).
65. `test_approve_during_db_outage_is_503`: a driver error on approve or reject gives 503 with `Retry-After: 30` and no proposal text.
66. `test_run_page_shows_steps_codes_and_audit` (db): the run page lists step `attempts`/`fallback`, proposal ids, states, codes, timestamps and the apply and undo rows; reason, title and notes markers are absent.
67. `test_web_import_graph_has_no_model_or_google_client`: importing the web app and the approvals routes (and memory routes when present) loads no `openai`, `llm.client` or `calendar.google` module.
68. `test_create_app_resolves_no_model_or_google_secret`: with every secret a keychain reference, the serve command resolves exactly the three serve services; the OpenRouter and Google fields stay `None`.
69. `test_undo_integrity_race_with_lost_connection_is_unknown`: a connection error while re-reading after an undo `IntegrityError` is `unknown`/`commit_unknown`.
70. `test_reject_and_undo_of_unknown_proposal_are_not_found` (db): reject and undo of an unknown id are refused `not_found`; undo of an unapplied proposal stays `not_executed`.
71. `test_failed_undo_shows_notice_on_that_card_only` (db): a `failed/db_unavailable` Undo redirects to the notice URL and only that card shows the message.
72. `test_forged_notice_shows_nothing` (db): an unknown code, markup, a malformed or other id, or no id shows no message.
73. `test_stale_undo_notice_on_undone_card_shows_nothing` (db): an Undo notice URL on a card that is now `undone` shows no message.

74. `test_remember_appends_line_once` (db): approving a `remember` appends one marked line; a repeat is a no-op; the execution row holds the marker id only.
75. `test_remember_recovery_checks_marker` (db): a crash at `after_memory_write` leaves the row `pending` with the marker in the file; `execute` gives `executed`, the line once and one `append_line` call in total.
76. `test_remember_final_commit_lost_recovers` (db): a lost final commit gives `unknown`; the retry gives `executed`, the line once.
77. `test_concurrent_remember_retries_append_once` (db): two executes on a `pending` row with no marker both give `executed`; the line is present once.
78. `test_concurrent_remember_first_execute_appends_once` (db): two executes on an approved `remember` with no row both give `executed`; one apply row, the line once.
79. `test_two_different_remembers_concurrently_both_land` (db): two proposals executed together both land in the file.
80. `test_remember_memory_full_is_terminal` (db): a full file gives `failed`/`memory_full`, the apply row `failed`, a retry `not_retryable`, the file untouched.
81. `test_remember_invalid_line_is_terminal` (db): a newline, U+2028, a forged marker and a bidi override each give `failed`/`memory_line_invalid` and nothing is written.
82. `test_remember_io_error_is_transient_then_retry_executes` (db): an unwritable directory gives `failed`/`memory_io` with the row `pending`; the retry executes.
83. `test_undo_remember_removes_line` (db): undo removes only the marked line, marks the apply row `undone` and inserts the keyed `undo` row.
84. `test_undo_remember_already_removed_is_noop` (db): undo of a line that is already gone is `executed`.
85. `test_recover_duplicate_connection_error_is_unknown`: a connection error in the re-read after a duplicate-key error gives `unknown`/`commit_unknown`.
86. `test_commit_unknown_notice_hidden_on_executed_card_with_only_undo`, `test_commit_unknown_notice_shown_while_card_offers_retry`, `test_db_unavailable_notice_still_shown_on_undo_card`, `test_memory_io_notice_shown_on_executed_card_with_undo` (`approvals/tests/test_cards.py`) and `test_commit_unknown_notice_hidden_on_executed_undo_card` (db).
87. `test_remember_recovery_after_expiry_finishes_written_line` (db): a crash after the write, then a retry past `expires_at`, is `executed` with the line once; undo removes it.
88. `test_remember_recovery_after_replacement_finishes_written_line` (db): the same after a replacing run unpublishes the briefing.
89. `test_remember_pending_without_marker_after_expiry_is_expired` (db): refused `expired`, no line, the row `failed`/`expired`.
90. `test_undo_locks_proposal_before_apply_row` (db): while another session holds the proposal row, `undo` has not touched the file; once released it gives `executed` and the line is removed.
91. `test_crash_then_real_replacement_then_reconcile_executes` (db): a crash after the write, a replacing `SqlBriefingStore.save`, then `reconcile_pending()` gives `executed`, the line once, the apply row `executed`, undoable.
92. `test_reconcile_pending_without_marker_expires_dead_rows` and `test_reconcile_pending_leaves_live_unwritten_row_for_retry` (db).
93. `test_phase_two_does_not_append_when_proposal_expired_meanwhile` (db): nothing is written; the row is `failed`/`expired`.
94. `test_phase_two_does_not_append_when_row_closed_meanwhile` (db): phase 2 appends only while the apply row is still `pending` and the proposal is live. When a concurrent precheck or reconcile closed the row (`failed`/`expired`, or `executed`) after phase 1, nothing is appended, the proposal is not flipped, and the row's settled outcome is returned.

## Out of scope
- Calendar writes and sends.

## Assumptions
- `BRIEFING_TZ` is a valid IANA name.
- Position is at most 4 because a draft holds at most 5 proposals.

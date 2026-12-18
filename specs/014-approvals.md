# Approvals: stored action proposals

## What
The briefing model may suggest up to 5 actions (create, update or complete a task, or remember one line). Each passes the guardrail review with the briefing, is stored with it, and waits as `proposed`. Nothing here runs a proposal: approving and executing come in later tasks. This spec covers storage and expiry. Design: `docs/superpowers/specs/2026-12-13-phase-2-guardrails-approvals-design.md`.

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

## Out of scope
- Approving, rejecting, executing and undoing proposals, and their cards (later tasks).
- The `memory` writer.

## Assumptions
- `BRIEFING_TZ` is a valid IANA name.
- Position is at most 4 because a draft holds at most 5 proposals.

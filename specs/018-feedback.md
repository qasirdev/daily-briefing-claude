# Item feedback

## What
A thumbs up or down on each item of today's published briefing, so the owner can see which items were useful. Counts show on the run history and run pages. `feedback export` writes the votes to local files, and the `eval-writer` plugin skill turns the codes-only file into a draft golden eval case. Votes never change prompts automatically.

## Constraints
- Table `item_feedback`, keyed `(run_id, position)`, `value` in `up|down`, one current value per item, upserted. `clear` deletes the row. A vote belongs to a run, so a same-date re-run starts with no votes (migration `0006_feedback`, additive, the downgrade drops the table).
- `POST /runs/{run_id}/items/{position}/feedback` needs login and same-origin (standing rule 1), form field `value` in `up|down|clear`. Checks run in this order and a failure changes nothing: invalid value 400; unknown run 404; the run is not the current run of today's `published` briefing 409 (`This briefing changed; reload the page.`, headed `Vote not applied`); position not an item of that briefing 404. Success is 303 to `/#item-<position>`.
- Controls are two submit buttons per item in one small form, shown only on today's published briefing. The visible words are `Useful` and `Not useful`; `aria-pressed` shows the current vote and pressing the pressed button posts `clear`. No JavaScript. Targets are at least 24 px and focus is visible (spec 004 accessibility rules).
- Run pages show counts and positions only, never item text (standing rule 2). Nothing logs or traces item text.
- `feedback export [--date YYYY-MM-DD] [--out DIR]` resolves only `database_url`; the date defaults to today in `BRIEFING_TZ`, the directory to `~/.daily-briefing/feedback/` (mode 0700, files 0600), never the repo. It writes `<date>.jsonl` (`label`, `text`, `sources`, `vote`; real text, for the human only) and `<date>.shape.jsonl` (`label`, `source_kinds` as the sorted unique kinds, each `task` or `event`, any other kind coded `other`, `start_offset_min` as minutes from local midnight to the earliest cited calendar event's start or null, `vote`; no text). Votes on a replaced run of that date export with null content fields, because the current briefing holds the new run's items. The CLI passes fixture event starts only; with `CALENDAR_SOURCE=google` the offset is null because the export holds no Google secret.
- The `eval-writer` skill reads only `*.shape.jsonl` files, text the human types and existing golden cases (invented data), refuses any other path under `~/.daily-briefing/`, never runs `cli feedback export`, queries the database or opens the app, writes only `backend/app/features/evals/drafts/<slug>.yaml` drafts (git-ignored, never loaded by `make check` or `make eval`; the human moves a finished one into `golden/`) marked `# draft: human to finish` with invented `Example ...` names and `example.com` URLs, and never commits them (amended by spec 021, carries E1/E2).

## Acceptance checks
1. `test_vote_route_redirects_and_marks_pressed`: a vote gives 303 to `/#item-<position>`, the page then shows that button `aria-pressed="true"` with value `clear`, and `down` replaces `up`, `clear` removes it.
2. `test_vote_on_replaced_run_is_409`: a vote on a run that is not the current run, or on a held briefing, gives 409 with the fixed text under the heading `Vote not applied` and stores nothing.
3. `test_vote_validation_order_and_unchanged_state`: a bad value 400 (before any lookup), an unknown or malformed run 404, a position outside the items 404, a non-current run 409 before a bad position; no response holds item text and nothing is stored.
4. `test_vote_requires_login_and_same_origin`: anonymous gives 303 to `/login`; a missing or foreign Origin gives 403.
5. `test_controls_hidden_unless_current_published_briefing`: no controls on a held briefing; two forms for two items on a published one.
6. `test_run_pages_show_feedback_counts`: `/runs` has a Feedback column and `/runs/<id>` the counts and voted positions, no item text.
7. `test_vote_upsert_and_clear` (db): upsert replaces, `clear` deletes (twice is a no-op), deleting the run deletes its votes.
8. `test_feedback_resets_on_same_date_rerun` (db): a new run id has no votes and the old run keeps its votes.
9. `test_counts_for_runs_groups_in_one_query` (db): counts per run, `(0, 0)` for none, `{}` for no ids.
10. `test_feedback_check_constraints` (db): the value and position checks and the primary key.
11. `test_export_writes_text_and_shape_files` (db): both files, the documented fields, modes 0700 and 0600, in `tmp_path`.
12. `test_votes_on_a_replaced_run_export_with_null_content` (db): null content for a replaced run.
13. `test_start_offset_is_minutes_from_local_midnight`: the offset rule.
14. `test_shape_file_has_no_text` (db): a marker planted in the item text is absent from the shape file and its fields are exactly the four codes.
15. `test_cli_export_uses_the_date_and_out_options`: the CLI options and the `database_url`-only resolve.
16. `test_eval_writer_skill_forbids_real_export_paths`: SKILL.md allows only `.shape.jsonl` files, forbids any other path under `~/.daily-briefing/`, names the drafts path (never the golden dir), the draft marker and invented data, and never commits.
17. `test_vote_on_an_overlong_position_is_404`: a position of 5000 digits (past `int()`'s digit limit) gives the 404 HTML page, never a 500, and stores nothing.
18. `test_export_refuses_a_symlink_at_the_target` (db): a symlink at the target file raises `OSError` (`O_NOFOLLOW`) and the file it points to is unchanged.
19. `test_export_tightens_a_loose_existing_file_before_writing`: an existing 0644 target is 0600 (`fchmod` on the open descriptor) before the writer opens, and 0600 after.
20. `test_shape_kinds_codes_unknown_source_kinds`: `source_kinds` holds only `task`, `event` or the code `other`, never a raw unknown kind.
21. `test_cli_export_defaults_to_today_in_briefing_tz_and_default_dir`: with no options the date is today in `BRIEFING_TZ` and the directory is `export.DEFAULT_OUT_DIR` (patched to `tmp_path` in the test; the home directory is never touched).

## Out of scope
- Changing prompts or evals automatically from votes.
- Voting on a held or older briefing, and free-text comments.
- Exporting votes with Google event times (needs a Google secret).

## Assumptions
- One owner, so no per-user votes.
- Positions are 0-based, as stored; the page shows `item <position + 1>`.

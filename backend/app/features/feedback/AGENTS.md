# feedback

## Purpose
Thumbs up or down per briefing item, so the owner can see what was useful and export the votes for writing eval cases. Spec: `specs/018-feedback.md`.

## Owns
- `store.py`: `set_vote`, `votes_for_run`, `counts_for_runs` (free functions over a sessionmaker), `SqlFeedback` (the object on `app.state.feedback`).
- `routes.py`: `POST /runs/{run_id}/items/{position}/feedback`.
- `export.py`: `export(maker, day, out_dir, *, event_starts, tz)`, `start_offset_min`; CLI `feedback export [--date D] [--out DIR]`.
- Table `item_feedback` (migration `0006_feedback`); the model is in `db.models`. The vote buttons live in `web/templates/briefing.html`, the counts in `runs.html` and `run.html`.

## Contracts
- Keyed `(run_id, position)`, `value` in `up|down`. `set_vote(..., "clear")` deletes the row. Upserts use `ON CONFLICT DO UPDATE`; a repeat is a no-op.
- A vote belongs to a run, so a same-date re-run starts with no votes and the old run keeps its own.
- Route checks in order, each failure leaves the database unchanged: value (400), run (404), run is the current run of today's `published` briefing (409), position exists (404). Success is 303 to `/#item-<position>`.
- `counts_for_runs` is one query for all run ids; runs without votes map to `(0, 0)`.
- Export writes `<day>.jsonl` (label, text, sources, vote; for the human) and `<day>.shape.jsonl` (label, source_kinds, start_offset_min, vote; no text) with dir mode 0700 and files 0600 (`fchmod` on the open descriptor before any write, `O_NOFOLLOW`). `source_kinds` holds only `task`/`event`; any other kind is coded `other`. Votes on a replaced run export with null content fields. `start_offset_min` is null unless the caller passes event starts (the CLI passes fixture events only).
- The CLI resolves only `database_url`. Default output is `~/.daily-briefing/feedback/`; tests pass `tmp_path`.

## Never
- Log, trace or put in a response any item text (standing rule 2); ids, codes and counts only.
- Write the export into the repo, or read anything under `~/.daily-briefing/` while developing.
- Import `openai`, `llm.client` or `calendar.google` here: the web process loads this feature.
- Show item text on the run pages: they show positions and counts only.

## Test command
`uv run pytest backend/app/features/feedback` (db tests need `TEST_DATABASE_URL`)

## Learnings
- None yet.

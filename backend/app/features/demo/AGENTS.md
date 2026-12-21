# demo

## Purpose
Offline demo with invented data, so a stranger can try the app with `make demo`: no accounts, no
keys, no network. Spec: `specs/019-demo.md`.

## Owns
- `guard.py`: `check_demo_settings`, `DemoRefused(code)`, `DEMO_DATABASE_NAME` (`briefing_demo`), `DEMO_ACCESS_TOKEN` (public, documented).
- `seed.py`: `seed(maker, today, *, memory_dir=None, tz)`, `demo_events`/`demo_calendar(today, tz)`, `shift_event`, `DEMO_TASKS`, `FIXTURE_DATE`, `APP_TABLES`.
- `replay.py`: `role_llms(path, *, today=None) -> RoleLlms`, `DEMO_RECORDING`.
- `recordings/today.json`: hand-written replies (briefing, classifier, judge) in the `evals.runner.parse_recording` format, written for `FIXTURE_DATE`.
- Repo root: `Dockerfile`, `.dockerignore`, `deploy/demo/compose.yaml`, `scripts/demo_block.py`, `scripts/stranger_check.py`; CLI `demo seed`, `demo run` in `backend/app/cli.py`.

## Contracts
- Guard order and codes: `keychain_ref` (any field, raw values), `real_secret` (OpenRouter, Google, SMTP, Slack, session secret, or a token other than the demo token), `google_calendar`, `delivery_enabled`, `not_demo_database` (path name not `briefing_demo`, or a `dbname`/`service`/`servicefile`/`options` query key, which libpq would prefer). The message is the code only.
- `check_current_database(session, expected_db)`: the server's `current_database()` must match; `seed` (keyword `expected_db`, default `briefing_demo`) runs it before truncating, `demo run` before any write, `migrate` (demo mode, `cli._check_demo_database`) before upgrading, and `create_app`'s lifespan (demo mode, keyword `expected_db`) at start-up. Tests pass the test database's name.
- With `DEMO_MODE=true`, `run`, `feedback export`, `google-auth` and `eval --live` are refused before any secret is resolved (`<cmd> refused: demo_mode`, exit 2; `cli.refuse_in_demo`).
- Demo commands load settings with `resolve=demo_command_resolve` (`demo_mode_off` first, then `demo_resolve`: the guard on the raw settings, then nothing resolved); `serve`/`migrate` use `demo_resolve` when `DEMO_MODE=true`. `create_app` runs the guard and generates the session secret per start.
- `Settings.memory_path()` is `DEMO_MEMORY_DIR` in demo mode, whatever `MEMORY_DIR` says.
- The seed truncates `APP_TABLES` and LangGraph's `checkpoints`, `checkpoint_blobs`, `checkpoint_writes` (only those that exist) in one statement, then inserts the fixed-id tasks and yesterday's held (`escalate`, `needs_review`) run. Dates are relative to today.
- Fixture events move to today keeping their local wall-clock time in `BRIEFING_TZ`; `role_llms(..., today=)` moves the recording's `FIXTURE_DATE` the same way.
- `demo run` uses `cli.build_deps` with the replayed roles and the re-dated fixture: no OpenRouter or Google client, no delivery. Exit 0 only for `succeeded` + `allow`.

## Never
- Import `replay` or `seed` from the web process (they pull the graph and the model client types).
- Call a model to make recordings: they are hand-written, invented data (no real names, `example.com` only).
- Put the demo token anywhere but compose, README, spec 019, this feature, `scripts/stranger_check.py`, tests and the Phase 3 design and plan (which fixed its value).
- Run `make demo`, `docker compose up` or `docker run` from an agent session; CI's `stranger` job does.
- Truncate checkpoint tables outside the demo seed (it is the one exception to the db rule), or remove its `current_database()` check.

## Test command
`uv run pytest backend/app/features/demo` (seed and run db tests need `TEST_DATABASE_URL`)

## Learnings
- The recording must reach `allow` with proposals: `test_replay.py` replays it through the real graph without Postgres, on a winter, a summer and today's date.

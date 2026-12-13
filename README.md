# daily-briefing-claude

A personal agent that, every weekday at 09:00, reads my tasks and my Google Calendar and writes a short
briefing in which every item cites its source (a task id or a calendar event id) and is labelled
**observed** (stated in a source) or **suggested** (the model's inference). The briefing is read on a plain,
login-protected web page. Phase 1 is read-only towards Google.

The app is the vehicle; the way it is built is the exhibit. It is built with the `fde-harness` Claude Code
plugin (hooks, reviewer agents, skills: see `plugins/fde-harness/README.md`).

## How it is built: the harness loop
1. Interview to a spec in `specs/` (every spec lists acceptance checks, and each has a test).
2. Scaffold the feature folder with the harness script.
3. Implement test-first in small steps; `make check` must pass.
4. A fresh-context reviewer (which never saw the author's reasoning) reviews each change.
5. The merge gate (`plugins/fde-harness/scripts/merge_gate.py`) decides merges; `specs/000-standing-rules.md`
   holds the rules reviewers cite by number.

## Architecture
FastAPI web app, Postgres via SQLAlchemy/Alembic, and a LangGraph state graph for the agent:

`load_inputs -> screen -> generate -> validate -> (repair -> validate)* -> persist`, or `mark_failed`.

Inputs are screened before they reach the model, replies are validated against a JSON schema and checked so
that every cited id exists in that run's input, and up to two repairs are tried. State is checkpointed in
Postgres, so a failed run resumes without repeating finished steps. Models come from OpenRouter through a
fallback chain. A CLI (`uv run python -m backend.app.cli`) provides `run`, `serve`, `migrate`, `google-auth`
and `eval`.

## Quickstart (fixtures, no keys)
```
uv sync
make check     # lint, format, mypy, tests, context budget, pinned actions: no network, DB or secrets
make eval      # offline eval replay of recorded model replies
```
Database tests run only when `TEST_DATABASE_URL` is set (`make db-up`, then `make test-db`).

Running it for real (keychain, Google, launchd) is a human job: see `docs/final-setup.md`.

## Eval gate
A golden set of at least 20 invented cases is scored on citation validity, coverage, labels and injection
resistance, plus a second-model judge. The gate passes only for a live run with aggregate >= 0.85, every case
fully cited and every case at most $0.05. CI (`.github/workflows/evals.yml`) runs it live when the
`OPENROUTER_API_KEY` secret exists. **Status: not yet active**: until that key is set, CI runs only the
offline replay, which is a development aid and never counts as the gate.

## Security posture
- Secrets are `keychain:<service>` references in `.env`, resolved inside the app process; no secret is in the repo.
- Google access is the read-only calendar events scope (`calendar.events.readonly`); access tokens never enter graph state, prompts, logs or checkpoints.
- Task and event text is screened and wrapped as untrusted data before it reaches a model, and is never logged.
- Every HTTP endpoint requires login; the app refuses to start without an access token and session secret.
- LangSmith upload is forced off, and requests ask OpenRouter for providers that do not collect data.
- CI runs a secret scan and a dependency audit, and GitHub Actions are pinned by commit SHA.

## Repo map
See `AGENTS.md` for the map and commands.

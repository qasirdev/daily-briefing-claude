# daily-briefing-claude

A personal agent that, every weekday at 09:00, reads my tasks and my Google Calendar and writes a short
briefing in which every item cites its source (a task id or a calendar event id) and is labelled
**observed** (stated in a source) or **suggested** (the model's inference). The briefing is read on a plain,
login-protected web page. Google access is read-only. Phase 2 adds guardrails, held briefings, confirm cards and a small memory file.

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

## Try the demo (invented data, no accounts, no keys)
You need Docker with Compose v2. Clone the repository and change into it:
`git clone https://github.com/qasirdev/daily-briefing-claude.git && cd daily-briefing-claude`.
Then, from the repository root:

<!-- demo:start -->
```bash
make demo
```
Open http://127.0.0.1:8000 and sign in with the demo access token `demo-access-token-not-a-secret`.
<!-- demo:end -->

The demo replays a recorded run offline: today's briefing is published with confirm cards you can
Approve and Undo, and yesterday's held run is on the Runs page. Everything in it is invented, it
listens on 127.0.0.1 only, and the token opens nothing else. `make demo-down` stops it and deletes
its data.
The demo is seeded for today; run `make demo-down && make demo` to refresh it on another day.

## Phase 2: guardrails, approvals and memory
- **Tiered review.** Every draft item and proposal passes rule checks, then a classifier model; a second model (the judge) is asked only about entries the classifier is unsure of. Each draft ends as `allow`, `repair`, `escalate` or `block`. If the classifier or judge is unavailable the draft is held, never allowed.
- **Held briefings.** An escalated run is stored as `needs_review`. The page shows why (codes only) and offers Publish or Discard. Cards of a held briefing are not shown.
- **Confirm cards.** The agent may propose to create a task, update a task, complete a task or remember a line. Nothing runs until you press Approve. A card also offers Reject, Retry after a failure, and Undo for 24 hours. Undo is refused if the row changed since. There are no calendar writes and no sends.
- **Memory.** `preferences.md` (in `MEMORY_DIR`, default `~/.daily-briefing/memory`, outside the repo, 4 KB cap) holds preferences the briefing reads in its own block. An approved `remember` card appends one line; the `/memory` page lists them; you can edit the file by hand.
- **Limits per run.** `RUN_MAX_LLM_CALLS=10`, `RUN_MAX_COST_USD=0.05`, `RUN_TIMEOUT_S=300` and `LLM_MAX_OUTPUT_TOKENS=1500`. A run over a call or cost budget fails and is not resumed; a timed-out run can be resumed with its counters kept.

## Reliability evidence
Each claim names an acceptance criterion (`I1` to `I10`) in `specs/016-reliability.md`, which lists the tests that prove it.

<!-- reliability:start -->
- A failed model or calendar call is retried a bounded number of times, then falls back or degrades the briefing (I1).
- A write whose commit response was lost is checked and not applied a second time (I2).
- An interrupted run records an `unknown` step and the run page names its last confirmed step (I3).
- A resumed run skips finished steps and repeats no model call (I4).
- Undo restores a task or memory line, and refuses when the data changed since (I5).
- Call, cost and time limits stop a runaway run while the web app keeps serving (I6).
- Every model call is a step with its attempts, fallback and outcome, and the run page shows the audit (I7).
- Unsure items and proposals are held for review, and approval is end to end tested (I8).
- A calendar, memory, classifier or database failure does not take the whole app down (I9).
- CI runs these tests, with Postgres, on every pull request (I10).
<!-- reliability:end -->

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

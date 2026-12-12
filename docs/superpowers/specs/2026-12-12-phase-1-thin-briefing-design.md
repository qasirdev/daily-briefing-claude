# Phase 1 design: thin briefing, end to end

Status: draft for approval · Date: 2026-12-12 · Owner: qasirdev
Requirements: `docs/assets/requirements` (private) §1–§9; standing rules: `specs/000-standing-rules.md`.

## 1. Intent

A portfolio app for Forward Deployed Engineer roles. The way it is built (the `fde-harness` plugin,
specs, evals, reviewers) is the main exhibit; the app is the vehicle. Phase 1 proves the harness ships
a *real, evaluated* agent: every weekday at **09:00** (local time) one agent reads my tasks and my
Google Calendar and writes a short briefing whose every item cites its source, readable on a plain
web page. Single user (me). No multi-tenancy.

## 2. Goals, non-goals, anti-goals

**Goals (Phase 1 exit):** a real briefing every weekday for one week (run by me in final testing),
and an eval gate active in CI.

- Briefing ready at 09:00 Mon–Fri, `Europe/London` by default (both configurable).
- 100% of briefing items cite a source: a task id or a calendar event id that exists in that run's input.
- Each item is labelled **observed** (stated in a source) or **suggested** (the model's inference).
- Golden set of ≥ 20 cases; deterministic checks + an LLM judge; aggregate score ≥ 0.85 blocks merges below.
- Cost and tokens recorded for every run; target < $0.05 per run.
- A run that fails part-way resumes from its last checkpoint without repeating finished steps.

**Non-goals (Phase 1):** polished UI (Phase 3), email/Slack delivery (Phase 3), tiered review and
confirm cards (Phase 2), `.md` memory (Phase 2), multi-user, RAG, Gmail, mobile, Kubernetes.

**Anti-goals:** the agent writing or sending anything without my approval (Phase 1 is read-only
towards Google; the only writes are the app's own briefing/run rows and tasks I create); my real
calendar data in the repo, CI, logs or demo; README claims CI does not prove; carrying over the old
8-agent pipeline.

## 3. Decisions taken with the user (2026-12-12)

| Topic | Decision |
|---|---|
| Schedule | 09:00 Mon–Fri, local time (`next_run_at(..., at=time(9, 0))` from spec 001) |
| Orchestration | **LangGraph** (`StateGraph` + Postgres checkpointer); user's choice over a hand-written loop |
| Models | **OpenRouter**, mirroring the old app: `LLM_OPENROUTER_MODELS=openai/gpt-oss-120b:free,openai/gpt-4o-mini`, `LLM_OPENROUTER_ROUTE=fallback`, `LLM_PRIMARY_MODEL` when the list is empty, optional local `LLM_FALLBACK_MODEL` (Mac only, never CI) |
| Judge | setting `LLM_JUDGE_MODEL`; it must not be a model in the briefing chain (spec §8 "a different model judges"). The classifier tier (`LLM_CLASSIFIER_MODEL`) arrives with Phase 2 guardrails |
| Calendar | test Google account during development; my real account only in final testing, by me |
| Database | own Postgres; dev = Docker Postgres 17; production `DATABASE_URL` (e.g. Supabase) set by me at final testing |
| Permission mode | Claude Code **auto mode** (not skip-permissions) |
| Merging | auto-merge PRs only when all CI jobs are green **and** a fresh-context local reviewer returns `VERDICT: approve` (posted as a PR comment); `unsure`/`not-done` → wait for me |
| PR reviewer | local fresh-context reviewer only; the CI `claude-review` job stays skipped (no key) |
| Visibility | repo private until Phase 3 ends |

## 4. Approaches considered

- **A. Hand-written loop in code** — smallest and most transparent; we own ~200 lines of loop and resume logic.
- **B. LangGraph (chosen)** — durable checkpoints and resume come built in (`graph.invoke(None, config)` retries unfinished work on the same `thread_id`), the guardrail graph is literally a graph, and Phase 2's interrupts (`interrupt()` + `Command(resume=…)`) map onto confirm cards. Cost: a framework dependency to explain in the README; we keep the graph small and explicit to avoid the old pipeline's sprawl.
- **C. MCP servers per tool** — clean process boundary for tokens, but more moving parts at 09:00 on a Mac and harder CI. Kept as a later option behind the `CalendarSource` interface.

## 5. Architecture

One Python service (FastAPI) plus a CLI entry point. Features live in `backend/app/features/<name>/`,
each with `AGENTS.md` + `CLAUDE.md` (scaffolded with the harness) and tests beside the code.

```
launchd 09:00 Mon–Fri ─▶ `cli run` (uv)            browser ─▶ FastAPI ─▶ /  (today's briefing)
                              │                                                    └▶ /tasks (add/edit tasks)
                              ▼
          LangGraph StateGraph  (checkpointer: PostgresSaver, thread_id = run id)
  load_inputs ─▶ screen ─▶ generate ─▶ validate ──ok──▶ persist ─▶ END
                                         │ fail (≤2) ─▶ repair ─▶ validate
                                         └ still failing ─▶ mark_failed (no briefing published)
```

Feature folders (each gets a spec under `specs/` via `/fde-harness:interview-to-spec` logic, written by
the controller from this design):

| Feature | Responsibility |
|---|---|
| `config` | `pydantic-settings` `Settings`; reads env; values may be `keychain:<service>` references |
| `config` (keychain) | resolve `keychain:<service>` → value via `security find-generic-password -s <service> -w` (list argv, timeout) **inside the app process at runtime**; never logged; a fake resolver for tests. Claude never runs the real command (rule #12; settings deny it). |
| `db` | SQLAlchemy 2 (async, `asyncpg`) + Alembic migrations; tables `tasks`, `runs`, `run_steps`, `briefings`, `briefing_items`; LangGraph checkpoint tables via `PostgresSaver.setup()` |
| `tasks` | task model + CRUD API + a minimal server-rendered page; ids are UUIDs |
| `calendar` | `CalendarSource` protocol; `GoogleCalendarSource` (OAuth refresh token → short-lived access token **per run**, scope `calendar.events.readonly`, token held only inside the tool, never in graph state or prompts); `FixtureCalendarSource` for dev/CI/demo |
| `llm` | OpenRouter chat client (OpenAI-compatible `base_url`), model chain + fallback route from settings, optional local fallback, usage/cost captured from the response; provider privacy via `OPENROUTER_DATA_COLLECTION` (default `deny`, sent as OpenRouter `provider.data_collection`; free endpoints that log prompts are then skipped and the paid fallback answers) |
| `briefing` | the LangGraph graph, prompts (versioned files), structured output schema, validation rules, persistence |
| `screening` | rule-based screen of untrusted task/event text before any model call (rule #4): wrap as data, strip control chars, cap lengths, flag instruction-like patterns; Phase 2 adds classifier + judge tiers |
| `runs` | run record: status, steps, model used, tokens, cost, verdict, timings (rule #6); OpenTelemetry spans per node (exporter optional; Langfuse in Phase 3) |
| `web` | FastAPI app, Jinja2 templates, `GET /` (latest briefing with labels and source links), `/tasks` CRUD, `GET /runs/{id}` minimal run view |
| `evals` | golden set (≥ 20 YAML cases: tasks + events + expectations), deterministic scorers, LLM-judge scorer, report JSON saved as a CI artifact, threshold 0.85 |
| `schedule` | exists (spec 001); the runner computes `next_run_at` for logging and the launchd plist template documents 09:00 Mon–Fri |

### Briefing output contract

```json
{"date": "2027-03-01",
 "items": [{"text": "...", "label": "observed|suggested",
            "sources": [{"kind": "task|event", "id": "<id from this run's input>"}],
            "priority": 1}]}
```

Validation rules (deterministic, run before persisting): every item has ≥ 1 source; every source id
exists in this run's input; label is one of the two; `observed` items must have their key facts
traceable to the cited source (time/title match for events); no item repeats; event titles are
masked in logs and traces (rule #2).

### Reliability

- `thread_id` = run id; each node's output checkpointed by `PostgresSaver`.
- `python -m backend.app.cli run --resume <run-id>` (and an automatic retry on the next CLI start for a run left
  `in_progress` today) calls `graph.invoke(None, config)`; finished nodes are not re-run.
- Every external call (OpenRouter, Google) has a timeout and a bounded retry (rule #7). Persisting a
  briefing is idempotent: unique `(run_id)` and upsert by date.

### Secrets and configuration (rule #12)

`.env` holds only references, e.g. `OPENROUTER_API_KEY=keychain:daily-briefing-openrouter`,
`GOOGLE_CLIENT_SECRET=keychain:daily-briefing-google-client-secret`,
`GOOGLE_REFRESH_TOKEN=keychain:daily-briefing-google-refresh-token`,
`DATABASE_URL=keychain:daily-briefing-database-url` (or a plain local dev URL). CI uses repo secrets
(`OPENROUTER_API_KEY`) and fixtures (no Google in CI). A one-off `python -m backend.app.cli google-auth` command (run by
me) performs the OAuth consent in the browser and prints the refresh token once so I can store it in
the keychain; it never writes it to disk.

### Evals and the CI gate

- `evals/golden/*.yaml`: ≥ 20 cases covering busy day, empty day, weekend input, overlapping events,
  all-day events, overdue tasks, tasks without due dates, long titles, injection-like text in an event
  description (must be treated as data), non-English titles, DST-week dates, duplicate sources.
- Scorers: citation validity (deterministic), label correctness (deterministic where the case states
  it), coverage of must-mention items (deterministic), judge score 0–1 for usefulness/faithfulness
  (`LLM_JUDGE_MODEL`).
- CI job `evals` on PRs touching `backend/app/features/{briefing,llm,screening,evals}/**` or prompts:
  runs the golden set live via OpenRouter when the `OPENROUTER_API_KEY` secret is present; saves the
  report as an artifact; fails below 0.85. A `--record` mode saves model responses so the
  deterministic scorers also run offline in `make check` (no key) — offline runs never count as the gate.

### Testing

Unit tests with fakes (LLM, calendar, keychain); integration tests against Postgres (a `postgres:17`
service container in CI, Docker locally via `docker compose`); graph tests for resume (kill after
`generate`, resume, assert `load_inputs` not re-run); evals as above. `make check` stays the one test
command and must not need network or secrets.

### Cost

The free primary model costs $0; the fallback is a small paid model. Cost per run is read from
OpenRouter usage data and stored in `runs.cost_usd`; a test asserts the recorded cost for a fixture
run stays under $0.05 at configured prices.

## 6. Constraints

Python 3.12, uv, ruff, mypy strict, pytest; all standing rules; context budgets; pinned Actions;
`contents: read` default; no new secrets in code; dependencies added only via `uv add` and audited by
the existing supply-chain job.

## 7. Calls made in the builder check (mine; correct any)

- **One Postgres driver:** psycopg 3 for SQLAlchemy (`postgresql+psycopg`) and for LangGraph's
  `langgraph-checkpoint-postgres`; async throughout (`AsyncPostgresSaver`).
- **LLM client:** the `openai` Python SDK pointed at `OPENROUTER_BASE_URL`, with the chain sent as
  OpenRouter's `models` array via `extra_body`; no LangChain model wrappers. LangGraph only orchestrates.
- **Fallback billing:** OpenRouter bills a fallback at its own price, so `openai/gpt-4o-mini` runs cost
  money even though the primary is `:free`; recorded per run in `runs.cost_usd`.
- **Structured output:** request JSON matching the Pydantic schema; always parse and validate locally;
  an invalid reply goes to `repair` (max 2), never straight to the page.
- **Calendar window:** today 00:00–24:00 in the configured timezone; all-day events included.
- **Tasks fields:** title, notes, due date (optional), priority 1–3, status open/done.
- **Web server:** binds `127.0.0.1` only and still requires login (standing rule #1): a form checks
  `APP_ACCESS_TOKEN` (keychain reference) and sets a signed, HttpOnly, SameSite=strict session cookie;
  POST routes also check same origin. Runs under a second launchd agent (`python -m backend.app.cli serve`, kept alive).
- **`make check` stays offline:** DB integration tests are marked `db` and run when
  `TEST_DATABASE_URL` is set; CI's `check` job gets a `postgres:17` service and sets it.
- **Judge default:** a model outside the briefing chain, chosen from OpenRouter's current list at
  implementation time and set in `.env.example`; the judge model id goes into every eval report.
- **Eval gate honesty:** without the `OPENROUTER_API_KEY` repo secret the `evals` job runs only the
  offline (recorded) scorers and says so in its summary; Phase 1 is not marked done until the live
  gate has passed in CI.

## 8. Left to the builder

Exact prompt wording; DB column details beyond the contract above; template styling (plain, readable);
which deterministic checks become judge rubric items; OpenTelemetry attribute names.

## 9. Final-testing steps for the user (collected at the end of the project)

Google Cloud project + OAuth client + consent screen (test user), `python -m backend.app.cli google-auth` with the test
account and later the real one; OpenRouter key(s) with spend limits into the keychain and the
`OPENROUTER_API_KEY` repo secret; switch to paid no-training models before using the real calendar;
production `DATABASE_URL`; install the launchd job; one week of real weekday runs.

## 10. Review decisions (PR #3 review, 2026-12-12)

- Agents never run commands that resolve keychain references; live runs and smoke tests are human-only,
  and eval recordings come from the CI live run's artifact.
- FastAPI docs/OpenAPI routes are disabled; only `/login` and `/static` are reachable without login;
  POSTs without Origin and Referer are rejected.
- One `run` at a time via a Postgres advisory lock; checkpoints older than 14 days are deleted.
- PRs carry one capability each; the briefing agent is split into "core" (runs, contract) and
  "agent" (graph, CLI, pages).

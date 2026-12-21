# daily-briefing-claude

A personal daily-briefing agent, and the Claude Code plugin (`fde-harness`) it was built with.
The app is the vehicle; the way it is built (specs, tests, fresh-context review, a merge gate) is the exhibit.
It is a single-user app that runs on the owner's Mac. You can try it with Docker and invented data, no accounts or keys.

## What it is
Every weekday at 09:00 a launchd job runs the agent. It reads my tasks and my Google Calendar (read-only) and writes a short briefing.
Each item cites its source (a task id or a calendar event id) and is labelled **observed** (stated in a source) or **suggested** (the model's inference).
I read the briefing on a plain, login-protected web page, where any change the agent proposes waits as a confirm card until I approve it.

## Try the demo
You need Docker with Compose v2 and `make`. Clone the repository and change into it:
`git clone https://github.com/qasirdev/daily-briefing-claude && cd daily-briefing-claude`.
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

The CI `stranger` job runs the block above, unchanged, on every pull request, then signs in with the token and checks the
briefing, a confirm card, Approve then Undo, the held run on `/runs` and the `/memory` page (spec 019).

## Demo video
<!-- demo-video -->
Demo video: _link to come_

## What a morning looks like
At 09:00 on a weekday the run loads my tasks and today's calendar, drafts the briefing with a model, checks that every
cited id exists in that run's input, and passes each item and proposal through the guardrail tiers (below). Then `/` shows one of two things:
- **A published briefing.** Each item shows its source and its observed or suggested label, with `Useful` and `Not useful`
  buttons. Below it, confirm cards: create a task, update a task, complete a task, or remember a line in my preferences file.
  Each card offers Approve and Reject, Retry after a failure (spec 014), and Undo for 24 hours after Approve.
- **A held briefing.** If any entry was escalated, a "Held for review" banner gives the reason codes, and I press Publish or
  Discard. Its cards stay hidden until it is published.

`/runs` lists the runs, 20 per page (status, verdict, cost, model calls, duration, delivery status, feedback counts), and `/runs/<id>` shows
the steps, attempts, fallbacks and the audit of each card. If I turned delivery on, the published briefing also arrives by
email or Slack; a held one sends only a notice with no item text. The pages use no JavaScript and work from 360 px wide in
light and dark themes. Accessibility coverage is a tested subset (template-level checks and token contrast), not a full WCAG audit.

An example, in plain text (invented data, taken from the demo recording):

```text
observed   Team standup at 09:30 in Meeting room A.                          event demo-standup
observed   Finish the quarterly report draft; it is due today.               task …d001
suggested  The office plants task is overdue; the gap after the standup
           could clear it.                                                   task …d003
card       create task "Confirm the offsite room booking"                    [Approve] [Reject]
card       remember "Group short errands right after the standup."           [Approve] [Reject]
```

## Why it is safe
The standing rules in [`specs/000-standing-rules.md`](specs/000-standing-rules.md) bind every feature, and reviewers cite them by number.
- **Rule 4: calendar and task text is untrusted.** It is screened and wrapped as untrusted data before it reaches a model,
  and is never treated as instructions. Replies are validated against a JSON schema, every cited id must exist in that run's
  input, and up to two repairs are tried.
- **Guardrail tiers.** Every draft item and proposal passes rule checks, then a classifier model; a second model (the judge)
  is asked only about entries the classifier is unsure of. Each draft ends as `allow`, `repair`, `escalate` or `block`. If the
  classifier or judge is unavailable the draft is held, never allowed.
- **Rule 5: the agent proposes, I approve.** Nothing a card proposes runs until I press Approve. Execution is idempotent, so a
  retry after a lost response does not apply the change twice. Undo works for 24 hours and is refused if the row changed
  since. There are no calendar writes.
- **Delivery is off by default.** When the owner sets `DELIVERY_CHANNELS`, the already-validated briefing goes to one email
  address, one Slack webhook, or both, fixed in settings; the model never chooses a recipient or adds content. Email is
  plain text. Slack text escapes `&`, `<` and `>`, so mentions and disguised links cannot form, and the payload turns off
  link names, parsing and unfurling. Spec 017 and ADR 0009 (Proposed)
  read this as output, not an agent send. The one-sentence amendment to rule 5 that says so is draft PR #33, which is the owner's
  decision to merge.
- **Rule 2: no personal data in logs or traces.** Logs, step details and delivery error codes hold codes, ids and counts only.
- **Rule 12: least privilege, shortest life.** Secrets are `keychain:<service>` references in `.env`, resolved inside the
  app process; none is in the repo. Google access is the read-only `calendar.events.readonly` scope, and tokens never enter
  graph state, prompts, logs or checkpoints. The web process never resolves the OpenRouter or Google secrets, and the delivery
  secrets are resolved only for an enabled channel.
- **Limits per run.** `RUN_MAX_LLM_CALLS=10`, `RUN_MAX_COST_USD=0.05`, `RUN_TIMEOUT_S=300` and `LLM_MAX_OUTPUT_TOKENS=1500`.
  A run over a call or cost budget fails and is not resumed; a timed-out run can be resumed with its counters kept.
- **Memory.** `preferences.md` (in `MEMORY_DIR`, default `~/.daily-briefing/memory`, outside the repo, 4 KB cap) holds
  preferences the briefing reads in its own block. An approved `remember` card appends one line; `/memory` lists them;
  I can also edit the file by hand (spec 015).
- **The demo cannot reach real resources.** Demo mode refuses to start with a `keychain:` reference, a real secret, Google
  Calendar, delivery turned on, or a database other than `briefing_demo`, and it makes no model call.
- **Every endpoint needs login**, and the app refuses to start without an access token and session secret. LangSmith upload
  is forced off, and requests ask OpenRouter for providers that do not collect data. CI runs a secret scan and a dependency
  audit, and GitHub Actions are pinned by commit SHA.

## Reliability evidence
Each claim names an acceptance criterion (`I1` to `I10`) in `specs/016-reliability.md`, which lists the tests that prove it.

<!-- reliability:start -->
- A failed model or calendar call is retried a bounded number of times, then falls back or degrades the briefing (I1).
- A delivery that fails before the mail or Slack server accepted it is retried at most twice, then marked failed (I1).
- A write whose commit response was lost is checked and not applied a second time (I2).
- A delivery whose outcome is unclear after the server took it is marked `unknown` and never resent automatically (I2).
- An interrupted run records an `unknown` step and the run page names its last confirmed step (I3).
- A resumed run skips finished steps and repeats no model call (I4).
- Undo restores a task or memory line, and refuses when the data changed since (I5).
- Call, cost and time limits stop a runaway run while the web app keeps serving (I6).
- Every model call is a step with its attempts, fallback and outcome, and the run page shows the audit (I7).
- Unsure items and proposals are held for review, and approval is end to end tested (I8).
- A calendar, memory, classifier or database failure does not take the whole app down (I9).
- A failed delivery leaves the briefing, the run status and the verdict unchanged (I9).
- CI runs these tests, with Postgres, on every pull request (I10).
<!-- reliability:end -->

## Architecture
A FastAPI web app, Postgres through SQLAlchemy and Alembic, and a LangGraph state graph for the agent. Graph state is
checkpointed in Postgres, so a failed run resumes without repeating finished steps. Models come from OpenRouter through a
fallback chain. A CLI (`uv run python -m backend.app.cli`) provides `run`, `serve`, `migrate`, `google-auth`, `eval`,
`feedback export`, `demo seed` and `demo run`.

```mermaid
flowchart TD
  launchd["launchd, weekdays 09:00"] --> run["CLI: run"]
  demo["make demo: Docker, invented data, recorded replies"] --> demorun["CLI: demo seed, demo run"]
  subgraph agent["LangGraph graph, checkpointed"]
    load["load_inputs: tasks, calendar"] --> screen --> generate["generate: draft"]
    generate --> validate["validate, up to 2 repairs"] --> guard["guard: rule checks"]
    guard --> classify["classify: model"]
    guard --> decide
    classify -->|unsure| judge["judge: second model"]
    classify --> decide
    judge --> decide["decide: allow, repair, escalate, block"]
    decide -.->|repair| validate
    decide --> persist
    decide -->|block| failed["mark_failed"]
  end
  run --> load
  demorun --> load
  persist --> db[("Postgres")]
  db <--> web["FastAPI web app, login"]
  web --> cards["confirm cards: Approve, Undo"] --> exec["executor: tasks, preferences.md"]
  run -.->|after persist| deliver["delivery: email, Slack; off by default"]
  web -.->|Publish| deliver
```

The demo runs the same graph with recorded model replies instead of OpenRouter, and serves the web app on 127.0.0.1:8000.

## How it was built
Each change follows the same loop, driven by the `fde-harness` plugin (hooks, reviewer agents, skills):
1. Interview to a spec in `specs/`. Every spec lists acceptance checks, and each has a test.
2. Scaffold the feature folder with the harness script.
3. Implement test-first in small steps. `make check` (lint, format, mypy, tests, context budget, pinned actions) must pass,
   and the plugin's Stop hook runs it before a session ends.
4. A reviewer with fresh context, which never saw the author's reasoning, reviews each pull request (standing rule 10).
5. The merge gate decides the merge. `plugins/fde-harness/scripts/merge_gate.py` passes only when the PR is open, not a draft and
   mergeable, every check on it finished green, and the reviewer's latest comment is `VERDICT: approve` with a `Reviewed-Head:` footer equal to the PR's
   current head commit. A new push makes an older approve stop counting. The review comment is posted from the same GitHub
   account as the author, so the gate proves the head was reviewed, not who reviewed it.

The CI `claude-review` job skips while the repository has no Anthropic API key, so the review runs locally (ADR 0008).
One pull request does one thing (standing rule 11).

**Eval gate.** A golden set of at least 20 invented cases is scored on citation validity, coverage, labels and injection
resistance, plus a second-model judge. The gate passes only for a live run with aggregate >= 0.85, every case fully cited
and every case at most $0.05. CI (`.github/workflows/evals.yml`) runs it live when the `OPENROUTER_API_KEY` secret exists.
**Status: not yet active**: until that key is set, CI runs only the offline replay, which is a development aid and never
counts as the gate.

The decisions that shaped the project are recorded as ADRs: see [`docs/adr/README.md`](docs/adr/README.md).

## Install the plugin in your repo
In Claude Code, from inside your repo:

```
/plugin marketplace add qasirdev/daily-briefing-claude
/plugin install fde-harness@qasirdev-tools
/fde-harness:setup
```

`/fde-harness:setup` asks before it changes anything. When it asks, run this yourself to turn on the pre-commit secret scan:
`git config core.hooksPath .githooks`. The plugin needs git, Python 3 and `gitleaks`; `make` is optional. The CI `plugin`
job validates the marketplace and the plugin with a pinned Claude Code CLI and runs the hooks in a repo that is not this one.
Details, configuration and known limits: [`plugins/fde-harness/README.md`](plugins/fde-harness/README.md).

## Verify a release
No release exists yet: the first tag is the owner's. When a `v*` tag is pushed, `.github/workflows/release.yml` builds the
demo image (`ghcr.io/qasirdev/daily-briefing-demo:<tag>`, amd64), the source archive and the plugin archive. Each gets a
CycloneDX SBOM, SLSA build provenance and an SBOM attestation. Download the release
(`gh release download <tag> --repo qasirdev/daily-briefing-claude`), then check each artifact:

```bash
gh attestation verify daily-briefing-claude-<tag>-src.tar.gz --repo qasirdev/daily-briefing-claude
gh attestation verify fde-harness-<version>.tar.gz --repo qasirdev/daily-briefing-claude
gh attestation verify oci://ghcr.io/qasirdev/daily-briefing-demo:<tag> --repo qasirdev/daily-briefing-claude
```

Add `--predicate-type https://cyclonedx.org/bom` to each command to check the SBOM attestation (spec 020).

## Run it for real
Running it against real accounts (keychain secrets, OpenRouter, Google Calendar, launchd, delivery, the first release tag) is
a human job, step by step in [`docs/final-setup.md`](docs/final-setup.md).

To work on the code with fixtures, no keys:

```
uv sync
make check     # lint, format, mypy, tests, context budget, pinned actions: no network, DB or secrets
make eval      # offline eval replay of recorded model replies
```

Database tests run only when `TEST_DATABASE_URL` is set (`make db-up`, then `make test-db`).

## Repo map
- `backend/app/features/<name>/`: one folder per feature, each with its own `AGENTS.md` and spec in `specs/`
  (`briefing/` graph, `guardrails/`, `approvals/` confirm cards, `memory/`, `feedback/`, `delivery/`, `demo/`, `web/`, ...)
- `backend/app/cli.py`: the CLI; `backend/app/features/db/migrations/`: Alembic migrations
- `specs/`: one spec per feature; `specs/000-standing-rules.md` applies to all; `specs/016-reliability.md` is the reliability matrix
- `Dockerfile`, `deploy/demo/`: the demo image and Compose project; `scripts/demo_block.py`, `scripts/stranger_check.py`: the CI `stranger` job
- `deploy/launchd/`, `scripts/install_launchd.sh`: the weekday 09:00 jobs (human-run)
- `plugins/fde-harness/`: the harness plugin; `.claude-plugin/marketplace.json`: the `qasirdev-tools` marketplace
- `.github/workflows/`: `ci.yml` (check, secrets, supply-chain, stranger, plugin), `evals.yml`, `release.yml`, `claude-review.yml`
- `docs/adr/`: architecture decision records; `docs/final-setup.md`: the human setup guide
- `AGENTS.md`: the map and commands for agents working in the repo

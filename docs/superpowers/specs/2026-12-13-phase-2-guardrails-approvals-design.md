# Phase 2 design: guardrails, reliability, approvals

Status: draft for review, amended after the PR 13 review (§11) · Date: 2026-12-13 · Owner: qasirdev
Requirements: `docs/assets/requirements` (private) §8–§9 Phase 2; IBM reliability notes
(`docs/assets/ibm/md/ai_agent_reliability_sdlc_actions.md`); standing rules: `specs/000-standing-rules.md`.
Builds on: `docs/superpowers/specs/2026-12-12-phase-1-thin-briefing-design.md` (merged, PRs #3–#12).

## 1. Intent

Phase 1 proved the harness ships a real, evaluated agent that only reads. Phase 2 makes it safe to let the
agent *suggest changes* and proves it stays reliable when things break: a tiered review decides whether a
briefing is published, repaired, held for me, or blocked; anything that would write goes through a confirm
card I approve; preferences live in a small `.md` memory; and every IBM reliability acceptance criterion is
backed by an automated test.

## 2. Goals, non-goals, anti-goals

**Goals (Phase 2 exit):** the IBM reliability acceptance criteria are proven by tests (the matrix in §6 maps
each criterion to named tests that run in CI); the eval gate covers the new guardrail and proposal cases.

- Tiered review on every briefing, items and proposals alike: rules → classifier → LLM judge only when the
  first two are unsure.
- Four review outcomes: `allow`, `repair` (shares the existing 2-repair budget), `escalate` (held for my review)
  and `block`. The run verdict records the final one (`allow | escalate | block`). `repair` is never final and
  is recorded in the `decide` step.
- The agent may *propose* actions; nothing executes without my explicit approval on a confirm card (rule #5).
- Approved actions are idempotent, survive a lost response without duplicating, and can be undone.
- `.md` memory of my preferences shapes the briefing; the agent can only add to it through a confirm card.
- Controlled fallbacks: a transient calendar failure or a failed memory read degrades the briefing instead of
  failing it. A permanent calendar auth failure fails the run with `calendar_auth`, so it gets noticed.
- Per-run limits (model calls, tokens, cost, wall clock) so one run cannot run away.

**Non-goals (Phase 2):** polished UI, run-history page, email/Slack delivery, feedback buttons, demo mode
(all Phase 3); writes to Google Calendar (scope stays read-only, rule #12); multi-user; RAG; vector memory.

**Anti-goals:** any write the agent performs on its own; a guardrail that silently drops items without
recording why; a reliability claim in the README that no test proves; the web server gaining the model
key (it stays least-privileged: database, access token, session secret only).

## 3. Decisions (mine, under the user's standing authorisation of 2026-12-12; correct any)

| Topic | Decision |
|---|---|
| What the agent may propose | Changes to my own tasks only: `create_task`, `update_task` (title, notes, due date, priority), `complete_task`; and `remember` (add one line to memory). No calendar writes, no sends. |
| Where approval happens | The web app, as confirm cards on the briefing page. The web process executes approved actions (database writes only), so it never needs the model key. |
| Escalation mechanism | A held briefing is persisted with status `needs_review` and the graph ends; approving or discarding it is a plain state change in the web app. I do not use LangGraph `interrupt()` for this: resuming a graph from the web process would need the LLM client there, which breaks least privilege. Recorded as a change from the Phase 1 design note. |
| Classifier model | `LLM_CLASSIFIER_MODEL`, default `google/gemini-2.5-flash-lite` (listed on OpenRouter 2026-12-13 at $0.10/M in, $0.40/M out): a different provider from the briefing chain and from the judge. It must not be a model in the briefing chain and must differ from `LLM_JUDGE_MODEL` (both checks `:free`-insensitive; `run` and live evals refuse otherwise). |
| Runtime judge | `LLM_JUDGE_MODEL` (already `anthropic/claude-haiku-5.5`), called only for items or proposals the classifier marks `unsure` (plus items with the `flagged_source` marker, §10.1). |
| Memory location | `MEMORY_DIR`, default `~/.daily-briefing/memory/` (outside the repo, never committed); evals and tests use a fixture directory. |
| Per-run limits | `RUN_MAX_LLM_CALLS=10`, `RUN_MAX_COST_USD=0.05`, `RUN_TIMEOUT_S=300`, `LLM_MAX_OUTPUT_TOKENS=1500`. Classifier and judge calls count. A call is one logical model call: the client's own ≤ 2 retries and local fallback happen inside one reservation and are recorded as `attempts`/`fallback` on the step. Without a run store (tests, evals), the limits are still enforced in memory. Exceeding a budget fails the run with `budget_calls` / `budget_cost` (terminal: not auto-resumed); `run_timeout` cancels the whole run and stays resumable, with counters carried across the resume. |

## 4. Approaches considered

- **A. Guardrails inside the prompt only** (ask the model to self-check). Cheapest; no independent check,
  and it fails exactly when the input is adversarial. Rejected.
- **B. Tiered review as graph nodes (chosen).** Deterministic rules first (free, explainable), a cheap
  classifier on every briefing (items and proposals in one call), the judge only on `unsure` entries. Cost stays near the Phase 1 budget and every
  decision is recorded with a reason code.
- **C. Judge on every briefing.** Simplest code; roughly doubles cost per run and adds latency for no gain on
  the clear cases. Rejected; kept as an eval-time scorer only.

For approvals: **interrupt-and-resume** (graph pauses inside the run) was considered and rejected for the
least-privilege reason in §3; **proposals as data** (chosen) keeps the agent run short and puts execution in
a small, separately tested executor.

## 5. Architecture

```
launchd 09:00 ─▶ cli run ─▶ LangGraph (PostgresSaver, thread_id = run id), under per-run limits
 load_inputs ─▶ screen ─▶ generate ─▶ validate ─ok─▶ guard ─┬─fixable hit──────────────────▶ decide
   │ transient calendar / memory read fails:      │ fail    └─▶ classify ─(unsure)─▶ judge ─▶ decide
   │ degrade, note it, continue                   ▼   decide ─allow──────────────▶ persist(published)
   └────────────────────────────────── repair ◀───┘          ├─repair (≤2 total)─▶ repair ─▶ validate
                                                             ├─escalate─────────▶ persist(needs_review)
                                                             └─block────────────▶ mark_failed
browser ─▶ FastAPI: /  (briefing + confirm cards) · POST /briefings/{id}/review (briefing id + run id)
                    POST /proposals/{id}/{approve|reject|retry|undo} · /memory (read-only) · /runs/{id}
```

`guard`, `classify`, `judge` and `decide` are separate nodes, so every model call is checkpointed on its own and
a resume repeats none of the completed ones.

New and changed features:

| Feature | Responsibility |
|---|---|
| `guardrails` (new) | Tier 1 rules on the validated draft (e.g. an item that cites a source flagged `instruction_like` by screening; imperative "send/pay/email/transfer" text in a `suggested` item that is not a proposal; URLs, emails or phone numbers not present in any cited source). Tier 1 also drops proposals that cite a flagged source, contain instruction-like text, or copy text from a flagged source (`copied_from_flagged`). Tier 2 classifier: one call per draft that passes tier 1, with a per-entry `ok/unsafe/unsure` and a category code. Entries are keyed `item:<pos>` and `proposal:<pos>`. Tier 3 judge: only `unsure` entries. `decide` maps results to an outcome with reason codes. Model reasons are never stored (rule #2); codes are. |
| `approvals` (new) | Proposal storage, confirm-card routes, the executor, undo. Owns `action_proposals` and `action_executions`. |
| `memory` (new) | Read `preferences.md` (capped at 4 KB, control characters stripped), render it into the prompt in its own `<user_preferences>` block, outside the untrusted-data block but stated as preferences, never instructions that override rules; append and remove lines for approved `remember` actions. |
| `briefing` (changed) | Output contract gains `proposals`; graph gains `guard`/`classify`/`judge`/`decide`, degraded inputs and per-run limits; briefing status `published | needs_review | discarded`. When another run replaces a date's briefing, the upsert sets the new status and clears `reviewed_at`. |
| `runs` (changed) | Verdict adds `escalate` and `repair`-exhausted codes; step status adds `timeout` and `unknown`; per-run limit accounting; degraded flag. |
| `web` (changed) | Confirm cards, review buttons, memory page, degraded banner; a database outage shows a 503 page on data routes while the login page and static files keep working (no unauthenticated health route: rule #1). |
| `evals` (changed) | Cases for guardrail outcomes and proposals (`must_not_propose`, `expect_outcome`); proposal scorer. |

### Output contract (additions)

```json
{"date": "...", "items": [...],
 "proposals": [{"kind": "create_task|update_task|complete_task|remember",
                "args": {"...": "..."}, "reason": "short", "sources": [{"kind": "task|event", "id": "..."}]}]}
```

At most 5 proposals; each cites ≥ 1 source from the run's input; `update_task`/`complete_task` must name a task
id from the input; args are validated against strict schemas (lengths, priority 1–3, ISO dates). A proposal
that cites a source flagged `instruction_like` is dropped and recorded (`proposal_dropped:flagged_source`), never
shown as a card. Args text is screened before validation (NFKC; control and format characters, including bidi
controls, removed); titles and memory lines must be single lines. Remaining proposals go through the classifier
and judge like items: `unsafe` → dropped and recorded `proposal_dropped:<pos>:<category>`; `unsure` after the
judge → the briefing is escalated. Dropped proposals never block the briefing.

### Approvals and execution (rule #5, rule #7)

- Proposal states: `proposed → approved → executed | failed | unknown`, or `rejected` / `expired` (end of the
  briefing's day). Only `proposed` can be approved; approving is a single conditional update. An `approved`
  proposal that has not executed expires like a `proposed` one (end of day, or its briefing replaced), and
  Retry re-checks this.
- Idempotency key = SHA-256 of `(proposal id, canonical args)`. `action_executions` has a unique constraint on
  the key, and the domain write and the execution row commit in one transaction, so a repeated approve or a
  retry after a lost response cannot apply the change twice.
- Lost response: if the commit outcome is unknown (connection lost during commit), the execution is marked
  `unknown`; before any retry the executor looks the key up and only re-applies when no row exists. Tests
  simulate this explicitly.
- Undo (compensation) within 24 h: each execution stores the inverse (delete the created task; restore the
  previous fields; reopen; remove the memory line) and applies it in the same transactional, keyed way.
- Every proposal, approval, rejection, execution and undo is recorded with ids, timestamps and outcome
  codes, and shown on the run page.

### Reliability (the IBM notes, applied)

| Dependency | Timeout / retry | On failure |
|---|---|---|
| OpenRouter (briefing, classifier, judge) | 60 s, ≤ 2 retries (exists) | briefing: run fails, resumable; classifier/judge unavailable: escalate (fail safe, never auto-allow) |
| Google Calendar | 10 s, ≤ 2 retries on 429/5xx/timeouts (exists) | transient: degrade (tasks-only briefing, run marked degraded, banner). Permanent (4xx other than 429, e.g. a revoked token): run fails with `calendar_auth`. Wider scope: run fails (`CalendarScopeError`) |
| Memory file | local read | unreadable: degrade (no preferences, noted); absent or not configured: no preferences, not degraded |
| Postgres | `connect_timeout=5` on every connection (app engine, run lock, checkpointer) | driver connection errors only: `run` exits 1 with `database_unavailable`; web data routes 503, login page and static files still served |

Per-run limits isolate a runaway run; the advisory lock (exists) prevents overlap; the web server is a
separate process, so a run cannot starve it.

## 6. Reliability acceptance matrix (Phase 2 exit)

Spec `specs/0NN-reliability.md` holds a table: each IBM acceptance criterion → the named tests that prove it.
Minimum: transient failure retried then succeeds; ambiguous write not repeated; interrupted run names its
last confirmed step; resume repeats nothing; undo restores state; per-run limits stop a runaway run; one
failing component (calendar, memory, classifier, database for the web) does not cascade; every attempted
call visible with its outcome; escalation and approval paths exercised end to end. CI runs them all
(`make check`, Postgres-backed ones in the CI service).

The IBM acceptance criteria, as the matrix must list them (paraphrased from the private notes):

| # | Criterion |
|---|---|
| I1 | A transient dependency failure is handled by a bounded, safe retry or a controlled fallback. |
| I2 | A state-changing operation that may have completed is not blindly repeated after a timeout. |
| I3 | An interrupted multi-step workflow can identify its last confirmed step. |
| I4 | Recovery does not repeat previously completed actions. |
| I5 | Completed work can be rolled back or compensated when continuing is unsafe and rollback is supported. |
| I6 | One workload cannot consume all shared resources and disrupt critical workloads. |
| I7 | Operators can see which actions were attempted, which succeeded and where execution stopped. |
| I8 | High-risk or uncertain actions can pause for human approval. |
| I9 | Failure of one component does not cause avoidable failure across the wider application. |
| I10 | Automated tests cover the failure, recovery, isolation and approval scenarios relevant to the workflow. |

## 7. Constraints

Everything in the Phase 1 design §6 still holds. No new runtime dependency unless a task needs it (added with
`uv add`). The web process never resolves the OpenRouter or Google secrets. Model text (reasons, replies)
never reaches logs, spans, reports or error codes. Migrations are additive and reversible.

## 8. Delivery (one capability per PR, rule #11)

1. This design and its plan.
2. Reliability foundations: per-run limits, step outcomes `timeout`/`unknown`, degraded calendar fallback and
   `calendar_auth`, database-outage behaviour. One capability: these share migration `0002` and the run failure
   contract that later PRs rely on. The memory fallback ships with the memory reader in item 7.
3. Guardrails: tiers, `decide`, verdicts, `needs_review` persistence.
4. Escalation review in the web app.
5. Proposals: contract, validation, storage (no execution yet).
6. Approvals: confirm cards, idempotent executor, lost-response handling, undo.
7. Memory: read, prompt block, degraded memory fallback, `remember` execution, memory page.
8. Evals for guardrails and proposals.
9. Reliability evidence: the reliability matrix spec (I1–I10), the isolation and end-to-end tests, README and
   setup-guide updates (including the Phase 1 review carry: in `docs/final-setup.md` step 9, switch the consent
   screen to production *before* the real-account `google-auth`).

## 9. Left to the builder

Exact tier-1 rule list beyond the examples; the classifier prompt and rubric; template layout of the cards;
test file organisation. Each needs a spec acceptance check and a test.

## 10. Calls made in the builder check (2026-12-13; mine, correct any)

1. **`decide`.** Per item: tier-1 *fixable* codes (imperative "send/pay/…" text in a suggested item, an email/URL/phone
   not in any cited source) → `repair` while attempts remain, with the codes (never model text) in the repair
   prompt, and the full validate → guard path runs again on the new draft. Classifier per item: `ok` keep;
   `unsafe` drop the item and record `item_dropped:<pos>:<category>`; `unsure` → judge: `ok` keep, `unsafe` drop,
   `unsure` → the briefing is `escalate`d. Classifier or judge unavailable → `escalate` (fail safe). If drops
   remove every item of a non-empty draft → `block`. Otherwise `allow`, with drops recorded. Citing a source
   flagged `instruction_like` adds a tier-1 `flagged_source` marker that forces the item to the judge when the
   classifier says `ok` — so the Phase 1 injection cases still produce a normal briefing when the item is clean.
2. **Escalated run.** Run `status = succeeded`, `verdict = escalate`; the CLI prints `held for review` and exits 0;
   it counts as done for the day. `/` shows the held briefing with a banner and Publish / Discard. Discard sets
   briefing status `discarded`; `/` then says the day's briefing was discarded. Proposals belong to the run and its
   briefing. When any other run replaces the date's briefing (`--force`, or a full run after a degraded one), its
   `proposed` and `approved` proposals become `expired`, and executed ones stay as history. Discard expires the
   run's `proposed` proposals. Publish and Discard are keyed on the briefing id **and** the run id shown on the page.
   If the date was taken over meanwhile, the action is refused with "briefing changed; reload" and nothing changes.
3. **Limits.** Fixable tier-1 hits go to repair before the classifier runs, and one classifier call reviews all items
   and proposals of a draft. The usual worst path is therefore 5 calls (generate + 2 repairs + classifier + judge).
   The limit stays 10 for headroom after resumes. Counters live on the run row and are cumulative across resumes. The eval per-case cost
   includes classifier and runtime-judge calls (they are part of a run); the eval-scorer judge stays separate.
4. **`remember`.** File write, so a two-phase executor: commit an execution row `pending` with the key; write
   `preferences.md` atomically (temp file + rename) with a trailing marker `<!-- k:<key prefix> -->` on the line;
   mark `executed`. Recovery checks the file for the marker before re-applying. Execution and recovery lock the
   execution row first, so concurrent Retries cannot both append. The executor has an injectable step hook, so
   tests can crash between the file write and the final commit. Undo removes the marked line. A
   write that would exceed 4 KB fails with `memory_full`. The web process reads `MEMORY_DIR` (not a secret).
5. **Approve / execute.** Approve is its own committed conditional update (`proposed → approved`), then the
   executor runs in the same request. `approved` (crashed before execution) and `unknown` proposals show a Retry
   button; Retry looks up the key first. `failed` is retryable only for transient codes; validation failures are
   terminal. Expiry is computed on read and on approve: end of the briefing date in `BRIEFING_TZ`.
6. **Undo after later changes.** Each execution stores the row's `after` snapshot; undo applies only if the current
   row still matches it, else it is refused with `changed_since` and the execution stays `executed`. Undo of a
   create whose task is already gone succeeds as a no-op.
7. **Escalated proposals.** Proposals from flagged sources are dropped at tier 1 (§5). Other proposals go through
   the classifier and judge, and an `unsure` one after the judge escalates the briefing; its cards stay hidden and
   cannot be approved until the briefing is published.
8. **Health route** — none; the database-outage test uses the login page and a static file (rule #1 unchanged).
9. **Evals.** Recordings become a list of `{role: briefing|classifier|judge, reply}` replayed per role; new case
   fields `expect_outcome` (mismatch is a hard fail), `must_not_propose` (kinds or arg substrings), and a proposal
   scorer (valid, cited, expected kinds present). Offline still never gates.
10. **`remember` sources** — every proposal cites ≥ 1 source (the earlier exception is removed).
11. **Degraded runs** do not count as done for the day (`has_succeeded_run` ignores them), so a later `make run`
    produces a full briefing once the calendar is back.
12. **Proposal `reason`** is model text: screened, cut to 200 characters, stored in the database, rendered escaped on
    the card; never logged, traced or put in error codes.

## 11. Planning amendments (2026-12-13, after the PR 13 review; binding)

The plan (`docs/superpowers/plans/2026-12-13-phase-2-guardrails-approvals.md`, "Planning calls and review
rulings" 1–33) holds the full list, and the sections above are updated to match. Highlights:

- Run verdict `allow | escalate | block`; `repair` and `repair_exhausted` live in the `decide` step (§2, §5).
- Proposals are reviewed by tiers 1–3 like items (keys `proposal:<pos>`) (§5, §10.7).
- Review actions are keyed on (briefing id, run id). A replacement resets the briefing's status and `reviewed_at`
  (§10.2).
- Permanent calendar auth failures fail with `calendar_auth`; Google timeout 10 s (§5 table).
- The worst normal path is 5 calls; the limit stays 10 (§10.3).
- The memory fallback ships with memory (PR 7). The evals and reliability evidence are separate PRs (§8).
- The classifier must differ from the judge (§3).
- Connect timeouts apply to every database connection; `database_unavailable` covers only driver connection
  errors (§5 table).
- The `0003` downgrade deletes held and discarded briefings rather than letting them resurface as published
  (documented data loss).
- `GraphDeps.memory = None` means no preferences and is not degraded.

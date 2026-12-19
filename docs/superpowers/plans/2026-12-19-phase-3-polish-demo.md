# Phase 3: Polish, Delivery, Demo, Provenance, Installable Harness Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A stranger can install the `fde-harness` plugin and run the daily-briefing demo from the README alone. The app also gets:
- an accessible UI with run history;
- owner-configured email and Slack delivery that can never break a briefing;
- item feedback;
- verifiable release artifacts.

**Architecture:**
- **Two new features:**
  - `feedback`: table, routes, export;
  - `delivery`: channels, a `deliveries` table, retry.
- **A `demo` feature:** a guard, seeding, and replay of recorded replies through one `FakeLlm` per role (the evals offline mechanism, with `parse_recording` made public).
- **Container files:** a `Dockerfile` and `deploy/demo/compose.yaml`.
- **Workflows:** a `release.yml` workflow, plus CI jobs `stranger` and `plugin`.
- **The plugin:** becomes portable and is listed in a root `.claude-plugin/marketplace.json`.
- **Pages:** stay server-rendered, with no JavaScript.

**Tech Stack:** As in Phase 2. New runtime code uses only the stdlib `smtplib` and `email`, plus the existing `httpx`. New tooling:
- Docker base images pinned by digest;
- `syft` pinned by version and SHA-256;
- the Claude Code CLI pinned through an npm lockfile under `plugins/fde-harness/ci/`;
- `actions/attest` pinned by SHA.

**Spec:** `docs/superpowers/specs/2026-12-19-phase-3-polish-demo-design.md`. §11 (PR #30 review amendments) wins over §10 (builder-check calls), and both win over earlier sections.

## Global Constraints

**Binding values from the design**
- **Delivery.**
  - It is off by default. Settings:
    - `DELIVERY_CHANNELS` (comma list of `email`, `slack`; empty means off);
    - `SMTP_HOST`, `SMTP_PORT` (465 implicit TLS, or 587 STARTTLS), `SMTP_USERNAME`;
    - `SMTP_PASSWORD` (secret, a `keychain:` reference);
    - `DELIVERY_EMAIL_FROM`, `DELIVERY_EMAIL_TO` (exactly one address);
    - `SLACK_WEBHOOK_URL` (secret, a `keychain:` reference).
  - Each channel has a 10 s timeout and at most 2 retries, and only before the server accepted the message.
  - After the handover, a failure is `unknown` and is never retried automatically.
  - Email is `text/plain` only. Every string taken from the briefing goes through `screening.screen_text` first, then escaping.
  - Slack text escapes `&`, `<` and `>`. The payload sets `"link_names": false`, `"parse": "none"`, `"unfurl_links": false` and `"unfurl_media": false`, and never emits `<!…>` or `<@…>` tokens.
  - A `pending` row older than `DELIVERY_STALE_S = 120` is reconciled to `unknown` when claimed, and is never resent automatically.
  - `delivery_secrets(settings)` returns `smtp_password` only when `email` is enabled, and `slack_webhook_url` only when `slack` is enabled. The serve and run secret sets are the base set plus `delivery_secrets(settings)`, so with delivery off they are unchanged.
  - A held briefing sends a content-free `notice`. A blocked one sends nothing. A failed delivery never changes the briefing, the run status or the verdict.
- **Delivery rows.** The `deliveries` row is keyed (run_id, channel, kind) with kind ∈ {`notice`, `briefing`}. Status is `pending → sent | failed | unknown`. Retry acts on one row id.
- **Feedback.**
  - `item_feedback` is keyed (run_id, position), and `value` ∈ {`up`, `down`}. Posting `clear` deletes the row.
  - The export writes `<date>.jsonl` (real text, for the human only) and `<date>.shape.jsonl` (codes only) under `~/.daily-briefing/feedback/`.
- **Demo.**
  - `DEMO_MODE=true` refuses to start when any of these holds:
    - any setting's value is a `keychain:` reference (every field is checked);
    - `OPENROUTER_API_KEY`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REFRESH_TOKEN`, `SMTP_PASSWORD` or `SLACK_WEBHOOK_URL` is set at all;
    - `CALENDAR_SOURCE=google`;
    - `DELIVERY_CHANNELS` is not empty;
    - the database name is not the constant `DEMO_DATABASE_NAME = "briefing_demo"`. This is a code constant, not a setting.
  - Demo commands load settings with `resolve=()`.
  - Demo mode ignores `MEMORY_DIR` and uses the constant `DEMO_MEMORY_DIR = /var/lib/briefing-demo/memory`. Tests inject `tmp_path`.
  - The demo access token is `demo-access-token-not-a-secret`. It appears only in `deploy/demo/compose.yaml`, the README demo section and an exact-value allow-list in `.gitleaks.toml`. The session secret is generated in `create_app` per start.
  - The app listens on `0.0.0.0` inside the container only. Compose publishes `127.0.0.1:8000:8000`, and Postgres publishes no port.
  - Today's run is published, with proposals. Yesterday's seeded run is held (`escalate`) and is view-only on `/runs/<id>`.
  - The seed keeps each fixture event's local wall-clock time in `BRIEFING_TZ` on the demo's today. Times are re-localised, not shifted as UTC instants.
- **UI.**
  - WCAG 2.2 AA.
  - Text contrast is at least 4.5:1, and large text and UI component boundaries at least 3:1, in both `prefers-color-scheme` themes.
  - Interactive targets are at least 24×24 CSS px. Focus is visible, using `:focus-visible` with an outline of at least 2 px.
  - Layouts work from 360 px up. There is no JavaScript.
- **Release artifacts.** These are the demo OCI image (GHCR), `daily-briefing-claude-<tag>-src.tar.gz` (`git archive`) and `fde-harness-<version>.tar.gz`. Each has a CycloneDX SBOM, SLSA provenance and an SBOM attestation (`actions/attest`). There is no wheel.
- **Plugin.**
  - Marketplace name `qasirdev-tools`, entry `fde-harness`, source `./plugins/fde-harness`, plugin version `0.2.0`.
  - New config keys in `.claude/fde-harness.json` (read with defaults; this repo's file is human-owned and is not edited):
    - `features_dir`, default `backend/app/features`;
    - `rules_file`, default `specs/000-standing-rules.md`.

**Phase 1–2 working rules (unchanged)**
- **Standing rules.** Every rule in `specs/000-standing-rules.md` holds, and reviewers cite them by number.
  - Rule 5 is read as design §3.1: owner-configured delivery is output, not an agent send.
  - Rule 12 covers the SMTP and webhook secrets.
- **`make check`** needs no network, no Postgres, no Docker and no secrets. Postgres tests carry `@pytest.mark.db` and run only in CI. Docker-dependent checks run only in the CI `stranger` job.
- **Human-only commands.** Agents never run commands that resolve keychain references or call live services: `make run`, `make serve`, `make migrate` against a keychain URL, `eval --live`, and real SMTP or Slack sends.
  - Agents may build the Docker image, but never start the demo compose project. That is the CI `stranger` job's work.
  - Agents never read `.env`, `.envrc` or anything under `~/.daily-briefing/`.
- **The web process** never resolves the OpenRouter or Google secrets. It resolves the delivery secrets only for enabled channels, through `delivery_secrets(settings)`, because the web Publish delivers. The P22 boundary test still proves that no model or Google client is imported.
- **Logging.** Model text and item text never reach logs, span attributes, step details, delivery error codes or reports. Only codes, ids and counts do.
- **Migrations** are additive and reversible: `0006_feedback` (T2) and `0007_deliveries` (T3). `test_models_match_migrations` and `test_downgrade_to_0001_and_back` stay green.
- **New feature folders** are created with `python3 plugins/fde-harness/scripts/scaffold.py feature . <name>`. `AGENTS.md` stays at 60 lines or fewer, and `CLAUDE.md` stays exactly `@AGENTS.md`.
- **New specs:** `017-delivery.md`, `018-feedback.md`, `019-demo.md`, `020-release.md` and `021-plugin.md`, from `plugins/fde-harness/templates/spec.md`. Acceptance checks map one-to-one to the tests named here.
- **Dependencies.** Python dependencies change only through `uv add`. Actions are pinned by 40-hex SHA, images by `@sha256:` digest, and npm by `package-lock.json`. Anything new or raised must be a release at least 14 days old (standing rule 9). Dependabot gains `docker` and `npm` entries: weekly, 14-day cooldown, one PR per bump, limit 5.
- **Commits** use conventional messages, author qasirdev, and **no** AI attribution trailers.

**Planning calls (binding; owning task in brackets)**
1. The run history `/runs` is paged 20 per page by `?before=<iso started_at>`, newest first. Its columns are date, status, verdict, cost, LLM calls, duration, delivery summary and feedback counts [T1, with delivery and feedback columns added in T2 and T3].
2. Contrast tests parse `static/app.css` custom properties for `:root` and the `@media (prefers-color-scheme: dark)` block. They compute WCAG relative luminance for each pair listed in `TOKEN_PAIRS` in the test [T1].
3. Feedback controls are two submit buttons per item (`aria-pressed` reflects the current value). They are shown only on the current run's published briefing [T2].
4. Delivery is triggered:
   - by the CLI after `persist`;
   - by web Publish through FastAPI `BackgroundTasks`.
   Both call `deliver_for_run(maker, run_id, channels, *, kind)`. The function is idempotent per row: an existing `sent` or `unknown` row is not resent.
   It delivers only when the run's briefing is still current (`view.run_id == run_id`). A replaced run records `delivery:<channel>:replaced` and sends nothing [T3].
5. The demo seed moves every fixture event and recording date to the demo's today, keeping the local wall-clock time in `BRIEFING_TZ`. `demo seed` is idempotent: it first truncates the app tables (feedback, deliveries, action_executions, action_proposals, briefing_items, briefings, run_steps, runs, tasks) and the LangGraph checkpoint tables, in FK order [T4].
6. `serve` gains `--host`, default `127.0.0.1`. Only demo mode may pass a non-loopback host; anything else is refused [T4].
7. `install_syft.sh` takes no arguments and prints the installed path. A checksum mismatch exits non-zero [T5].
8. The plugin's Stop gate does this:
   - `test_command` from the config, else `make check` if `make -n check` succeeds, else skip with `fde-harness: no test command configured`;
   - exit 0 on skip [T6].
9. ADR numbering starts at 0001. Every ADR has Status, Context, Decision, Consequences and a Date [T7].
10. The README demo block is the single source for the `stranger` job. The job extracts and runs it with `bash -euo pipefail` from the PR's own checkout. The block starts at `make demo` and contains no `git clone`; cloning is a README step outside the block [T4 provisional block, T8 final].
11. Release jobs are split by privilege: `build`, `push-image`, `attest` and `publish` (design §11.8) [T5].
12. The one-sentence rule 5 amendment (design §11.11) goes in its own draft PR, which only the owner merges. The merge gate is never run on it [T3].

## Delivery: branches and PRs

Each PR merges only through the gate:
- CI is green;
- a fresh-context reviewer writes `VERDICT: approve`, pinned to the head with a `Reviewed-Head:` footer;
- `merge_gate.py` exits 0.

The PR text lists any human smoke steps, unticked.

| PR | Branch | Tasks |
|---|---|---|
| A | `phase-3/design` | design and this plan |
| 1 | `phase-3/ui` | T1 |
| 2 | `phase-3/feedback` | T2 |
| 3 | `phase-3/delivery` | T3 |
| 4 | `phase-3/demo` | T4 |
| 5 | `phase-3/supply-chain` | T5 |
| 6 | `phase-3/plugin` | T6 |
| 7 | `phase-3/adrs` | T7 |
| 8 | `phase-3/readme-evidence` | T8 |

## Review Focus

Each item names the risk and the test that covers it.

1. **Hostile calendar or task text in a delivered message.**
   - Risk: text such as `<!channel>`, `<https://evil|click>`, `<script>`, `@here`, bidi controls or zero-width characters becomes Slack markup, a link, a mention or HTML.
   - Tests in T3: `test_slack_text_escapes_markup_and_mentions` and `test_email_is_plain_text_only`.
2. **A delivery timeout after the server accepted the message.**
   - Risk: it is retried and I get two emails.
   - Tests in T3: `test_timeout_after_handover_is_unknown_not_retried` and `test_deliver_skips_sent_and_unknown_rows`.
3. **The demo started with a real key in the environment, or pointed at a real database.**
   - Risk: it runs instead of refusing.
   - Test in T4: `test_demo_refuses_real_secrets_google_delivery_or_non_demo_db`.
4. **Feedback on a replaced briefing.**
   - Risk: a same-date re-run replaces the briefing and an old vote attaches to a different item.
   - Test in T2: `test_feedback_resets_on_same_date_rerun`.
5. **The plugin in a repo with no `backend/`, no `specs/` and no `make check`.**
   - Risk: a hook crashes or blocks the agent instead of skipping cleanly.
   - Tests in T6: `test_hooks_run_in_foreign_repo` and `test_stop_gate_skips_without_test_command`.

## Migrations (summary)

| Rev | Task | Upgrade | Downgrade |
|---|---|---|---|
| `0006_feedback` | T2 | Table `item_feedback` (below) | Drop the table (documented loss of votes) |
| `0007_deliveries` | T3 | Table `deliveries` (below) | Drop the table |

**`item_feedback`**

| Column | Definition |
|---|---|
| `run_id` | `UUID NOT NULL`, FK `runs.id ON DELETE CASCADE` |
| `position` | `INTEGER NOT NULL` |
| `value` | `VARCHAR(4) NOT NULL` |
| `created_at`, `updated_at` | `TIMESTAMPTZ NOT NULL DEFAULT now()` |

Constraints:
- `PRIMARY KEY (run_id, position)`
- `ck_item_feedback_value`: `value IN ('up','down')`
- `ck_item_feedback_position`: `position >= 0`

**`deliveries`**

| Column | Definition |
|---|---|
| `id` | `UUID PK` |
| `run_id` | `UUID NOT NULL`, FK `runs.id ON DELETE CASCADE`, indexed |
| `channel` | `VARCHAR(10) NOT NULL` |
| `kind` | `VARCHAR(10) NOT NULL` |
| `status` | `VARCHAR(10) NOT NULL DEFAULT 'pending'` |
| `attempts` | `INTEGER NOT NULL DEFAULT 0` |
| `error_code` | `VARCHAR NULL` |
| `created_at` | `TIMESTAMPTZ NOT NULL DEFAULT now()` |
| `finished_at` | `TIMESTAMPTZ NULL` |

Constraints:
- `uq_deliveries_run_channel_kind`: `UNIQUE (run_id, channel, kind)`
- `ck_deliveries_channel`: `channel IN ('email','slack')`
- `ck_deliveries_kind`: `kind IN ('notice','briefing')`
- `ck_deliveries_status`: `status IN ('pending','sent','failed','unknown')`

Each migration task adds a db test that inserts one allowed and one forbidden value for every check constraint.

---

### Task 1: UI design system, accessibility and run history (specs 004, 011)

**Files:**
- Modify:
  - `backend/app/features/web/static/app.css` (rewritten around tokens);
  - all templates under `features/*/templates/` (landmarks, headings, labels, a skip link in `base.html`);
  - `backend/app/features/web/pages.py`;
  - `backend/app/features/runs/repo.py` (adds `list_runs`);
  - specs 004 and 011.
- Create:
  - `backend/app/features/web/templates/runs.html`;
  - `backend/app/features/web/tests/test_accessibility.py`;
  - `backend/app/features/web/tests/test_contrast.py`;
  - `backend/app/features/web/tests/test_runs_page.py`.

**Interfaces:**
- Produces:
  - `runs.repo`: `@dataclass(frozen=True) RunSummary(id, run_date, status, verdict, cost_usd: Decimal, llm_calls: int, started_at, finished_at)` and `async list_runs(maker, before: datetime | None, limit: int = 20) -> list[RunSummary]`.
  - `GET /runs` (behind `require_user`) renders `runs.html`, newest first. It shows a "Older" link when there are 20 rows, and each row links to `/runs/<id>`.
  - `base.html`:
    - a `<header>` holding the nav links Briefing, Runs, Tasks, Memory and Log out;
    - `<main id="main">`;
    - a skip link to `#main`.
  - `app.css` custom properties: `--bg`, `--surface`, `--text`, `--text-muted`, `--accent`, `--accent-text`, `--danger`, `--ok`, `--warn`, `--border`, `--focus`. Each is defined in `:root` and overridden in the dark-scheme media block.

- [ ] **Step 1: Write the failing tests.**
  - `test_accessibility.py` renders every page with fakes (login, `/` in each state, `/runs`, `/runs/<id>`, `/tasks`, `/memory`, the conflict and not-found pages) and checks:
    - `test_pages_have_lang_landmarks_and_one_h1`;
    - `test_every_input_has_a_label`;
    - `test_every_button_has_an_accessible_name`;
    - `test_no_positive_tabindex_and_skip_link_present`.
  - `test_contrast.py`:
    - `test_token_pairs_meet_wcag_aa_in_both_themes`, with pairs `(--text,--bg)`, `(--text,--surface)`, `(--text-muted,--bg)`, `(--accent-text,--accent)`, `(--danger,--bg)`, `(--ok,--bg)` and `(--warn,--bg)` at 4.5 or more, and `(--border,--bg)` and `(--focus,--bg)` at 3.0 or more;
    - `test_focus_visible_outline_and_target_size_rules_present`;
    - `test_layout_has_viewport_meta_and_no_fixed_width_over_360px`.
  - `test_runs_page.py`:
    - `test_runs_page_lists_newest_first_and_pages` (fake store);
    - `test_runs_page_requires_login`;
    - db test `test_list_runs_orders_and_limits`.
  - `test_every_route_requires_login_and_posts_check_origin` stays green.
- [ ] **Step 2:** Run the tests and confirm they FAIL. Implement until they PASS, then run `make check`. Append the tests to specs 004 and 011.
- [ ] **Step 3:** Commit `feat(web): accessible design system and run history page`.

### Task 2: Item feedback (spec 018, feature `feedback`; specs 003, 011)

**Files:**
- Create:
  - feature `feedback`: `store.py`, `routes.py`, `export.py` and tests;
  - migration `0006_feedback.py`;
  - `specs/018-feedback.md`;
  - `plugins/fde-harness/skills/eval-writer/SKILL.md`.
- Modify:
  - `briefing.html` (controls);
  - `run.html` and `runs.html` (counts);
  - `cli.py` (`feedback export [--date D]`);
  - `web/app.py` (router);
  - db models.

**Interfaces:**
- Produces:
  - `feedback.store`:
    - `async set_vote(maker, run_id, position, value: Literal["up","down","clear"]) -> None`, an upsert or delete;
    - `async votes_for_run(maker, run_id) -> dict[int, str]`;
    - `async counts_for_runs(maker, run_ids) -> dict[UUID, tuple[int, int]]`.
  - `POST /runs/{run_id}/items/{position}/feedback` (`require_user` + `same_origin`), form field `value`:
    - redirects 303 to `/#item-<position>`;
    - returns 404 for an unknown run or a position out of range;
    - returns 409 when `run_id` is not the current run of today's published briefing.
  - `feedback.export.export(maker, day, out_dir: Path) -> tuple[Path, Path]` writes `<day>.jsonl` (`label`, `text`, `sources`, `vote`) and `<day>.shape.jsonl` (`label`, `source_kinds`, `start_offset_min`, `vote`; no text). The CLI default `out_dir` is `~/.daily-briefing/feedback/`, and tests pass `tmp_path`.
  - The `eval-writer` skill reads only `*.shape.jsonl` paths or text the human types. It writes `backend/app/features/evals/golden/<slug>.yaml` drafts with invented names (`Example …`). It refuses any other path under `~/.daily-briefing/`.

- [ ] **Step 1: Write the failing tests.**
  - `test_store.py` (db):
    - `test_vote_upsert_and_clear`;
    - `test_feedback_resets_on_same_date_rerun` (a new run id gives empty votes, and the old run keeps its votes);
    - `test_feedback_check_constraints`.
  - `test_routes.py`:
    - `test_vote_route_redirects_and_marks_pressed`;
    - `test_vote_on_replaced_run_is_409`;
    - `test_vote_requires_login_and_same_origin`;
    - `test_run_pages_show_feedback_counts`.
  - `test_export.py`:
    - `test_export_writes_text_and_shape_files`;
    - `test_shape_file_has_no_text`, which plants a marker in the item text and checks it is absent from the shape file.
  - Plugin tests: `test_eval_writer_skill_forbids_real_export_paths`, which parses SKILL.md for the `.shape.jsonl`-only rule.
- [ ] **Step 2:** Run the tests and confirm they FAIL. Implement until they PASS, then run `make check`. Update spec 018 and append to specs 003 and 011.
- [ ] **Step 3:** Commit `feat(feedback): item votes, run counts, export and eval-writer skill`.

### Task 3: Delivery by email and Slack (spec 017, feature `delivery`; specs 002, 003, 011, 016)

**Files:**
- Create:
  - feature `delivery`: `channels.py`, `render.py`, `service.py`, `store.py` and tests;
  - migration `0007_deliveries.py`;
  - `specs/017-delivery.md`.
- Modify:
  - settings, `.env.example` (references only) and `SERVE_SECRETS`;
  - `cli.py` (deliver after persist; run secrets plus `delivery_secrets`);
  - `web/pages.py` (Publish schedules delivery);
  - `delivery/routes.py` (the retry route) and `web/app.py` (router registration and the serve secrets callable);
  - `run.html` (deliveries and Retry);
  - spec 016 (delivery rows under I1, I2 and I9);
  - The rule 5 amendment is **not** in this PR. T3 opens a separate draft PR, `docs/rule-5-delivery`, that changes only `specs/000-standing-rules.md` rule 5. It is left open for the owner to merge; the merge gate is never run on it. Delivery code merges with delivery off by default.

**Interfaces:**
- Produces:
  - `delivery.render`:
    - `render_email(view: BriefingView, kind) -> EmailMessage` (text/plain, subject `Daily briefing <date>` or `Briefing held for review <date>`);
    - `render_slack(view, kind) -> dict`;
    - `escape_slack(text) -> str`.
    - A `notice` contains no item text.
  - `delivery.channels`:
    - `class Channel(Protocol): name: str; async send(payload) -> None`;
    - `SmtpChannel` and `SlackChannel`, each with a 10 s timeout. Both raise `DeliveryError(code, handed_over: bool)`.
  - `delivery.service.deliver_for_run(maker, run_id, channels, *, kind) -> list[DeliveryResult]`:
    - creates or claims the `pending` row with `SELECT … FOR UPDATE SKIP LOCKED` and holds that row lock for the whole send. A row that another delivery has locked is skipped as in flight (`delivery:<channel>:in_flight`). The `DELIVERY_STALE_S` reconcile applies only to an unlocked `pending` row, which means its sender crashed;
    - retries at most 2 times while `handed_over` is False;
    - writes `sent`, `failed` or `unknown`.
    - It never raises to its caller, and it records step detail codes `delivery:<channel>:<status>`.
  - `POST /deliveries/{id}/retry` (`require_user` + `same_origin`) works only for `failed` or `unknown`. The run page warns that an `unknown` retry may send twice.

- [ ] **Step 1: Write the failing tests.**
  - `test_render.py`:
    - `test_slack_text_escapes_markup_and_mentions`;
    - `test_slack_payload_disables_link_names_parse_and_unfurl`;
    - `test_render_screens_item_text` (bidi and zero-width characters removed);
    - `test_email_is_plain_text_only`;
    - `test_notice_has_no_item_text`.
  - `test_service.py` (db, fake channels):
    - `test_published_run_delivers_once_per_channel`;
    - `test_held_run_sends_notice_then_briefing_on_publish`;
    - `test_blocked_run_sends_nothing`;
    - `test_failure_before_handover_retries_then_failed`;
    - `test_timeout_after_handover_is_unknown_not_retried`;
    - `test_deliver_skips_sent_and_unknown_rows`;
    - `test_delivery_failure_leaves_briefing_and_verdict_unchanged`;
    - `test_stale_pending_row_becomes_unknown_not_resent`;
    - `test_concurrent_delivery_skips_locked_row`;
    - `test_replaced_run_is_not_delivered`;
    - `test_deliveries_check_constraints`.
  - `test_routes.py`:
    - `test_retry_route_only_for_failed_or_unknown`;
    - `test_retry_requires_login_and_same_origin`.
  - Settings tests:
    - `test_delivery_off_by_default`;
    - `test_delivery_email_requires_single_recipient`;
    - `test_delivery_secrets_are_keychain_refs_in_example`;
    - `test_delivery_secrets_resolved_only_for_enabled_channels` (serve and run).
  - Boundary tests stay green.
  - `test_reliability_matrix_tests_exist` stays green with the new I-row refs.
- [ ] **Step 2:** Run the tests and confirm they FAIL. Implement until they PASS, then run `make check`. Update spec 017 and append to specs 002, 003, 011 and 016.
- [ ] **Step 3:** Commit `feat(delivery): owner-configured email and Slack delivery with retry`.

### Task 4: Demo mode, container and the stranger job (spec 019, feature `demo`; specs 002, 011)

**Files:**
- Create:
  - feature `demo`: `guard.py`, `seed.py`, `replay.py`, `recordings/` (per-role JSON, invented data) and tests;
  - `Dockerfile`, `.dockerignore` (design §11.12), `deploy/demo/compose.yaml`, and `.gitleaks.toml` **only if** gitleaks flags the demo token. If it is added, it must start with `[extend] useDefault = true`, so the built-in rules stay active, and allow-list only the exact token value;
  - `specs/019-demo.md`.
- Modify:
  - settings (`demo_mode`);
  - `evals/runner.py` (`_parse_recording` becomes public `parse_recording`);
  - `web/app.py` (demo guard; demo session secret), `web/AGENTS.md`, specs 004 and 011 (the loopback rule now allows `--host 0.0.0.0` in demo mode only);
  - `cli.py` (`demo seed`, `demo run`, `serve --host`);
  - `Makefile` (`demo`, `demo-down`);
  - `.github/workflows/ci.yml` (job `stranger`);
  - `.github/dependabot.yml` (`docker`) and `test_dependabot_policy.py`;
  - `README.md` (the provisional block between `<!-- demo:start -->` and `<!-- demo:end -->`).

**Interfaces:**
- Produces:
  - `demo.guard.check_demo_settings(settings) -> None` raises `DemoRefused(code)`, with codes `keychain_ref`, `real_secret`, `google_calendar`, `delivery_enabled` and `not_demo_database`. It runs first in every demo command and in `create_app` when `demo_mode` is set.
  - `demo.replay.role_llms(path) -> RoleLlms` builds one `FakeLlm` per role from `parse_recording`.
  - `demo.seed.seed(maker, today) -> None` truncates the demo tables, inserts the invented tasks and preferences file content into `DEMO_MEMORY_DIR` (injected in tests), and writes yesterday's held run.
  - `cli demo run` replays today's run through the real graph with the `demo.replay.role_llms` roles. Delivery is off.
  - Compose service `app` runs `migrate`, then `demo seed`, then `demo run`, then `serve --host 0.0.0.0`, and has a healthcheck.
  - `make demo` runs `docker compose -f deploy/demo/compose.yaml up --build --wait`, and `make demo-down` runs `… down -v`.
  - The CI `stranger` job runs on `ubuntu-latest` with no secrets:
    - extract the README demo block;
    - run it with `bash -euo pipefail`;
    - log in over HTTP with the documented token;
    - assert that `/` shows a briefing and a confirm card, that Approve then Undo returns 303 and the card states change, that `/runs` lists the held run, and that `/memory` loads;
    - `make demo-down`.

- [ ] **Step 1: Write the failing tests.**
  - `test_guard.py`:
    - `test_demo_refuses_real_secrets_google_delivery_or_non_demo_db` (parametrised over every code);
    - `test_demo_guard_runs_in_create_app`;
    - `test_demo_ignores_memory_dir_setting`;
    - `test_demo_commands_resolve_no_secrets`.
  - `test_seed.py` (db):
    - `test_seed_is_idempotent_and_shifts_dates_to_today`;
    - `test_seed_keeps_local_wall_clock_across_dst` (a winter and a summer today);
    - `test_seed_writes_held_run_for_yesterday`.
  - `test_demo_run.py` (db):
    - `test_demo_run_publishes_with_proposals_offline` (no network: the httpx transport is patched to raise).
  - `test_cli.py`:
    - `test_serve_refuses_non_loopback_host_outside_demo`.
  - `test_container.py`:
    - `test_dockerfile_pins_digests_and_runs_non_root`;
    - `test_compose_publishes_loopback_only_and_has_healthcheck`;
    - `test_compose_token_is_the_documented_demo_token`;
    - `test_readme_demo_block_present_and_matches_ci_job`;
    - `test_readme_demo_block_starts_with_make_demo_and_has_no_clone`;
    - `test_dockerignore_excludes_secrets_private_docs_and_caches`;
    - `test_demo_token_appears_only_in_allowed_files`;
    - `test_gitleaks_config_extends_defaults_and_allows_only_demo_token` (skipped when there is no `.gitleaks.toml`).
  - `test_dependabot_policy.py` covers the `docker` ecosystem.
- [ ] **Step 2:** Run the tests and confirm they FAIL. Implement until they PASS, then run `make check`. Build the image locally with `docker build .` only if Docker is available; never `compose up`. Push, open a draft PR, and confirm the CI `stranger` job is green. Update spec 019.
- [ ] **Step 3:** Commit `feat(demo): offline demo mode, container and stranger CI job`.

### Task 5: Supply chain: pinned syft and signed releases (spec 020; spec 000 rule 9 note)

**Files:**
- Create:
  - `scripts/install_syft.sh`;
  - `.github/workflows/release.yml`;
  - `backend/app/tests/test_release_workflow.py`;
  - `specs/020-release.md`;
  - `plugins/fde-harness/skills/release-check/SKILL.md`.
- Modify: `.github/workflows/ci.yml` (`supply-chain` uses `install_syft.sh` and `syft` directly instead of downloading through `sbom-action`).

**Interfaces:**
- Produces:
  - `install_syft.sh` downloads `syft_<V>_linux_amd64.tar.gz` for the pinned `V` with `curl --fail --retry 5 --retry-all-errors --retry-delay 3`. It checks `sha256sum -c` against the committed digest, installs to `$RUNNER_TEMP/bin` and prints the path.
  - `release.yml`:
    - runs `on: push: tags: ['v*']`;
    - top-level `permissions: {}`;
    - job `build` (`contents: read`) builds the source and plugin archives and the image;
    - job `build` also generates the SBOMs with `install_syft.sh` and uploads every artifact as a workflow artifact;
    - job `push-image` (`packages: write`) pushes the image to `ghcr.io/qasirdev/daily-briefing-demo`;
    - job `attest` (`id-token: write`, `attestations: write`, `artifact-metadata: write`, and `packages: write` only for push-to-registry) runs `actions/attest` (provenance) for every artifact and `actions/attest` with `sbom-path` for each SBOM;
    - job `publish` (`contents: write`) creates the GitHub release with the archives and SBOMs.
  - The `release-check` skill is a checklist the human runs before tagging:
    - main is green;
    - the CHANGELOG entry exists;
    - the plugin version matches the tag's plugin line;
    - the repo is public (a requirement for attestations), and so is the GHCR package;
    - the tag's commit is on `main`;
    - the verification commands to run after the release.

- [ ] **Step 1: Write the failing tests.**
  - `test_release_workflow.py`:
    - `test_release_triggers_only_on_version_tags`;
    - `test_release_permissions_least_privilege_per_job`;
    - `test_every_artifact_kind_is_attested_with_provenance_and_sbom`;
    - `test_release_actions_pinned_by_sha` (via the existing pinned check);
    - `test_release_uses_install_syft_script`.
  - `test_install_syft.py`:
    - `test_install_syft_pins_version_and_sha256_and_retries`, parsing the script;
    - `test_ci_supply_chain_uses_install_script`.
  - Plugin test: `test_release_check_skill_lists_public_repo_requirement`.
- [ ] **Step 2:** Run the tests and confirm they FAIL. Implement until they PASS, then run `make check`. Push, and confirm the CI `supply-chain` job is green using the script. Update spec 020.
- [ ] **Step 3:** Commit `ci: pinned syft install and attested releases`.

### Task 6: Installable, portable `fde-harness` (spec 021; plugin README)

**Files:**
- Create:
  - `.claude-plugin/marketplace.json`;
  - `plugins/fde-harness/skills/setup/SKILL.md`;
  - `plugins/fde-harness/templates/standing-rules.md`;
  - `plugins/fde-harness/ci/package.json` and `package-lock.json` (pinned `@anthropic-ai/claude-code`);
  - `plugins/fde-harness/tests/test_portability.py`;
  - `plugins/fde-harness/CHANGELOG.md`;
  - `specs/021-plugin.md`.
- Modify:
  - `plugins/fde-harness/.claude-plugin/plugin.json` (0.2.0, plus `license`, `repository`, `homepage`, `keywords`);
  - `scripts/hook_test_gate.py` (planning call 8);
  - `scripts/scaffold.py` and both agents (read `features_dir` and `rules_file`);
  - `plugins/fde-harness/README.md` (an install section for strangers);
  - `.github/workflows/ci.yml` (job `plugin`);
  - `.github/dependabot.yml` (`npm` at `/plugins/fde-harness/ci`).

**Interfaces:**
- Produces:
  - `marketplace.json`:
    `{"name": "qasirdev-tools", "owner": {"name": "qasirdev"}, "description": …, "plugins": [{"name": "fde-harness", "source": "./plugins/fde-harness", "description": …}]}`.
  - The `/fde-harness:setup` skill:
    - asks for confirmation;
    - copies `githooks/pre-commit` into the repo's `.githooks/` and sets `core.hooksPath`. If `core.hooksPath` is already set, it stops and shows the current value; it never overwrites it;
    - creates `rules_file` from `templates/standing-rules.md` when it is missing;
    - writes `.claude/fde-harness.json` only if it is absent.
  - The CI `plugin` job:
    - `npm ci` in `plugins/fde-harness/ci`;
    - `npx claude plugin validate . --strict`;
    - `npx claude plugin validate ./plugins/fde-harness --strict`;
    - runs the portability tests.
    - It uses no secrets. If validate turns out to need auth, the job is replaced by the static schema tests, and the PR records why.

- [ ] **Step 1: Write the failing tests.**
  - `test_portability.py`:
    - `test_hooks_run_in_foreign_repo`: a temp git repo with no `backend/`, `specs/` or Makefile. It runs every hook script with sample stdin payloads; each exits 0 or gives its documented block decision and never raises.
    - `test_stop_gate_skips_without_test_command`.
    - `test_scripts_import_only_stdlib`, an AST scan.
    - `test_scaffold_uses_configured_features_dir`.
    - `test_reviewers_read_configured_rules_file`.
  - `test_marketplace.py`:
    - `test_marketplace_lists_plugin_with_matching_name_and_source`;
    - `test_plugin_manifest_fields_and_version`;
    - `test_readme_install_commands_match_marketplace`.
  - `test_dependabot_policy.py` covers `npm`.
- [ ] **Step 2:** Run the tests and confirm they FAIL. Implement until they PASS, then run `make check`. Push, and confirm the CI `plugin` job is green. Update spec 021.
- [ ] **Step 3:** Commit `feat(plugin): installable, portable fde-harness with setup skill`.

### Task 7: Architecture decision records (docs)

**Files:**
- Create:
  - `docs/adr/README.md` (the index);
  - `docs/adr/0001-langgraph-and-postgres-checkpointer.md`;
  - `0002-openrouter-fallback-chain.md`;
  - `0003-keychain-references-and-least-privilege.md`;
  - `0004-tiered-guardrails.md`;
  - `0005-confirm-cards-idempotent-execute-and-undo.md`;
  - `0006-preferences-memory-file.md`;
  - `0007-recorded-replies-for-evals-and-demo.md`;
  - `0008-merge-gate-fresh-context-review.md`;
  - `0009-delivery-as-owner-configured-output.md`;
  - `backend/app/tests/test_adrs.py`.

Each ADR uses `plugins/fde-harness/templates/adr.md`. It cites the specs and PRs that carried it out, and lists the alternatives considered (from the design docs). It makes no claim that a merged spec or test does not back.

- [ ] **Step 1: Write the failing tests.**
  - `test_adrs_have_required_sections_and_date`;
  - `test_adr_index_lists_every_adr_in_order`;
  - `test_adr_links_resolve`: every relative link points to an existing file.
- [ ] **Step 2:** Run the tests and confirm they FAIL. Write the ADRs until the tests PASS, then run `make check`.
- [ ] **Step 3:** Commit `docs(adr): record the decisions that shaped the system`.

### Task 8: README story and Phase 3 evidence (docs; specs 016, 019, 021)

**Files:**
- Modify:
  - `README.md` (rewritten);
  - `docs/final-setup.md` (delivery setup, release and first tag, plugin install for this repo);
  - spec 016 (delivery rows verified);
  - `backend/app/tests/test_docs.py`.

The README is plain and factual, with no marketing words. It covers, in order:
1. What it is, in 3 lines.
2. A 60-second demo: the final `<!-- demo:start -->` block and the demo token.
3. A slot for the demo-video link, which the owner fills.
4. What a morning looks like.
5. Why it is safe: rules 2, 4, 5 and 12, the guardrail tiers, confirm cards and undo.
6. The reliability claims block (existing).
7. An architecture diagram as a fenced `mermaid` block.
8. How it was built: the harness loop, the merge gate and the ADR index.
9. Installing the plugin elsewhere: commands identical to `marketplace.json`.
10. How to verify a release: `gh attestation verify`.
11. Real setup: a link to `docs/final-setup.md`.
12. The repo map.

- [ ] **Step 1: Write the failing tests.**
  - `test_readme_sections_in_order`;
  - `test_readme_demo_block_matches_ci_job` (the T4 test stays green with the final block);
  - `test_readme_install_commands_match_marketplace` (the T6 test stays green);
  - `test_readme_mermaid_block_present`;
  - `test_readme_has_no_unbacked_reliability_claims` (the existing matrix test);
  - `test_setup_guide_covers_delivery_and_first_tag`.
- [ ] **Step 2:** Run the tests and confirm they FAIL. Write the docs until the tests PASS, then run `make check`. Push, and confirm the `stranger` and `plugin` CI jobs are green on the final README. The PR text lists the owner's remaining steps, unticked: rule 5 amendment sign-off, demo video, making the repo and GHCR package public, the first tag, real delivery setup.
- [ ] **Step 3:** Commit `docs: README story, setup additions and Phase 3 evidence`.

# Phase 3 design: polish, delivery, demo, provenance, installable harness

Status: draft for review, amended after the builder check (§10) · Date: 2026-12-19 · Owner: qasirdev
Requirements: `docs/assets/requirements` (private), Phase 3: polished UI, email or Slack delivery, item feedback, demo mode, signed artifacts, ADRs, a README that tells the story, `fde-harness` installable. Standing rules: `specs/000-standing-rules.md`.
Builds on: the Phase 1 and Phase 2 designs (merged; Phase 2 closed with PR #28, reliability matrix `specs/016-reliability.md`).

## 1. Intent

Phases 1–2 built a briefing agent that reads, proposes, waits for approval and proves its reliability with tests. Phase 3 makes it something a stranger can understand and try in minutes:
- a page that is pleasant and accessible to use every morning;
- the briefing delivered where I already look;
- a way to tell it which items were useful;
- a demo that runs with no accounts and no keys;
- release artifacts anyone can verify;
- the harness that built it, installable in another repo.

**Exit criterion (from the requirements):** a stranger can install the plugin and run the demo from the README alone. CI proves it by running the README's own commands on a clean runner (§6).

## 2. Goals, non-goals, anti-goals

**Goals**
- **UI.**
  - One small, consistent design system: CSS custom properties, light and dark, and layouts that work down to 360 px.
  - WCAG 2.2 AA (contrast, visible focus, labels, 24 px targets).
  - A run history page `/runs`.
- **Delivery.**
  - A published briefing is sent to an owner-configured email address and/or Slack incoming webhook.
  - It is off by default.
  - A failed delivery never changes the briefing or the run verdict.
- **Feedback.**
  - Thumbs up or down on each item, stored per briefing.
  - Visible on the briefing page and the run pages.
  - Exportable locally to draft new eval cases by hand.
- **Demo mode.**
  - `make demo` starts Postgres and the app in Docker with seeded, invented data and recorded model replies.
  - It needs no API key, no Google account and no keychain.
  - The full loop works: briefing, held-briefing review, approve, undo, memory.
- **Provenance.**
  - On a version tag, a release workflow builds the wheel, sdist and demo image.
  - It attaches CycloneDX SBOMs and signs SLSA build provenance and SBOM attestations, verifiable with `gh attestation verify`.
- **Installable harness.**
  - A marketplace file at the repo root lets anyone run `/plugin marketplace add qasirdev/daily-briefing-claude` and `/plugin install fde-harness@<marketplace>`.
  - The plugin works in a repo that is not this one.
- **Story.**
  - ADRs for the decisions that shaped the project.
  - A README that explains what it is, why it is safe and how it was built, with a 60-second demo.

**Non-goals**
- A JavaScript framework or SPA: pages stay server-rendered, forms POST and redirect.
- Multi-user accounts or hosting it for others.
- Approving cards from email or Slack.
- Automatic prompt changes from feedback.
- A mobile app.
- Recording the demo video: that is the owner's job, and the README has a slot for its link.

**Anti-goals** (these would count as failure even if everything works)
- The demo touching a real secret, a real calendar or a paid model.
- Delivery ever sending to an address the model chose, or text the validator did not pass.
- An email or Slack message that lets untrusted calendar or task text inject markup, links or mentions.
- A release that cannot be verified.
- A README claim no test backs.
- The plugin silently depending on this repo's layout.

## 3. Decisions (mine, under the owner's standing authorisation of 2026-12-12; correct any)

1. **Delivery is not an agent "send" under rule 5.**
   - The destination is fixed by the owner in settings (one address, one webhook), and the content is the already-validated briefing. The model can never choose a recipient or add content.
   - Configuring the channel is the approval. Spec 017 records this reading of rule 5.
   - Held briefings send only a content-free notice ("1 briefing held for review"). Blocked ones send nothing.
2. **Channels.**
   - **Email:** SMTP over implicit TLS (465) or STARTTLS (587), using stdlib `smtplib` and `email.message`. It is `text/plain` only, so there is no HTML to inject into.
   - **Slack:** an incoming webhook through `httpx`. Text is escaped for Slack `mrkdwn` (`&`, `<`, `>`), mentions are not parsed, and `unfurl_links`/`unfurl_media` are false.
   - The SMTP password and the webhook URL are secrets, given as `keychain:` references (rule 12).
3. **Delivery reliability (rules 7 and 9, I1/I2/I9).**
   - One `deliveries` row per (run, channel, kind), unique (see §10.1), with status `pending → sent | failed | unknown`, following the executor's pattern.
   - Each channel has a 10 s timeout and 2 retries, but only on errors raised before the server accepted the message.
   - A timeout after the message was handed over is recorded as `unknown` and is never retried automatically. The run page offers Retry, which warns that the message may arrive twice.
4. **Feedback.**
   - Table `item_feedback`, keyed (run_id, position) (see §10.2), one current value (`up | down`), upserted.
   - Clearing is a third POST value (`clear`).
   - Export: `cli feedback export` writes JSONL to `~/.daily-briefing/feedback/` and never into the repo, because it holds real text.
   - A new `eval-writer` skill turns an exported item into a golden-case draft with invented data, for a human to finish.
5. **Demo mode.**
   - `DEMO_MODE=true` switches to:
     - the calendar fixture;
     - seeded invented tasks and preferences;
     - per-role recorded replies, reusing the evals `RecordingLlm`;
     - delivery forced off;
     - a fixed, documented demo access token (see §10.3).
   - It refuses to start if any real-secret setting is set, `CALENDAR_SOURCE=google`, or the database is not the demo database (`DEMO_DATABASE_NAME`).
   - It binds to 127.0.0.1 only.
   - Docker Compose runs `postgres:17` and an app image built from a `Dockerfile`:
     - base images pinned by digest;
     - a non-root user;
     - `uv sync --frozen`;
     - migrate, then seed, then one replayed run, then serve.
   - Dependabot gains the `docker` ecosystem (weekly, 14-day cooldown).
6. **The UI stays server-rendered with no JavaScript.**
   - One stylesheet with tokens.
   - Accessibility is checked in tests at template level (lang, landmarks, labels, button names, no positive tabindex).
   - Contrast is computed from the CSS tokens in Python for every text/background pair, at 4.5:1 or better, in both themes.
   - No headless browser in CI.
7. **Provenance.**
   - The artifacts are the demo OCI image, a source archive (`git archive`) and the plugin archive `fde-harness-<version>.tar.gz` (§10.6). There is no wheel: the app runs from source and is not a library.
   - `release.yml` runs on `v*` tags. Job permissions are least-privilege: `id-token: write` and `attestations: write` only where attesting, and `packages: write` only to push the image.
   - It uses `actions/attest` for provenance and SBOM attestations, with push-to-registry for the image.
   - Artifact attestations require a public repo, or GitHub Enterprise Cloud for a private one. The workflow is therefore built and statically tested now, but the owner pushes the first tag after making the repo public (hand-off list).
8. **SBOM tool install.**
   - Fixes carry F1: on 2026-12-18 three CI runs lost the network while `sbom-action` downloaded syft.
   - `scripts/install_syft.sh` downloads a pinned syft release with `curl --retry 5 --retry-all-errors`, checks its SHA-256 against a value committed in the script, and fails closed on a mismatch.
   - CI and release both use it.
9. **Installable harness.**
   - `.claude-plugin/marketplace.json` at the repo root, with marketplace name `qasirdev-tools` and entry `fde-harness` → `./plugins/fde-harness`.
   - `plugin.json` gains `license`, `repository`, `homepage`, `keywords` and version `0.2.0`.
   - Portability rules:
     - hooks use `${CLAUDE_PLUGIN_ROOT}`;
     - scripts are stdlib-only and never import `backend`;
     - the Stop gate reads `test_command` from `.claude/fde-harness.json`, falls back to `make check` only when a `check` target exists, and otherwise skips with a message.
   - A new `/fde-harness:setup` skill installs the git pre-commit hook in the user's repo after confirmation.
   - New skills `release-check` and `eval-writer` close the gap Phase 0 left open.
   - CI validates with `claude plugin validate . --strict` and `claude plugin validate ./plugins/fde-harness --strict`, using a pinned Claude Code CLI installed from a committed npm lockfile (Dependabot `npm`, weekly, 14-day cooldown).
10. **ADRs** live in `docs/adr/NNNN-slug.md` from the plugin's template, with an index in `docs/adr/README.md`. The decisions that shaped the system each get one:
    - LangGraph and the Postgres checkpointer;
    - OpenRouter with a fallback chain;
    - keychain references and rule 12;
    - tiered guardrails;
    - confirm cards with idempotent execute and undo;
    - the memory file;
    - recorded-reply evals and demo;
    - the merge gate;
    - delivery as owner-configured output.

## 4. Approaches considered

- **Demo runtime.**
  - (a) **Docker Compose with Postgres plus a replay of recorded replies.** Chosen: it is one command, matches production, and needs no keys.
  - (b) SQLite in-process. Rejected: the checkpointer, the row locks and the migrations are Postgres-specific, so it would demo a different system.
  - (c) A hosted demo. Rejected: it adds hosting and auth surface and costs money, and it is a non-goal.
- **UI.**
  - (a) **Plain server-rendered templates with a token stylesheet.** Chosen.
  - (b) htmx. Rejected: it is a new dependency and adds no capability the forms need.
  - (c) A React SPA. Rejected: it doubles the surface and breaks the "no JS" accessibility baseline.
- **Delivery.**
  - (a) **SMTP plus a Slack webhook, both owner-configured.** Chosen: no vendor SDKs, and both are easy to test with fakes.
  - (b) A transactional email API. Rejected: it means another vendor and another key, with no gain for one recipient.
  - (c) A Slack bot app with interactive buttons. Rejected: it would let actions happen outside the app (a non-goal), and it needs OAuth scopes.
- **Plugin validation.**
  - (a) **Pinned `claude plugin validate` in CI, plus static manifest tests.** Chosen: it is the authoritative check.
  - (b) Static tests only. Rejected: they would drift from the real schema.

## 5. Architecture (additions)

```
run (CLI) ──graph──> persist ──> deliver(briefing)  ──> email / slack   (deliveries table)
web Publish ───────────────────> deliver(briefing)   (background task; never blocks the redirect)
web: /, /runs, /runs/<id>, /memory, /tasks  + POST /briefings/<id>/items/<pos>/feedback
demo: compose {postgres:17, app(DEMO_MODE)} -> migrate -> seed -> replayed run -> serve 127.0.0.1:8000
release.yml (tag v*): git archive + plugin tar + docker build -> syft SBOMs -> attest provenance + SBOM -> GitHub release / GHCR
```

- **New feature folders:** `delivery/` and `feedback/`. Demo seeding goes in `demo/`, using the existing evals recording loader.
- **Migrations:** `0006_feedback` and `0007_deliveries`.
- **The web process still loads no model client** (the P22 boundary test). Delivery modules import only `smtplib` and `httpx`.
- **Step details gain only codes,** never text (rule 2): `delivery:<channel>:<status>` and `feedback` counts on the run page.

## 6. Phase 3 acceptance (exit evidence)

| Claim | Proven by |
|---|---|
| A stranger can run the demo from the README alone | CI job `stranger`: a fresh checkout extracts the commands between `<!-- demo:start -->` and `<!-- demo:end -->` in README.md, runs them verbatim, then logs in with the documented demo token. It asserts that a briefing, a confirm card, and Approve then Undo all work over HTTP. |
| A stranger can install the plugin from the README alone | CI job `plugin`: `claude plugin validate` (strict) on the marketplace and on the plugin. It runs each hook script against sample payloads in a temp repo that has no `backend/`, and checks that the README install commands name the marketplace and plugin exactly as `marketplace.json` does. |
| Releases are verifiable | Static tests on `release.yml`: triggers, least-privilege permissions per job, SHA-pinned actions, an attest step for each artifact kind, and the SBOM attested. The first real run is the owner's tag (§3.7). |
| Delivery never breaks a briefing | Tests: a channel that fails, times out after the handover, or is misconfigured leaves the briefing and the verdict unchanged. It records `failed` or `unknown`, and `unknown` is never retried automatically. |
| No injection through delivery | Tests: hostile titles (Slack `<!channel>`, `<https://x|y>`, an HTML tag, bidi and zero-width characters) arrive escaped or stripped, through the existing screening. |
| The UI is accessible | Template tests (§3.6) and contrast-ratio tests on the tokens, in both themes. |
| The demo cannot touch real resources | Tests: demo mode refuses to start with a real-secret setting, Google calendar, or a non-demo database. It makes no network call: replay only, and delivery is off. |

The reliability matrix (spec 016) gains rows for delivery, under I1, I2 and I9.

## 7. Constraints

- All the standing rules still apply. Rule 5 is read as in §3.1, and rule 12 covers the SMTP and webhook secrets.
- Every new dependency must be a release at least 14 days old (rule 9 cooldown). New CI tooling is pinned by SHA (actions), by digest (images) or by lockfile (npm).
- The CI `stranger` and `plugin` jobs must not need any secret.
- Claude never runs `make demo` locally against anything but the demo compose project, and never runs the release workflow.

## 8. Delivery (one capability per PR, rule 11)

1. **PR A:** this design and its plan.
2. **T1, UI design system and accessibility, plus `/runs` history:** tokens, layout, templates restyled, and template and contrast tests.
3. **T2, Item feedback:** migration 0006, routes, page controls, export CLI, and the `eval-writer` skill.
4. **T3, Delivery (email and Slack):** migration 0007, channels, escaping, reliability, run-page Retry, settings and spec 017.
5. **T4, Demo mode:** seed data, recordings, guard, Dockerfile, Compose, `make demo`, Dependabot `docker`, and the CI `stranger` job wired to a provisional README demo block.
6. **T5, Supply chain:** `install_syft.sh` (F1), `release.yml` with attestations, static tests, and the `release-check` skill.
7. **T6, Installable harness:** marketplace, portable hooks and Stop gate, `/fde-harness:setup`, the CI `plugin` job (npm lockfile, Dependabot `npm`), and plugin README install steps.
8. **T7, ADRs:** 0001–0009 and the index.
9. **T8, README story and Phase 3 evidence:** the final README (story, architecture diagram, demo block, plugin install, verification of releases), docs/final-setup.md additions (delivery setup, first tag), and spec 016 rows for delivery.

## 9. Left to the builder

- Exact token values, provided the contrast tests pass.
- Wording of the email and Slack messages, as plain factual text.
- The order of seed records.
- The pinned syft and Claude Code CLI versions (14 days old or more), and the healthcheck commands.

## 10. Calls made in the builder check (2026-12-19; mine, correct any)

1. **What one delivery row identifies.**
   - The key is (run_id, channel, kind), with kind ∈ {`notice`, `briefing`}.
   - A held briefing gets a `notice` row. Publishing it later adds a `briefing` row for the same run.
   - A same-date re-run reuses the briefing row (`SqlBriefingStore.save` upserts on the date) but has a new run id, so its content is delivered again, as it should be.
   - Retry acts on one delivery row id.
2. **Feedback is keyed by (run_id, position).**
   - A same-date re-run starts with no feedback, so votes never land on the wrong items.
   - Votes for the replaced run stay visible on that run's `/runs/<id>` page.
3. **Demo login uses the existing token login, with no auth code change (rule 1).**
   - The demo compose file sets a fixed, documented, long `APP_ACCESS_TOKEN` (for example `demo-access-token-not-a-secret`), and demo mode generates a random session secret at startup.
   - This is not a secret: it opens only invented data on a 127.0.0.1-bound demo database.
4. **What the demo shows.**
   - Today's replayed run is published (`allow`) with proposals, so the Approve, Undo and memory steps work straight away. The `stranger` job asserts these.
   - The seed also writes yesterday's held (`escalate`) run, so the held-briefing review is visible from `/runs`.
   - The fixture and recordings are shifted to the demo's "today" when seeding, so validation and card expiry hold.
5. **How far plugin portability goes.**
   - `.claude/fde-harness.json` gains `features_dir` and `rules_file`. The defaults are this repo's paths; this repo's file is human-owned and unchanged.
   - `scaffold.py` and both reviewer agents read them.
   - `/fde-harness:setup` creates a starter standing-rules file from a template when `rules_file` is missing, so review can approve in a new repo.
   - The plugin README lists the remaining assumptions (git, Python 3, `make` optional).
6. **Release artifacts.** These are the demo image, the source archive and the plugin archive, each with an SBOM and provenance. There is no wheel and no packaging work. The README says what each artifact is for and how to verify it.
7. **`eval-writer` never reads real text.**
   - `cli feedback export` writes two files to `~/.daily-briefing/feedback/`:
     - `<date>.jsonl`, with real text, for the human only;
     - `<date>.shape.jsonl`, with codes only: label, source kinds, time offsets, vote.
   - The skill reads only `*.shape.jsonl`, or what the human types. It writes invented data and refuses any other path under `~/.daily-briefing/`.

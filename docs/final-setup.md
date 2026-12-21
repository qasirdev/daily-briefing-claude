# Final setup: from the test setup to your real accounts

Do these steps yourself, in order, in a terminal at the repo root. Agents never run them: they
resolve keychain references and touch your real accounts (standing rule 12).

Commands are `make <target>` or `uv run python -m backend.app.cli <command>`. Every
`security add-generic-password ... -w` below prompts for the value, so the secret never lands in your shell
history. Add `-U` to update an item that already exists.

## 1. Prerequisites

1. `brew install uv gh gitleaks`, then `make setup` (enables the pre-commit secret scan) and `uv sync`.
2. The database the app uses is set in step 5. Steps 5 to 8 run against that database with the TEST Google account; step 9 then switches to the real account.
3. Copy the settings file and keep it out of git: `cp .env.example .env`. It holds only
   `keychain:<service>` references and non-secret settings. The app reads it from the repo directory
   (`env_file=".env"` is relative to the working directory; both launchd jobs set `WorkingDirectory`
   to the repo and the CLI is started with `uv run --directory <repo>`).

## 2. OpenRouter

1. Add $10 of credit (it raises the free-model limits and covers the paid models; one briefing costs
   roughly $0.0006 on the default chain).
2. Create two API keys, each with a spend limit: one for development, one for CI.
3. Development key into the keychain:
   `security add-generic-password -s daily-briefing-openrouter -a "$USER" -w`
4. CI key into the repo secrets (prompts for the value):
   `gh secret set OPENROUTER_API_KEY --repo qasirdev/daily-briefing-claude`
5. Before any real calendar data: in OpenRouter privacy settings allow only providers that do not train on
   or retain your data. The app already sends `provider.data_collection: deny` (`OPENROUTER_DATA_COLLECTION=deny`),
   so free endpoints that collect data are skipped and the paid model in the chain answers.
   The default chain in `.env.example` is `LLM_OPENROUTER_MODELS=openai/gpt-oss-120b,openai/gpt-4o-mini`.
6. Phase 2 settings (all in `.env.example`; none is a secret):
   - `LLM_CLASSIFIER_MODEL=google/gemini-2.5-flash-lite` reviews every draft. The classifier, the judge (`LLM_JUDGE_MODEL`) and the briefing chain (`LLM_OPENROUTER_MODELS`) must all differ from each other (ignoring a `:free` suffix); `run` and the live eval refuse to start otherwise.
   - Per-run limits: `RUN_MAX_LLM_CALLS=10`, `RUN_MAX_COST_USD=0.05`, `RUN_TIMEOUT_S=300` and `LLM_MAX_OUTPUT_TOKENS=1500`. Classifier and judge calls count. A run over the call or cost budget fails (`budget_calls`, `budget_cost`) and is not resumed; a timed-out run (`run_timeout`) can be resumed.
   - `MEMORY_DIR=~/.daily-briefing/memory` is the folder that holds `preferences.md`. It is outside the repo and never committed.

## 3. App access token and session secret

The app refuses to start without both (standing rule 1). Generate a separate value for each. Run the
generator, copy the output, then paste it at the prompt; repeat for the second item so the two differ:

```
openssl rand -base64 32 | pbcopy
security add-generic-password -s daily-briefing-app-access-token -a "$USER" -w
openssl rand -base64 32 | pbcopy
security add-generic-password -s daily-briefing-session-secret -a "$USER" -w
pbcopy < /dev/null   # clear the clipboard
```

The access token is what you type on the `/login` page.

## 4. Google Cloud

1. Create a Google Cloud project.
2. Enable the Google Calendar API.
3. OAuth consent screen: user type External, publishing status Testing. Add your test Google account as a
   test user. The app asks for the read-only calendar events scope (`calendar.events.readonly`) only.
4. Create an OAuth client of type Desktop app. Put the client id in `.env` as `GOOGLE_CLIENT_ID=...`
   (not secret) and the client secret into the keychain:
   `security add-generic-password -s daily-briefing-google-client-secret -a "$USER" -w`
5. Run the consent flow signed in as the TEST account:
   `uv run python -m backend.app.cli google-auth`
   It resolves only the Google client secret from the keychain (not the refresh token, which does not
   exist yet). Your browser opens; approve. The refresh token is printed once. Store it:
   `security add-generic-password -U -s daily-briefing-google-refresh-token -a "$USER" -w`
6. In `.env` set `CALENDAR_SOURCE=google` (and `CALENDAR_ID=primary`, or the test calendar's id). Verify
   with the smoke checks in step 8 (after the database and migrate steps) against the test account.

## 5. Production database

Use a direct or session-mode Postgres connection, not a transaction-mode pooler: `run` holds a session
advisory lock, which a transaction pooler breaks (spec 011). Store the whole URL as a keychain item and
reference it from `.env`:

```
security add-generic-password -s daily-briefing-database-url -a "$USER" -w   # postgresql+psycopg://user:pass@host:5432/db
```

then set `DATABASE_URL=keychain:daily-briefing-database-url` in `.env`. Any setting whose value starts with
`keychain:` is resolved inside the app process.

## 6. Migrate

`make migrate`

## 7. Check the checks

`make check` and `make eval` need no network, database or keys. Run them once to confirm the checkout is healthy.

## 8. Human smoke checks

1. `make run`: prints a run id, a status, an item count, cost and `next run: ...`. No task or event text is printed.
2. `make run` again: prints `already done` and exits 0 (once-per-day no-op).
3. `make serve`, open http://127.0.0.1:8000/ , log in with the access token. Without logging in every page
   redirects to `/login`.
4. Add a task on `/tasks`; confirm it shows in the next briefing.
5. On `/` open a run link: `/runs/<id>` shows status, models, tokens, cost and step durations.
6. Every briefing item shows a source and an observed or suggested label.
7. A held briefing: when a run ends `held for review` (exit 0), `/` shows a "Held for review" banner with the reason codes. Press Publish to show it as a normal briefing, or Discard to drop it. Proposal cards of a held briefing stay hidden until it is published.
8. Confirm cards: on a published briefing, a card offers Approve and Reject. After Approve it shows `executed` and Undo (within 24 hours, while the card is shown); Undo is refused with "changed since" if the task was edited meanwhile. A card that failed or was left unknown offers Retry. Nothing changes until you press a button.
9. Memory: approving a `remember` card appends a line to `preferences.md` in `MEMORY_DIR` (default `~/.daily-briefing/memory/preferences.md`, 4 KB cap). `/memory` lists the lines. To remove one, press Undo on its card within 24 hours, while the card is shown, or edit the file by hand.
10. `/runs/<id>` shows limits, status, step details (attempts, fallback) and the proposal audit (approve, apply, undo).

## 9. Switch to your real account

1. Switch the consent screen to "In production" first (Google Cloud console, OAuth consent screen,
   Publish app). A refresh token issued while the screen is in Testing expires 7 days after it is issued,
   so the real-account token must be issued after the switch. The app is unverified, so Google shows an
   "unverified app" warning on consent; as the owner you click through it. `calendar.events.readonly` is a
   sensitive scope, so Google verification is only needed beyond personal use.
2. Only after step 2.5 (no-training providers): repeat step 4.5 with the REAL account. Run
   `uv run python -m backend.app.cli google-auth` signed in as the real account, then update the keychain
   item with the new refresh token (`-U`).
3. If you stay in Testing instead, add the real account as a test user (step 4.3) before `google-auth`, then re-run `google-auth` and update the keychain item every 7 days.
4. When a token has expired or been revoked, the run fails: `run` prints `status: failed` and
   `error: calendar_auth` (Google rejects the refresh with an HTTP 4xx). The same code shows on the run
   page `/runs/<id>`. Fix it by re-running `google-auth`, updating the keychain item, and then
   `uv run python -m backend.app.cli run --resume <run id>` (or `make run` for a new run).

## 10. Schedule it

```
scripts/install_launchd.sh            # 09:00 Monday to Friday; or --at HH:MM
```

This installs two launch agents (`dev.daily-briefing.run` and `dev.daily-briefing.serve`) into
`~/Library/LaunchAgents` and loads them. Logs go to `~/Library/Logs/daily-briefing/`
(`run.out.log`, `run.err.log`, `serve.out.log`, `serve.err.log`). The web app stays up on 127.0.0.1:8000.
Remove with `scripts/install_launchd.sh --uninstall`.

Wake the Mac a few minutes early:

```
sudo pmset repeat wakeorpoweron MTWRF 08:55:00
```

If the Mac was asleep at 09:00, launchd runs the missed job when it wakes. That is safe: the CLI treats a day
that already has a succeeded run as a no-op, and an advisory lock stops two runs at once.

## 11. A week of runs

Each weekday check `/` for the briefing and `/runs/<id>` for status, cost (target under $0.05 per run) and
steps; read the logs for ids, counts and codes only. A failed run resumes from its last checkpoint with
`uv run python -m backend.app.cli run --resume <run id>`.

## 12. Turn on the eval gate (live evals)

1. Add a spend-capped `OPENROUTER_API_KEY` repo secret (the CI key from step 2.4). Until it exists,
   `.github/workflows/evals.yml` runs offline and the gate is not active.
2. With the secret set, the workflow runs `eval --live --record` on the next change to an eval path (or by
   manual dispatch). The gate passes at aggregate >= 0.85, every case fully cited, and every case at most $0.05.
3. Download the `eval-live` artifact, copy `backend/app/features/evals/recordings/` into the repo and commit
   the recordings (invented data only) so `make eval` replays real replies.
4. Turn on the gate: once the secret is set, the live job fails the PR when the gate fails, and `plugins/fde-harness/scripts/merge_gate.py` refuses a merge while any check reported on the PR head has failed or is still pending. Do not make the `evals` check required in branch protection: the workflow is path-filtered, so a required check would stay pending on every PR that does not touch those paths. Branch protection may require only the `ci` jobs (`check`, `secrets`, `supply-chain`).

## 13. Phase 2 exit checklist

- [ ] Google consent screen in production (set before `google-auth`), or re-auth scheduled every 7 days.
- [ ] A real briefing on each weekday for one week, produced by the launchd job.
- [ ] Every briefing item cites a task id or calendar event id from that run's input (`/runs/<id>`, evals).
- [ ] Each item labelled observed or suggested.
- [ ] The eval gate is active in CI and passing (step 12).
- [ ] Cost and tokens recorded for each run; cost under $0.05 and within the per-run limits.
- [ ] A part-way failure resumes from its checkpoint (`run --resume`), no repeated steps.
- [ ] A held briefing was reviewed (Publish or Discard) and a card was approved, retried or undone.
- [ ] `preferences.md` exists in `MEMORY_DIR`, outside the repo, and `/memory` lists it.
- [ ] The classifier, the judge and the briefing chain are three different models.
- [ ] No real calendar data in the repo, CI, logs or demo; `.env` holds only `keychain:` references.

## 14. Delivery setup

Delivery sends the published briefing to one email address, one Slack incoming webhook, or both (spec 017). It is off
by default, and the code never sends anything while `DELIVERY_CHANNELS` is empty.

1. Decide on draft PR #33 first: it adds the one-sentence amendment to standing rule 5 (delivery to a destination you
   configured is output, not a send). Only you merge or close it; ADR 0009 stays Proposed until then. If you close it, leave
   delivery off.
2. Store the secrets you need in the keychain (each prompts for the value):
   - email: `security add-generic-password -s daily-briefing-smtp -a "$USER" -w` (the SMTP password);
   - Slack: `security add-generic-password -s daily-briefing-slack-webhook -a "$USER" -w` (an incoming webhook URL that
     starts with `https://hooks.slack.com/`).
3. In `.env` (the commented block in `.env.example` lists every key):
   - `DELIVERY_CHANNELS=email`, `slack` or `email,slack`;
   - email: `SMTP_HOST`, `SMTP_PORT` (465 is implicit TLS, 587 is STARTTLS), `SMTP_USERNAME`,
     `SMTP_PASSWORD=keychain:daily-briefing-smtp`, `DELIVERY_EMAIL_FROM` and `DELIVERY_EMAIL_TO` (exactly one address);
   - Slack: `SLACK_WEBHOOK_URL=keychain:daily-briefing-slack-webhook`.
   Each secret is resolved only when its channel is enabled.
4. Restart the web app so web Publish delivers too: re-run `scripts/install_launchd.sh` (it boots both jobs out and loads
   them again; pass `--at HH:MM` again if you used it).
5. A test send. Run `make run` (or `uv run python -m backend.app.cli run --force` for a day that already has a run; a
   new run delivers again). It prints `delivery: <channel> <kind> <status>`. The verdict decides what is sent: an `allow`
   run sends the briefing at once. If the run is held, only the fixed notice
   `1 briefing held for review on <date>. Open the app to review it.` is sent, with no item text; press Publish on `/`
   and the briefing follows. Check that it arrived, and see the rows on `/runs/<id>#deliveries`.
6. Retry. A row that `failed`, or is `unknown` (the server may have taken it before the error), is never resent
   automatically. `/runs/<id>` shows a `Retry delivery` button for it. For an `unknown` row (or one whose sender was
   interrupted) it also warns `This message may already have been delivered; retrying can send it twice.`: check your inbox
   or channel before you press Retry. A failed delivery never changes the briefing, the run status or the verdict.
7. To turn delivery off, empty `DELIVERY_CHANNELS` and re-run `scripts/install_launchd.sh` (with `--at HH:MM` again if
   you used it).

## 15. Try the demo on this Mac

The CI `stranger` job runs the README demo on an x86-64 Linux runner only; the demo on Apple silicon (arm64) is untested in
CI, though the base images are multi-architecture. Try it once:

1. The demo publishes `127.0.0.1:8000`, the same port as the real web app. Stop the launchd jobs first:
   `scripts/install_launchd.sh --uninstall`.
2. `make demo`, open http://127.0.0.1:8000 and sign in with the demo token from the README. Check today's briefing, Approve
   then Undo on a card, the held run on `/runs` and the `/memory` page.
3. `make demo-down` (it deletes the demo data), then `scripts/install_launchd.sh` to bring the real jobs back (pass
   `--at HH:MM` again to keep a custom time).

## 16. The plugin in this repo

This repo loads `fde-harness` from its own folder: `make claude` starts Claude Code with
`--plugin-dir plugins/fde-harness`, so there is nothing to install. `make setup` (step 1) points `core.hooksPath` at the
plugin's `githooks/`, which turns on the pre-commit secret scan. The marketplace commands in the README are for other repos;
try them once in a scratch repo to see what a stranger sees.

## 17. Choose a license

There is no LICENSE file yet, so `plugins/fde-harness/.claude-plugin/plugin.json` says `"license": "UNLICENSED"`.
If you pick a license, add the `LICENSE` file and set `license` in `plugin.json` to its SPDX identifier (for example
`MIT`) in the same commit: `test_plugin_manifest_fields_and_version` requires both together. Do this before the first
tag, so the release archives carry it.

## 18. Lock-level cooldown for uv

From about 2026-12-27, when every locked release is at least 14 days old (spec 016, check 7):

1. Add to `pyproject.toml`:
   ```
   [tool.uv]
   exclude-newer = "14 days"
   ```
2. Run `uv lock`. The `version =` lines of `uv.lock` must not change: `git diff uv.lock | grep -E '^[-+]version ='` prints
   nothing. If it prints anything, revert both files and try again a few days later.
3. Commit through a normal PR; `test_uv_lock_cooldown_matches_policy` then checks the value.

## 19. Branch protection

On `main`, require the `ci` checks `check`, `secrets` and `supply-chain`. `stranger` and `plugin` are recommended: they run
on every pull request and need no secret. Do not require `evals`: it is path-filtered, so a required check would stay pending
on every PR that does not touch those paths (step 12).

## 20. Release and first tag

The repository is already public, which attestations need. The release workflow builds the demo image, the source archive
and the plugin archive, each with an SBOM, SLSA provenance and an SBOM attestation (spec 020).

1. Rename `## Unreleased` in `CHANGELOG.md` to `## vX.Y.Z` (keep its `Plugin: fde-harness <version>` line equal to
   `plugin.json`) and merge that through a normal PR.
2. In Claude Code run `/fde-harness:release-check vX.Y.Z`. It checks that `main` is green, the CHANGELOG entry and plugin
   version in the commit to be tagged, that the repository is public and that the commit is on `main`. It never tags.
3. Tag and push it yourself:
   ```
   git switch main && git pull --ff-only
   git tag vX.Y.Z && git push origin vX.Y.Z
   ```
4. Watch `.github/workflows/release.yml`: `gh run list --repo qasirdev/daily-briefing-claude --workflow release --limit 1`.
5. The first release creates the GHCR package `ghcr.io/qasirdev/daily-briefing-demo`, private by default. Make it public in
   the package settings on GitHub (Packages, `daily-briefing-demo`, Package settings, Change visibility).
6. Verify every artifact. Download the release into a new empty directory
   (`gh release download vX.Y.Z --repo qasirdev/daily-briefing-claude --dir <tmp>`), then:
   ```
   gh attestation verify <tmp>/daily-briefing-claude-vX.Y.Z-src.tar.gz --repo qasirdev/daily-briefing-claude
   gh attestation verify <tmp>/fde-harness-<plugin version>.tar.gz --repo qasirdev/daily-briefing-claude
   gh attestation verify oci://ghcr.io/qasirdev/daily-briefing-demo:vX.Y.Z --repo qasirdev/daily-briefing-claude
   ```
   and the same three with `--predicate-type https://cyclonedx.org/bom` added. The `release-check` skill's "After the
   release" list walks through these.

## 21. Phase 3 exit checklist

- [ ] Draft PR #33 (rule 5 amendment) merged or closed by you.
- [ ] Demo video recorded and its link in the README `Demo video` section.
- [ ] `make demo` tried on this Mac (step 15).
- [ ] Delivery set up and a test message received, or deliberately left off (step 14).
- [ ] A license chosen, or `UNLICENSED` kept on purpose (step 17).
- [ ] `exclude-newer` set with no version change in `uv.lock` (step 18).
- [ ] Branch protection requires `check`, `secrets` and `supply-chain` (step 19).
- [ ] First tag pushed, `release.yml` green, GHCR package public, and every `gh attestation verify` passes (step 20).
- [ ] The plugin installed in a scratch repo from the README commands.

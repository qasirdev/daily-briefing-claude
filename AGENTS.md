# daily-briefing-claude

Personal daily-briefing app, built with the `fde-harness` Claude Code plugin
(hooks, reviewer agents, skills: see `plugins/fde-harness/README.md`).

## Repo map
- `backend/app/features/<name>/`: one folder per feature, each with its own `AGENTS.md` + `CLAUDE.md`
- `backend/app/features/{guardrails,approvals,memory}/`: Phase 2 review tiers, confirm cards with undo, preferences file
- `backend/app/features/feedback/`: item thumbs up/down, run counts, local export
- `backend/app/features/delivery/`: owner-configured email/Slack delivery (off by default), Retry
- `backend/app/features/demo/`, `Dockerfile`, `deploy/demo/`: offline demo with invented data (`make demo`, CI `stranger` job)
- `plugins/fde-harness/`: the harness (hooks, git pre-commit hook, agents, skills); `.claude-plugin/`: its marketplace
- `docs/adr/`: architecture decision records
- `specs/`: one spec per feature; `specs/000-standing-rules.md` applies to all
- `.claude/rules/`: path-scoped rules (Python, GitHub Actions)
- `.github/workflows/ci.yml`: check, secrets, supply-chain, stranger, plugin jobs; `evals.yml`: eval gate; `release.yml`: attested release on `v*` tags (owner pushes tags)
- `deploy/launchd/`, `scripts/install_launchd.sh`: weekday 09:00 jobs (human-run); `docs/final-setup.md`: human setup guide
- `.github/workflows/claude-review.yml`: fresh-context Claude review on every PR

## Commands
- `make check` is the only test command (lint, typecheck, test, context, pinned)
- `make eval`: offline eval replay; `make migrate`, `make run`, `make serve`: human-run (resolve keychain refs)
- `make demo` / `make demo-down`: the Docker demo; agents may `docker build .` but never start it (CI `stranger` runs it)
- `make claude`: start Claude Code with the harness plugin
- `make setup`: run once; enables the git pre-commit secret scan (needs `brew install gitleaks`)

## Conventions
- Python 3.12 via uv; add dependencies with `uv add`, never edit `uv.lock` by hand
- Tests sit beside the feature they cover
- Every feature keeps the standing rules in `specs/000-standing-rules.md`; reviewers cite them by number
- One pull request does one thing
- Commits carry no AI attribution trailers
- Commit messages that mention `.env` are blocked by the env guard: refer to `.env.example` or use `-F <file>`

## Build loop
1. Interview to a spec in `specs/`
2. Scaffold the feature folder
3. Implement in small steps; `make check` must pass
4. Independent review with fresh context; the author never reviews alone
5. Write learnings back to the nearest `AGENTS.md`

## Secrets
- `.env` holds only `keychain:<service>` references; real values live in macOS Keychain
- Agents never read `.env` or `.envrc` and never query the keychain (standing rule #12)
- Pushes, PRs and merges follow the merge gate (`plugins/fde-harness/scripts/merge_gate.py`); repo secrets are set by the human.

## Off-limits
- `docs/assets/**`: private, gitignored
- `uv.lock`: only changed through `uv`
- `.claude/settings*.json` and `.claude/fde-harness.json`: human-owned

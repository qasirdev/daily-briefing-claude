# daily-briefing-claude

A personal daily-briefing app, built with a Claude Code harness packaged as the `fde-harness` plugin.

- `make setup`: run once; enables the git pre-commit secret scan (needs gitleaks)
- `make check`: lint, typecheck, test, context budget, pinned actions
- `make claude`: start Claude Code with the harness
- Harness details: [plugins/fde-harness/README.md](plugins/fde-harness/README.md)

The full write-up comes in Phase 3.

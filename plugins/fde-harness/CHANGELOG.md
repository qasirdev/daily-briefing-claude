# fde-harness changelog

`version` in `.claude-plugin/plugin.json` names the newest section here.

## 0.2.0

- Installable from the `qasirdev-tools` marketplace (`.claude-plugin/marketplace.json` at the repo root) and usable in any git repo: no `backend/`, `specs/` or `make check` needed.
- New `/fde-harness:setup` skill (human-started, asks first): installs the pre-commit secret scan into `.githooks/`, sets `core.hooksPath` only if it is unset, and creates a starter standing-rules file and `.claude/fde-harness.json` only when they are missing. It never overwrites anything.
- Stop gate: runs `test_command` from `.claude/fde-harness.json`, else `make check` when `make -n check` succeeds, else skips with `fde-harness: no test command configured`.
- New optional config keys, read with defaults: `features_dir` (default `backend/app/features`, used by `scaffold.py` and `feature-scaffold`) and `rules_file` (default `specs/000-standing-rules.md`, used by both reviewer agents).
- The git pre-commit hook is standalone (stdlib only), so a copy works outside the plugin. The commit guard accepts a `core.hooksPath` directory holding an exact copy of it.
- `eval-writer` lists exactly what it reads, bans the export command, the database and the app, and writes drafts to the git-ignored evals drafts dir instead of the golden set.
- Manifest gains `license`, `repository`, `homepage` and `keywords`. CI validates the marketplace and the plugin with a pinned Claude Code CLI (`claude plugin validate --strict`).

## 0.1.0

- Hooks (commit guard, env guard, format on edit, Stop test gate), the git pre-commit secret scan, the `reviewer` and `security-reviewer` agents, and the `interview-to-spec`, `feature-scaffold`, `adr`, `review`, `eval-writer` and `release-check` skills.

---
name: setup
description: Set up fde-harness in the current git repo after the user confirms - install the pre-commit secret scan into .githooks/, create a starter standing-rules file and .claude/fde-harness.json if missing. Never overwrites anything.
disable-model-invocation: true
---

# Setup

Run from anywhere inside the user's git repo. Needs git and Python 3; `make` is optional.

## 1. Look, change nothing

Run these read-only checks from the repo root (`git rev-parse --show-toplevel`; if that fails, say this is not a git repo and stop):

- `git config --get core.hooksPath` (exit 1 means unset)
- `test -e .githooks/pre-commit` and, if it exists, `cmp -s "${CLAUDE_PLUGIN_ROOT}/githooks/pre-commit" .githooks/pre-commit`
- Read `.claude/fde-harness.json` if it exists. The rules file is its `rules_file` key, default `specs/000-standing-rules.md`. If that value is not a relative path inside the repo, say so and stop.
- `test -e <rules file>`
- `command -v gitleaks` and `command -v python3`

## 2. Confirm

Show the user a short plan: each item below as "will create" or "already there, left alone". Ask the user to confirm, and do nothing until they say yes.

## 3. Pre-commit secret scan

- If `core.hooksPath` is already set: when it is `.githooks` and `.githooks/pre-commit` matches the plugin's copy (`cmp -s` above), this step is done. Otherwise stop here and show the current value. Explain that the commit guard blocks agent commits until `core.hooksPath` points at a directory holding an exact copy of `${CLAUDE_PLUGIN_ROOT}/githooks/pre-commit`, and that the user decides how to combine it with their current hooks. Do not run the later steps until the user says how to go on.
- If `.githooks/pre-commit` exists but differs from the plugin's copy, stop and show both paths. Do not replace it.
- Otherwise copy it without clobbering, then make it executable:
  `mkdir -p .githooks && cp -n "${CLAUDE_PLUGIN_ROOT}/githooks/pre-commit" .githooks/pre-commit && chmod +x .githooks/pre-commit`
- Ask the user to run this one command themselves, in a terminal or as `! git config core.hooksPath .githooks` in Claude Code. The commit guard never lets an agent change `core.hooksPath`, by design.
- After they have run it, check: `git config --get core.hooksPath` prints `.githooks`.

## 4. Standing rules

If the rules file is missing, create it from the template without clobbering:
`mkdir -p "$(dirname <rules file>)" && cp -n "${CLAUDE_PLUGIN_ROOT}/templates/standing-rules.md" <rules file>`
Tell the user to read and edit it: the reviewer agents cite it by number and answer `unsure` without it.

## 5. Config

Write `.claude/fde-harness.json` only if it is absent (check with `test -e` right before writing). Ask the user for:

- `test_command`: the command the Stop gate runs (for example `pytest -q` or `npm test`). If they have none, leave the key out: the gate then uses `make check` when that target exists, else skips.
- `features_dir`: where `feature-scaffold` creates folders (default `backend/app/features`).

Write only the keys they gave, plus `rules_file` when it is not the default. Keep it valid JSON.

## 6. gitleaks

If `command -v gitleaks` found nothing, tell the user to install it: `brew install gitleaks` on macOS, or their platform's package or a release from https://github.com/gitleaks/gitleaks. Until then the pre-commit hook blocks every commit (it fails closed).

## 7. Report

List what was created and what was left alone, with paths.

## Rules

- Never overwrite: not `core.hooksPath`, not an existing `.githooks/pre-commit`, not the `rules_file`, not `.claude/fde-harness.json`.
- Change nothing before the user confirms in step 2.
- Never commit, push, or use `--no-verify`.

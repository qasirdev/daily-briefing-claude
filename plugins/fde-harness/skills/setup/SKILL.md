---
name: setup
description: Set up fde-harness in the current git repo after the user confirms - install the pre-commit secret scan into .githooks/, create a starter standing-rules file and .claude/fde-harness.json if missing. Never overwrites without explicit confirmation; the only overwrite is the confirmed hook upgrade.
disable-model-invocation: true
---

# Setup

Run from anywhere inside the user's git repo. Needs git and Python 3; `make` is optional.

## 1. Look, change nothing

Run these read-only checks from the repo root (`git rev-parse --show-toplevel`; if that fails, say this is not a git repo and stop):

- `git config --get core.hooksPath` (exit 1 means unset)
- `test -e .githooks/pre-commit` and, if it exists, `cmp -s "${CLAUDE_PLUGIN_ROOT}/githooks/pre-commit" .githooks/pre-commit`
- Read `.claude/fde-harness.json` if it exists. If it is not valid JSON, or not a JSON object, report `fde-harness: invalid .claude/fde-harness.json` and stop: never treat it as absent and never rewrite it. The rules file is its `rules_file` key, default `specs/000-standing-rules.md`. If that value is not a relative path inside the repo, say so and stop.
- `test -e <rules file>`
- `command -v gitleaks` and `command -v python3`
- If `core.hooksPath` is unset: the hooks git runs today, `ls "$(git rev-parse --git-path hooks)"`, ignoring names that end in `.sample`. Note their names only; never read or print their contents.

## 2. Confirm

Show the user a short plan: each item below as "will create" or "already there, left alone". If `core.hooksPath` is unset, warn first that setting it to `.githooks` disables every hook in `.git/hooks` (git runs hooks from one directory only), and list the hooks found in step 1 by name only (or say there are none). Ask the user to confirm, and do nothing until they say yes.

## 3. Pre-commit secret scan

- If `core.hooksPath` is already set to anything but `.githooks`, stop here and show the current value. Explain that the commit guard blocks agent commits until `core.hooksPath` points at a directory holding an exact copy of `${CLAUDE_PLUGIN_ROOT}/githooks/pre-commit`, and that the user decides how to combine it with their current hooks. Do not run the later steps until the user says how to go on.
- If `.githooks/` holds any `*.py`, `*.pyc`, `*.so`, `*.pyd`, `*.pth` or any subdirectory (such as `__pycache__/`), list them and stop: Python could import them in place of the stdlib, so the commit guard refuses that directory. Never delete them; the user decides.
- If `.githooks/pre-commit` matches the plugin's copy (`cmp -s` above), the copy is done.
- If `.githooks/pre-commit` differs (an older fde-harness hook after a plugin upgrade, or the user's own hook), show a diff summary: `git diff --no-index --stat .githooks/pre-commit "${CLAUDE_PLUGIN_ROOT}/githooks/pre-commit"`, then the first lines of the full diff. Ask, as its own question, whether to replace it with the installed plugin's copy. Only after an explicit yes to that replacement: `cp "${CLAUDE_PLUGIN_ROOT}/githooks/pre-commit" .githooks/pre-commit && chmod +x .githooks/pre-commit`. On anything else, leave it and say that agent commits stay blocked until it matches.
- If `.githooks/pre-commit` is missing, copy it without clobbering, then make it executable:
  `mkdir -p .githooks && cp -n "${CLAUDE_PLUGIN_ROOT}/githooks/pre-commit" .githooks/pre-commit && chmod +x .githooks/pre-commit`
- If `core.hooksPath` is unset, ask the user to run this one command themselves, in a terminal or as `! git config core.hooksPath .githooks` in Claude Code. The commit guard never lets an agent change `core.hooksPath`, by design. Afterwards check that `git config --get core.hooksPath` prints `.githooks`.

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

Before you report the hook as set up, check `.githooks/` once more, exactly as the commit guard will: `cmp -s` with the plugin's copy, `test -x .githooks/pre-commit`, `git config --get core.hooksPath` prints `.githooks`, and no `*.py`, `*.pyc`, `*.so`, `*.pyd`, `*.pth` or any subdirectory (such as `__pycache__/`) beside it. Never report success when any of these fails: say that agent commits stay blocked and which check failed.

## Rules

- Never overwrite: not `core.hooksPath`, not the `rules_file`, not `.claude/fde-harness.json`, and not an existing `.githooks/pre-commit`, except the upgrade replace in step 3 after the user explicitly confirms that replacement.
- Never delete anything.
- Change nothing before the user confirms in step 2.
- Never commit, push, or use `--no-verify`.

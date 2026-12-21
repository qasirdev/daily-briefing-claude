# fde-harness changelog

`version` in `.claude-plugin/plugin.json` names the newest section here.

## 0.2.0

**Upgrading from an earlier copy of the hook:** the commit guard trusts `.githooks/pre-commit` only while it equals the installed plugin's `githooks/pre-commit`. After a plugin update that changes the hook, agent commits are blocked until you run `/fde-harness:setup` again and confirm the replacement it offers (it shows the diff first).


- Installable from the `qasirdev-tools` marketplace (`.claude-plugin/marketplace.json` at the repo root) and usable in any git repo: no `backend/`, `specs/` or `make check` needed.
- New `/fde-harness:setup` skill (human-started, asks first): copies the pre-commit secret scan into `.githooks/`, asks you to run `git config core.hooksPath .githooks` yourself when it is unset (the commit guard never lets an agent change it), and creates a starter standing-rules file and `.claude/fde-harness.json` only when they are missing. It overwrites nothing without your explicit confirmation: the only overwrite is replacing an outdated `.githooks/pre-commit` after you confirm (the upgrade step). Before you confirm, it warns that setting `core.hooksPath` disables the hooks in `.git/hooks` and lists them by name. It refuses to report success on a `.githooks/` the commit guard would block.
- Stop gate: runs `test_command` from `.claude/fde-harness.json`, else `make check` when `make -n check` succeeds, else skips with `fde-harness: no test command configured`. A present but invalid `test_command` exits 1 with `fde-harness: invalid test_command in .claude/fde-harness.json` (shown to you, never blocks Claude). A malformed `.claude/fde-harness.json` (not JSON, or not an object) is reported the same way, as `fde-harness: invalid .claude/fde-harness.json` with exit 1, by the Stop gate and `scaffold.py`, and the reviewer agents answer `VERDICT: unsure`; only an absent file means no config.
- New optional config keys, read with defaults: `features_dir` (default `backend/app/features`, used by `scaffold.py` and `feature-scaffold`) and `rules_file` (default `specs/000-standing-rules.md`, used by both reviewer agents).
- The git pre-commit hook is standalone (stdlib only), so a copy works outside the plugin. It runs as `python3 -I` (shebang `#!/usr/bin/env -S python3 -I`) and strips its own directory from `sys.path`, so a planted `shutil.py` or `.pyc` beside it cannot replace the scan.
- The commit guard accepts a `core.hooksPath` directory holding an exact copy of the hook and no `*.py`, `*.pyc`, `*.so`, `*.pyd`, `*.pth` or subdirectories (such as `__pycache__/`), and refuses a commit whose command also mentions the hooks directory (a swap earlier in the same command).
- New `eval-writer` skill: drafts an eval case from the shape of item feedback (a `*.shape.jsonl` export or text you type), with invented data only. It lists exactly what it reads, bans the export command, the database and the app, and writes drafts to the git-ignored evals drafts dir instead of the golden set.
- New `release-check` skill: the checklist before pushing a release tag (main green, a CHANGELOG entry and the plugin version read from the commit being tagged, public repo, tag commit on main), then the GHCR visibility and attestation checks after the release. It never tags or publishes.
- Manifest gains `license`, `repository`, `homepage` and `keywords`. CI validates the marketplace and the plugin with a pinned Claude Code CLI (`claude plugin validate --strict`).

## 0.1.0

- Hooks (commit guard, env guard, format on edit, Stop test gate), the git pre-commit secret scan, the `reviewer` and `security-reviewer` agents, and the `interview-to-spec`, `feature-scaffold`, `adr` and `review` skills.

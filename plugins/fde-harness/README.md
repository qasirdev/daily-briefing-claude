# fde-harness

A Claude Code plugin that gives a repo a guarded, repeatable way of working with an agent. It was built for `daily-briefing-claude` and works in any git repo.

## Install in your repo

In Claude Code, from inside your repo:

```
/plugin marketplace add qasirdev/daily-briefing-claude
/plugin install fde-harness@qasirdev-tools
/fde-harness:setup
```

On Claude Code 2.1.275 or later the first two lines can be one: `/plugin install fde-harness --marketplace qasirdev/daily-briefing-claude`.

`/fde-harness:setup` asks before it changes anything and never overwrites without your explicit confirmation; the only overwrite it ever makes is the confirmed hook upgrade below. It copies the pre-commit secret scan into `.githooks/`, asks you to run `git config core.hooksPath .githooks` yourself (only if `core.hooksPath` is unset), and creates a starter standing-rules file and `.claude/fde-harness.json` only when they are missing.

**Upgrading.** The commit guard trusts `.githooks/pre-commit` only while it is byte-identical to the installed plugin's hook, and only while `.githooks/` holds no `*.py`, `*.pyc`, `*.so`, `*.pyd`, `*.pth` or subdirectories (such as `__pycache__/`). After a plugin update changes the hook, agent commits are blocked: run `/fde-harness:setup` again, read the diff it shows, and confirm the replacement.

What it assumes:
- git, and Python 3 on `PATH` (the hooks are stdlib-only Python scripts);
- `gitleaks` for the pre-commit scan (`brew install gitleaks`, or your platform's package);
- `make` is optional: the Stop gate runs `test_command` from `.claude/fde-harness.json`, else `make check` when that target exists, else it skips with `fde-harness: no test command configured`. A present but invalid `test_command` is reported (`fde-harness: invalid test_command in .claude/fde-harness.json`, exit 1: shown to you, Claude is not blocked). So is a malformed file (not JSON, or not an object): `fde-harness: invalid .claude/fde-harness.json`, exit 1; only an absent file means no config.

Optional keys in `.claude/fde-harness.json` (each read with a default):

| Key | Default | Used by |
|---|---|---|
| `test_command` | `make check` if that target exists, else none | the Stop gate |
| `features_dir` | `backend/app/features` | `scaffold.py`, `feature-scaffold` |
| `rules_file` | `specs/000-standing-rules.md` | the `reviewer` and `security-reviewer` agents |

Until setup has run, the commit guard blocks agent commits, because the secret scan is not active yet.

## What is in the plugin

Hooks (`hooks/hooks.json`, scripts in `scripts/`):
- `hook_secret_scan.py`: blocks `git commit` calls that would skip the pre-commit hook (`--no-verify`, `-n`, hook-path tricks).
- `hook_protect_env.py`: blocks reading `.env`/`.envrc` and keychain or `op` queries.
- `hook_format_on_edit.py`: formats each edited file with the project's own formatter.
- `hook_test_gate.py`: on Stop, runs the project's test command (see above) and keeps the agent working if it fails.

Git pre-commit hook (`githooks/pre-commit`): runs `gitleaks` on the staged diff. It is standalone, so setup copies it into your repo.

Agents (`agents/`): `reviewer` (correctness and design) and `security-reviewer` (secrets, injection, auth), both read-only and run in a fresh context.

Skills (`skills/`):
- `interview-to-spec`: interviews you, then writes `specs/<NNN>-<slug>.md`.
- `feature-scaffold`: creates `<features_dir>/<name>/` and fills in its `AGENTS.md`.
- `adr`: writes `docs/adr/<NNNN>-<slug>.md`.
- `eval-writer`: drafts an eval case from a `*.shape.jsonl` feedback export into the git-ignored drafts dir (invented data only).
- `review`: runs both reviewers in parallel and prints a verdict for the PR body.
- `setup`: installs the harness in a repo (see above); only you can start it.
- `release-check`: the human's checklist before pushing a release tag, and the attestation checks after (never tags or releases).

Scripts: `scaffold.py` (numbering and feature folders), `check_context_budget.py` (line limits for `CLAUDE.md`, `AGENTS.md` and rules), `check_pinned_actions.py` (CI actions pinned to SHAs). Templates for specs, feature `AGENTS.md` and ADRs are in `templates/`.

## Setup in this repo

1. Run `make setup` once. It enables the git pre-commit hook.
2. Install gitleaks: `brew install gitleaks`.
3. Start Claude with `make claude` (auto mode).

Notes:
- `make setup` sets `core.hooksPath`, which replaces any existing `.git/hooks`.
- Commits from your own IDE or terminal also run the pre-commit hook, so they need gitleaks installed too.
- `.claude/fde-harness.json` sets the Stop gate's command (`test_command`, here `make check`).
- Disable the gate with `FDE_HARNESS_TEST_GATE=off` (used in CI review).

## The loop

interview -> spec -> scaffold -> build -> review -> PR

1. `interview-to-spec`: agree What, Constraints and numbered Acceptance checks.
2. `feature-scaffold`: create the feature folder and its `AGENTS.md`.
3. Build: one test per acceptance check, then the code. The Stop gate runs the test command.
4. `review`: independent verdict from both reviewers.
5. Open the PR with the verdict in its body.

Skills never commit or push. You do that.

## Merge gate

`scripts/merge_gate.py <pr> --repo <owner/name> --reviewer <login> [--merge]` decides whether a PR may be merged. It passes only when the PR is open, not a draft and mergeable, at least one check ran, every check finished green (skipped and neutral count as green), and the reviewer's latest verdict comment is `VERDICT: approve` with a `Reviewed-Head:` footer equal to the PR's current head commit. A new push changes the head, so an older approve stops counting, and `--merge` passes `--match-head-commit` so the merge fails if the head moved. Residual: the review comment is posted from the same GitHub account as the author, so the footer records that a fresh-context subagent reviewed the head; the gate proves the head was reviewed, not who reviewed it.

## Trust model

Use this plugin only in workspaces you trust. The format hook prefers the project's own `.venv` and `node_modules` tools, and the Stop gate runs the project's own test command (or `make -n check` to find one), so a hostile repo could run code through them. Claude Code's workspace trust must be granted before project hooks run. The hooks are defence in depth; CI (including gitleaks over everything pushed) is the authoritative gate.

## Known limits

Commit guard (a miss only lets an agent skip the local hook, not get a secret past CI):
- Commits created without pre-commit: cherry-pick, revert, rebase, am, merge, commit-tree. `git push --no-verify` is out of scope.
- Runtime values are not expanded: `git -C "$PWD"`, `cd $DIR`, `git $X -n`, or text built with `printf` or base64.
- Code run through things it does not model: scripts written to disk, `su -c`, `script -c`, `env -S`, `python -c` without a pipe, `find -exec sh -c`, `--exec-path`, edits to `.git/config` with a file tool.
- A quoted `;` in commit args (`git commit -m x ';' -n`) cannot be told from a real one, and a spoofed heredoc can hide text as data.
- False positives (it blocks, never allows): `-mnice`-style flag clusters, `'$(git commit -n)'` in single quotes, piping anything mentioning "git" and "commit" to an interpreter, `git config core.hooksPath` read without a flag, and aliases for a `-C` directory that does not exist yet.
- Piping commit text into a shell through wrappers with options (`timeout 5 bash`, `sudo -u x bash`, `env -i bash`, `nice bash`) is not caught.
- The hook check is best effort and per command. The guard checks the hook before a commit command runs, and refuses a commit whose command mentions the hooks directory, such as `cp evil .githooks/pre-commit && git commit`. The names it matches, case-insensitively, are the raw `core.hooksPath` value, its absolute and resolved paths, and its lexical and resolved repo-relative paths (for a hooks directory outside the repo, the resolved path relative to the repo). Path aliases are NOT caught: a route that never spells one of the matched names gets through, such as a pre-existing symlink to the hooks directory (`cp evil hk/pre-commit` with `hk -> .githooks`), a symlinked repo parent, a `cd ..` into a parent before naming a hooks directory outside the repo, or a case-only alias on a case-sensitive file system. A path that still spells a matched name is caught, `..` or not: `cp ../evil ../repo/.githooks/pre-commit && git commit` is blocked. So does a hook swapped through globs, variables, quoting, scripts or a background process. The isolated `python3 -I` hook protects the hook itself from stdlib shadowing; CI gitleaks over everything pushed is the authoritative gate.
- False positive: any commit command that mentions the hooks directory is blocked, for example `git add plugins/fde-harness/githooks/pre-commit && git commit` in this repo, or a `-m` message naming it. Run `git add` separately, or use `-F <file>`.
- The hook's worst case is 45 s against a 60 s timeout; if Claude Code killed it, it would fail open.

Env guard:
- Obfuscated names (`.e''nv`), variables and globs (`.e*`) get past it.
- `op` behind wrappers that take flags (`sudo -u x op`) is not seen.
- A `.env/` directory (for example a virtualenv) is blocked.
- It may over-match a harmless command that merely names `.env`. The references-only `.env` and the settings deny rules are the other layers.

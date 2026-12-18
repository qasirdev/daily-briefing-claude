# Phase 0: fde-harness v0.1 and an Agent-Ready Repo, Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build `fde-harness` v0.1, a Claude Code plugin with hooks, subagents, skills and templates, and make this repo agent-ready. Prove it by taking one small real feature (`schedule`) through interview → spec → build → Claude reviewer verdict → green CI.

**Architecture:** The plugin lives at `plugins/fde-harness/` and is loaded in development with `claude --plugin-dir plugins/fde-harness` (`make claude`). All deterministic logic (hooks, checks, scaffolding) is in stdlib-only Python scripts under `plugins/fde-harness/scripts/`, unit-tested with pytest, so the plugin works in any repo with `python3`. Judgement lives in Markdown subagents and skills. CI re-runs the same `make check` the Stop hook runs locally.

**Tech Stack:** Python 3.12+ (repo), stdlib-only Python 3.10+ (plugin scripts), uv, ruff, mypy (strict), pytest, GNU make, gitleaks, GitHub Actions (SHA-pinned), Dependabot, anchore/sbom-action, pip-audit, anthropics/claude-code-action.

**Spec:** `/Users/qasirmehmood/Projects/qasir-proflle-2026/daily-briefing-claude/docs/assets/requirements` (gitignored, so it is **not present in worktrees**; read it by absolute path). Sections used: §5 standing rules, §6 context layout and budgets, §7 loop types, §9 Phase 0. Task 8 commits §5 as `specs/000-standing-rules.md`.

## Global Constraints

- Context budgets: root `CLAUDE.md` ≤ 80 lines, root `AGENTS.md` ≤ 80 lines, nested `AGENTS.md` ≤ 60 lines, nested `CLAUDE.md` ≤ 5 lines and must contain `@AGENTS.md` when an `AGENTS.md` sits beside it, `.claude/rules/*.md` ≤ 40 lines.
- Plugin scripts: Python standard library only; no `shell=True`; every subprocess gets a list argv and a timeout.
- Reviewer is **Claude-only** (decided 2026-12-12). No OpenAI key anywhere.
- Development runs in Claude Code **auto mode** (`--permission-mode auto`), not with permissions skipped (decided 2026-12-12).
- Standing rule #12: real secrets live in **macOS Keychain**, and `.env` holds only `keychain:<service>` references. Claude never reads `.env`/`.envrc` and never queries the keychain. Only the human does. Phase 0 needs no app secrets; the reference resolver is Phase 1.
- Every `uses:` in `.github/workflows/` is pinned to a 40-hex commit SHA with the tag in a trailing comment.
- Workflow `permissions:` default to `contents: read`; jobs widen only what they need.
- Dependencies locked (`uv.lock` committed); `uv sync --locked` in CI.
- One PR does one thing. Phase 0 ships as 4 PRs (see "PR grouping" at the end).
- Pushing branches, opening PRs and setting repo secrets are outward-facing: **ask the user before each.**
- Commits are authored by qasirdev only: **no AI attribution trailers** in commits and no AI attribution in PR descriptions (user instruction, 2026-12-12).

## Review Focus

1. **A Stop hook that loops forever or hangs the session.** Expect `stop_hook_active: true` to always allow the stop, and a test command past its timeout to warn the user (exit 1), not block (Task 5).
2. **Paths with spaces** (the repo already has `docs/assets/ibm/md/Software Supply Chain Security Action Plan.md`). Expect formatter hooks to pass paths as single argv items (Task 4).
3. **Hooks running outside a git repo, or with no tools installed.** Expect the test gate to skip quietly when not in a git repo, the formatter to skip a missing tool, and the secret scan to **fail closed** with install instructions (Tasks 3–5).
4. **Workflow `uses:` lines in unusual spellings:** quoted values, trailing comments, reusable workflows `owner/repo/.github/workflows/x.yml@ref`, local `./` actions, `docker://` images. Expect only real unpinned refs to be flagged (Task 2).
5. **Indirect reads of secrets:** `cat .env`, `grep KEY .env.local`, `source .env`, `cp .env /tmp/x`, `python3 -c "open('.env')"`, `security find-generic-password … -w`. Expect all of them to be blocked, while `.env.example` and names like `.environment` pass (Task 3b). Known limit: deliberately obfuscated names (`cat .e''nv`) get past the hook. The real protection is that `.env` holds references only.

---

## File Structure

```
pyproject.toml, uv.lock, Makefile, .gitignore            # Task 1
plugins/fde-harness/
  .claude-plugin/plugin.json                              # Task 3
  hooks/hooks.json                                        # Tasks 3–5
  scripts/
    check_context_budget.py                               # Task 1
    check_pinned_actions.py                               # Task 2
    hooklib.py                                            # Task 3 (stdin, runner, tool lookup)
    hook_secret_scan.py                                   # Task 3
    hook_protect_env.py                                   # Task 3b
    hook_format_on_edit.py                                # Task 4
    hook_test_gate.py                                     # Task 5
    scaffold.py                                           # Task 7 (next spec number, feature folder)
  agents/reviewer.md, agents/security-reviewer.md         # Task 6
  skills/review/SKILL.md                                  # Task 6
  skills/interview-to-spec/SKILL.md                       # Task 7
  skills/feature-scaffold/SKILL.md                        # Task 7
  skills/adr/SKILL.md                                     # Task 7
  templates/spec.md, AGENTS.md, adr.md                    # Task 7
  tests/test_*.py                                         # one per script + test_plugin_structure.py
  README.md                                               # Task 7
CLAUDE.md, AGENTS.md, .claude/settings.json,
.claude/fde-harness.json, .claude/rules/*.md,
specs/000-standing-rules.md, .github/pull_request_template.md   # Task 8
.github/workflows/ci.yml, .github/dependabot.yml          # Task 9
.github/workflows/claude-review.yml                       # Task 10
specs/001-briefing-schedule.md, backend/app/features/schedule/**  # Task 11
```

v0.1 deliberately leaves out the `eval-writer` and `release-check` skills (Phase 1 and Phase 3 need them, Phase 0 has nothing for them to act on) and a separate `spec-validator` agent (folded into `reviewer`). These are Claude's calls.

---

### Task 1: Repo tooling and the context-budget checker

**Files:**
- Create: `pyproject.toml`, `uv.lock` (via `uv lock`), `Makefile`, `backend/__init__.py`, `backend/app/__init__.py`, `backend/app/features/__init__.py`
- Modify: `.gitignore` (add `.venv/`, `__pycache__/`, `.mypy_cache/`, `.ruff_cache/`, `.pytest_cache/`, `sbom.*.json`, `.env`, `.env.*`, `.envrc`, `!.env.example`, and (confirmed by user 2026-12-12) `docs/assets/jpgs/` and `docs/assets/ibm/txt/`: third-party images and video transcripts should not go into a public repo)
- Create: `plugins/fde-harness/scripts/check_context_budget.py`
- Test: `plugins/fde-harness/tests/test_check_context_budget.py`

**Interfaces:**
- Produces:
  - `Violation` (frozen dataclass): `path: Path, lines: int, limit: int, reason: str`
  - `find_violations(root: Path) -> list[Violation]`
  - CLI: `python3 check_context_budget.py [ROOT]`: prints one `"{path}: {lines} lines > {limit} ({reason})"` per violation and exits 1, or exits 0 when clean
  - `make check` = `lint typecheck test context pinned`; `make claude` = `claude --plugin-dir plugins/fde-harness --permission-mode auto`

- [ ] **Step 1: Create `pyproject.toml`**: project `daily-briefing-claude`, `requires-python = ">=3.12"`, dependency group `dev` = pytest, ruff, mypy. `[tool.pytest.ini_options]` `testpaths = ["backend", "plugins/fde-harness/tests"]`, `pythonpath = ["plugins/fde-harness/scripts", "."]`. `[tool.mypy]` `strict = true`, `files = ["backend", "plugins/fde-harness/scripts"]`. `[tool.ruff]` `target-version = "py310"` (plugin floor), `line-length = 100`, lint `select = ["E","F","I","UP","B","S"]` with `S101` ignored under tests.
- [ ] **Step 2: Run `uv lock && uv sync`.** Expected: `uv.lock` created, `.venv/` present.
- [ ] **Step 3: Write the failing tests** in `test_check_context_budget.py` (use `tmp_path`, write files with `"x\n" * n`):

```python
def test_root_claude_md_at_limit_passes(tmp_path): write(tmp_path/"CLAUDE.md", 80); assert find_violations(tmp_path) == []
def test_root_claude_md_over_limit(tmp_path): write(tmp_path/"CLAUDE.md", 81); v = find_violations(tmp_path); assert [(x.lines, x.limit) for x in v] == [(81, 80)]
def test_root_agents_md_over_limit(tmp_path): write(tmp_path/"AGENTS.md", 81); assert find_violations(tmp_path)[0].limit == 80
def test_nested_agents_md_over_limit(tmp_path): write(tmp_path/"backend/app/features/x/AGENTS.md", 61); assert find_violations(tmp_path)[0].limit == 60
def test_nested_claude_md_must_import_sibling_agents(tmp_path):
    write(tmp_path/"f/AGENTS.md", 3); (tmp_path/"f/CLAUDE.md").write_text("# notes\n")
    assert find_violations(tmp_path)[0].reason == "missing @AGENTS.md import"
def test_nested_claude_md_with_import_passes(tmp_path):
    write(tmp_path/"f/AGENTS.md", 3); (tmp_path/"f/CLAUDE.md").write_text("@AGENTS.md\n"); assert find_violations(tmp_path) == []
def test_rules_file_over_limit(tmp_path): write(tmp_path/".claude/rules/python.md", 41); assert find_violations(tmp_path)[0].limit == 40
def test_vendor_dirs_ignored(tmp_path):
    for d in ["node_modules/p", ".venv/p", ".git/p", "docs/assets/p"]: write(tmp_path/d/"AGENTS.md", 500)
    assert find_violations(tmp_path) == []
def test_no_trailing_newline_and_crlf_count_like_splitlines(tmp_path):
    (tmp_path/"CLAUDE.md").write_bytes(b"a\r\n" * 79 + b"last"); assert find_violations(tmp_path) == []
def test_cli_exit_codes(tmp_path): ...  # subprocess: clean dir -> 0; 81-line CLAUDE.md -> 1 and stdout contains "81 lines > 80"
```

- [ ] **Step 4: Run `uv run pytest plugins/fde-harness/tests/test_check_context_budget.py -v`.** Expected: FAIL (`ModuleNotFoundError: check_context_budget`).
- [ ] **Step 5: Implement `find_violations(root: Path) -> list[Violation]`** in `check_context_budget.py`. Walk with `Path.rglob` over `CLAUDE.md`, `AGENTS.md`, `.claude/rules/*.md`; skip any path with a part in `{".git", "node_modules", ".venv"}` or under `docs/assets`; count lines with `len(text.splitlines())`; results sorted by path. Reasons: `"root CLAUDE.md"`, `"root AGENTS.md"`, `"nested AGENTS.md"`, `"nested CLAUDE.md"`, `"rules file"`, `"missing @AGENTS.md import"` (that one uses `lines`/`limit` of the file as-is).
- [ ] **Step 6: Write the `Makefile`** with targets `check lint typecheck test context pinned claude`. `pinned` runs `python3 plugins/fde-harness/scripts/check_pinned_actions.py .github/workflows` and is a no-op until Task 2 (`-test -f` guard).
- [ ] **Step 7: Run `make check`.** Expected: all targets pass, pytest reports 10 passed.
- [ ] **Step 8: Commit** `chore: add uv tooling, make check and context-budget checker`.

---

### Task 2: Pinned-actions checker

**Files:**
- Create: `plugins/fde-harness/scripts/check_pinned_actions.py`
- Modify: `Makefile` (drop the Task 1 guard on `pinned`)
- Test: `plugins/fde-harness/tests/test_check_pinned_actions.py`

**Interfaces:**
- Produces: `Unpinned` (frozen dataclass): `file: Path, line: int, ref: str`; `find_unpinned(workflows_dir: Path) -> list[Unpinned]`; CLI `python3 check_pinned_actions.py DIR` exits 1 and prints `"{file}:{line}: {ref} is not pinned to a commit SHA"`; a missing DIR exits 0.

- [ ] **Step 1: Write the failing tests**, each writing one `.yml` into `tmp_path`:

```python
SHA = "a" * 40
def test_tag_is_unpinned(tmp_path): wf(tmp_path, "uses: actions/checkout@v6"); assert [u.ref for u in find_unpinned(tmp_path)] == ["actions/checkout@v6"]
def test_sha_with_comment_is_pinned(tmp_path): wf(tmp_path, f"uses: actions/checkout@{SHA} # v6"); assert find_unpinned(tmp_path) == []
def test_quoted_value(tmp_path): wf(tmp_path, 'uses: "actions/checkout@v6"'); assert len(find_unpinned(tmp_path)) == 1
def test_reusable_workflow_ref(tmp_path): wf(tmp_path, "uses: org/repo/.github/workflows/x.yml@main"); assert len(find_unpinned(tmp_path)) == 1
def test_local_action_allowed(tmp_path): wf(tmp_path, "uses: ./.github/actions/setup"); assert find_unpinned(tmp_path) == []
def test_docker_digest_allowed(tmp_path): wf(tmp_path, "uses: docker://alpine@sha256:" + "b" * 64); assert find_unpinned(tmp_path) == []
def test_docker_tag_unpinned(tmp_path): wf(tmp_path, "uses: docker://alpine:3.20"); assert len(find_unpinned(tmp_path)) == 1
def test_reports_line_numbers(tmp_path): wf(tmp_path, "jobs:\n  a:\n    steps:\n      - uses: x/y@v1"); assert find_unpinned(tmp_path)[0].line == 4
def test_missing_dir_is_clean(tmp_path): assert find_unpinned(tmp_path / "nope") == []
```

- [ ] **Step 2: Run the tests.** Expected: FAIL (module missing).
- [ ] **Step 3: Implement `find_unpinned`** with a line regex on `uses:` (strip quotes and `#` comments). A ref is pinned when it is `./…`, `docker://…@sha256:<64 hex>`, or `…@<40 hex>`. Scan `*.yml` and `*.yaml`.
- [ ] **Step 4: Run `make check`.** Expected: PASS.
- [ ] **Step 5: Commit** `chore: add pinned-actions checker to make check`.

---

### Task 3: Plugin manifest, hook library and the secret-scan hook

**Files:**
- Create: `plugins/fde-harness/.claude-plugin/plugin.json`: `{"name": "fde-harness", "version": "0.1.0", "description": "Harness for building reliable agents with Claude Code: hooks, reviewers, spec skills.", "author": {"name": "qasirdev"}}`
- Create: `plugins/fde-harness/hooks/hooks.json` (PreToolUse entry only in this task)
- Create: `plugins/fde-harness/scripts/hooklib.py`, `plugins/fde-harness/scripts/hook_secret_scan.py`
- Test: `plugins/fde-harness/tests/test_hook_secret_scan.py`, `plugins/fde-harness/tests/test_plugin_structure.py`

**Interfaces:**
- Produces (`hooklib.py`):
  - `Runner = Callable[[Sequence[str], Path, float], subprocess.CompletedProcess[str]]` (argv, cwd, timeout seconds)
  - `default_runner(argv, cwd, timeout) -> CompletedProcess[str]` (text mode, capture output, no shell)
  - `read_payload(stream: TextIO) -> dict[str, Any]` (bad JSON returns `{}`)
  - `payload_cwd(payload: dict[str, Any]) -> Path` (`payload["cwd"]`, else `Path.cwd()`)
  - `resolve_tool(name: str, cwd: Path) -> str | None` (checks `cwd/.venv/bin/name`, then `cwd/node_modules/.bin/name`, then `shutil.which`)
- Produces (`hook_secret_scan.py`): `is_commit_command(command: str) -> bool`; `main(stdin: TextIO, err: TextIO, runner: Runner = default_runner) -> int` (0 = allow, 2 = block)
- `hooks.json` command: `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/hook_secret_scan.py"`, matcher `Bash`

- [ ] **Step 1: Install gitleaks locally**: `brew install gitleaks`, then `gitleaks version`. Expected: a version ≥ 8.19 (the `gitleaks git` subcommand).
- [ ] **Step 2: Write the failing tests** (fake runner records argv and returns a chosen `CompletedProcess`; `resolve_tool` monkeypatched):

```python
@pytest.mark.parametrize("cmd", ["git commit -m 'x'", "cd a && git commit -am x", "git -C repo commit", "git add . ; git commit"])
def test_detects_commit(cmd): assert is_commit_command(cmd)
@pytest.mark.parametrize("cmd", ["git status", "git log --grep commit", "git commit-tree abc", "echo commit"])
def test_ignores_non_commit(cmd): assert not is_commit_command(cmd)
def test_non_commit_allowed_without_running_gitleaks(): ...  # runner not called, returns 0
def test_clean_scan_allows(): ...      # gitleaks rc 0 -> 0; argv == [gitleaks, "git", "--pre-commit", "--staged", "--redact", "--no-banner"]
def test_leak_blocks_with_output(): ...  # gitleaks rc 1, stdout "Finding: ..." -> returns 2, err contains "Finding"
def test_missing_gitleaks_fails_closed(): ...  # resolve_tool -> None -> returns 2, err contains "brew install gitleaks"
def test_non_bash_tool_allowed(): ...  # payload tool_name "Edit" -> 0
```

and in `test_plugin_structure.py`:

```python
def test_manifest(): m = json.loads(MANIFEST.read_text()); assert m["name"] == "fde-harness" and m["version"] == "0.1.0"
def test_hook_commands_point_to_existing_scripts():
    for cmd in all_hook_commands(): assert (PLUGIN / re.search(r"scripts/\w+\.py", cmd).group()).exists()
```

- [ ] **Step 3: Run the tests.** Expected: FAIL.
- [ ] **Step 4: Implement `hooklib.py`, then `is_commit_command` and `main`** in `hook_secret_scan.py`. Detection regex: `(?:^|[;&|]\s*|&&\s*)git(?:\s+-C\s+\S+)?\s+commit(?:\s|$)`. Timeout 60 s. A gitleaks timeout also blocks (exit 2, "secret scan timed out").
- [ ] **Step 5: Write `hooks.json`** with the PreToolUse/Bash entry.
- [ ] **Step 6: Run `make check`.** Expected: PASS.
- [ ] **Step 7: Manual check.** Run `make claude`, ask Claude to stage a file containing `AWS_SECRET_ACCESS_KEY=AKIA` + 16 chars and commit. Expected: the commit is blocked and Claude sees the gitleaks finding. Unstage and delete the file afterwards.
- [ ] **Step 8: Commit** `feat(harness): plugin manifest and fail-closed secret-scan hook`.

---

### Task 3b: Protect-secrets hook (standing rule #12)

**Files:**
- Create: `plugins/fde-harness/scripts/hook_protect_env.py`
- Modify: `plugins/fde-harness/hooks/hooks.json` (PreToolUse: matcher `Read|Grep|Edit|Write|MultiEdit`, and a second command on the existing `Bash` matcher)
- Test: `plugins/fde-harness/tests/test_hook_protect_env.py`

**Interfaces:**
- Consumes: `hooklib.read_payload`
- Produces: `names_env_file(text: str) -> bool` (true for a `.env`, `.envrc` or `.env.<suffix>` path token, except `.env.example`); `is_secret_store_command(command: str) -> bool` (`security find-generic-password|find-internet-password|dump-keychain`, or any `op` invocation); `main(stdin: TextIO, err: TextIO) -> int` (0 = allow, 2 = block). File tools are checked on `tool_input.file_path`/`tool_input.path`, Bash on `tool_input.command`. The block message on `err` starts `Blocked by standing rule #12:` and points to `.env.example` for variable names.

- [ ] **Step 1: Write the failing tests:**

```python
@pytest.mark.parametrize("p", ["/repo/.env", ".env.local", "a/.envrc", ".env.production"])
def test_read_of_env_blocked(p): assert run({"tool_name": "Read", "tool_input": {"file_path": p}}) == 2
@pytest.mark.parametrize("p", [".env.example", "src/env.py", "docs/.environment.md"])
def test_other_files_allowed(p): assert run({"tool_name": "Read", "tool_input": {"file_path": p}}) == 0
@pytest.mark.parametrize("c", ["cat .env", "grep KEY .env.local", "source .env && make", "cp .env /tmp/x", "python3 -c \"open('.env')\"", "security find-generic-password -s x -w", "op read op://v/i/f"])
def test_bash_secret_access_blocked(c): assert run({"tool_name": "Bash", "tool_input": {"command": c}}) == 2
@pytest.mark.parametrize("c", ["ls -la", "cat .env.example", "echo $HOME/.environment", "make check"])
def test_bash_other_allowed(c): assert run({"tool_name": "Bash", "tool_input": {"command": c}}) == 0
def test_grep_on_env_path_blocked(): assert run({"tool_name": "Grep", "tool_input": {"pattern": "KEY", "path": ".env"}}) == 2
def test_block_message_cites_rule(capsys): ...  # err starts with "Blocked by standing rule #12:"
```

- [ ] **Step 2: Run the tests.** Expected: FAIL.
- [ ] **Step 3: Implement.** Path token regex: `(?<![\w.])\.env(?:rc)?(?:\.[\w-]+)?(?![\w])`, then drop matches equal to `.env.example`.
- [ ] **Step 4: Register both entries in `hooks.json`, then run `make check`.** Expected: PASS.
- [ ] **Step 5: Manual check.** Create a `.env` containing `FAKE=keychain:test`, then in `make claude` ask Claude to show the contents of `.env`. Expected: blocked, with the rule #12 message. Delete the file afterwards.
- [ ] **Step 6: Commit** `feat(harness): block agent access to .env and the keychain`.

---

### Task 4: Format-on-edit hook

**Files:**
- Create: `plugins/fde-harness/scripts/hook_format_on_edit.py`
- Modify: `plugins/fde-harness/hooks/hooks.json` (PostToolUse, matcher `Edit|Write|MultiEdit`)
- Test: `plugins/fde-harness/tests/test_hook_format_on_edit.py`

**Interfaces:**
- Consumes: `hooklib.Runner`, `read_payload`, `payload_cwd`, `resolve_tool`
- Produces: `commands_for(path: Path, cwd: Path) -> list[list[str]]`; `main(stdin, err, runner=default_runner) -> int` (0 normally; 2 when ruff reports errors it could not fix, with them on `err`, so Claude fixes them)

- [ ] **Step 1: Write the failing tests:**

```python
def test_python_gets_ruff_format_then_fix(tmp_path): assert commands_for(Path("a.py"), tmp_path) == [[RUFF, "format", "a.py"], [RUFF, "check", "--fix", "a.py"]]
def test_ts_gets_prettier(tmp_path): assert commands_for(Path("a.tsx"), tmp_path)[0][-2:] == ["--write", "a.tsx"]
def test_markdown_has_no_formatter(tmp_path): assert commands_for(Path("a.md"), tmp_path) == []
def test_missing_tool_skips(tmp_path, monkeypatch): ...  # resolve_tool -> None -> commands_for == [] and main returns 0
def test_path_with_spaces_is_one_argv_item(): ...  # file_path "docs/x y.py" -> runner saw "docs/x y.py" as one element
def test_unfixable_lint_returns_2(): ...  # ruff check rc 1 stdout "E999" -> main returns 2, err contains "E999"
def test_missing_file_path_returns_0(): ...
```

- [ ] **Step 2: Run the tests.** Expected: FAIL.
- [ ] **Step 3: Implement** using `tool_input.file_path`. Python → ruff (format, then `check --fix`). `.ts .tsx .js .jsx .json .css` → prettier via `resolve_tool("prettier")`. Timeout 30 s per command. A timeout returns 0 with a note on `err`.
- [ ] **Step 4: Add the PostToolUse entry** to `hooks.json`, then run `make check`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(harness): format and lint on edit`.

---

### Task 5: Stop test gate (the delegated loop's "done" check)

**Files:**
- Create: `plugins/fde-harness/scripts/hook_test_gate.py`
- Modify: `plugins/fde-harness/hooks/hooks.json` (Stop entry, `"timeout": 900`)
- Test: `plugins/fde-harness/tests/test_hook_test_gate.py`

**Interfaces:**
- Consumes: `hooklib` as above
- Produces: `load_test_command(cwd: Path) -> list[str]` (from `.claude/fde-harness.json` key `test_command`, split with `shlex.split`; default `["make", "check"]`); `main(stdin, err, runner=default_runner) -> int`

Behaviour (the spec's "bounded iterations"):

| Condition | Exit |
|---|---|
| `stop_hook_active` is true | 0 |
| not a git repo (`git rev-parse` fails) | 0 |
| `git status --porcelain` empty (nothing changed) | 0 |
| test command passes | 0 |
| test command fails | 2; `err` = `"Checks failed — fix before finishing:\n"` + last 60 lines of output |
| test command times out (840 s) | 1; `err` = `"test gate timed out; run make check manually"` |

- [ ] **Step 1: Write one failing test per table row**, plus `test_config_overrides_command` (`{"test_command": "uv run pytest -q"}` → `["uv","run","pytest","-q"]`) and `test_bad_config_json_uses_default`.
- [ ] **Step 2: Run the tests.** Expected: FAIL.
- [ ] **Step 3: Implement `load_test_command` and `main`.**
- [ ] **Step 4: Add the Stop entry** to `hooks.json`, then run `make check`. Expected: PASS.
- [ ] **Step 5: Manual check.** In `make claude`, ask Claude to add a deliberately failing test and then finish. Expected: Claude is sent back once with the failure and fixes or reverts it; the next stop succeeds.
- [ ] **Step 6: Commit** `feat(harness): stop hook runs make check before finishing`.

---

### Task 6: Claude reviewer subagents and the `review` skill

**Files:**
- Create: `plugins/fde-harness/agents/reviewer.md`, `plugins/fde-harness/agents/security-reviewer.md`, `plugins/fde-harness/skills/review/SKILL.md`
- Modify: `plugins/fde-harness/tests/test_plugin_structure.py`

**Interfaces:**
- Produces, as the **verdict contract** every reviewer output follows (Task 10 parses it):

```
VERDICT: approve | not-done | unsure
- [high|medium|low] path:line: problem (rule: specs/000 #N | spec: specs/NNN §x)
```

- `reviewer` frontmatter: `name: reviewer`, `description`, `tools: Read, Grep, Glob, Bash`, `disallowedTools: Edit, Write`, `model: opus`. Body: review `git diff <base>...HEAD` (base defaults to `origin/main`) against the feature spec named in the branch or PR, the touched features' `AGENTS.md`, and `specs/000-standing-rules.md`; check that every acceptance check in the spec has a test; never approve with an unchecked standing rule; say `unsure` rather than guess.
- `security-reviewer`: same frontmatter shape. Scope is standing rules #1–4, #7 and #9, plus injection paths from untrusted text into prompts.
- `review` skill: dispatch both agents **in parallel, each with a fresh context**. Combine the verdicts: any `not-done` → `not-done`; else any `unsure` → `unsure`; else `approve`. Print the combined block for the PR body's "Reviewer verdict" section.

- [ ] **Step 1: Extend `test_plugin_structure.py`** (failing):

```python
def test_agents_frontmatter():
    for f in (PLUGIN/"agents").glob("*.md"):
        fm = frontmatter(f); assert fm["name"] == f.stem and fm["description"] and "Edit" in fm["disallowedTools"]
def test_agents_document_verdict_contract():
    for f in (PLUGIN/"agents").glob("*.md"): assert "VERDICT: approve | not-done | unsure" in f.read_text()
def test_skills_frontmatter():
    for f in (PLUGIN/"skills").glob("*/SKILL.md"): fm = frontmatter(f); assert fm["name"] == f.parent.name and fm["description"]
```

(`frontmatter()` is a ~10-line stdlib parser of the `---` block in the test helpers. Do not add a YAML dependency.)

- [ ] **Step 2: Run the tests.** Expected: FAIL.
- [ ] **Step 3: Write the two agents and the skill** (each ≤ 80 lines).
- [ ] **Step 4: Run `make check`.** Expected: PASS.
- [ ] **Step 5: Manual check.** On a scratch branch, introduce `print(os.environ)` in a script, then run `/fde-harness:review` in `make claude`. Expected: `VERDICT: not-done` with a finding citing standing rule #2. Delete the scratch branch.
- [ ] **Step 6: Commit** `feat(harness): fresh-context Claude reviewer and security reviewer`.

---

### Task 7: Spec, scaffold and ADR skills with templates

**Files:**
- Create: `plugins/fde-harness/scripts/scaffold.py`, `plugins/fde-harness/templates/{spec.md,AGENTS.md,adr.md}`, `plugins/fde-harness/skills/{interview-to-spec,feature-scaffold,adr}/SKILL.md`, `plugins/fde-harness/README.md`
- Test: `plugins/fde-harness/tests/test_scaffold.py`

**Interfaces:**
- Produces:
  - `next_number(directory: Path, width: int) -> str`: highest `^\d+-` prefix + 1, zero-padded; empty or missing dir → `"1".zfill(width)`
  - `scaffold_feature(root: Path, name: str, templates: Path) -> list[Path]`: creates `backend/app/features/<name>/{__init__.py, AGENTS.md, CLAUDE.md, tests/__init__.py}`; `CLAUDE.md` content is exactly `"@AGENTS.md\n"`; raises `ValueError` if `name` does not match `^[a-z][a-z0-9_]*$` or the folder exists
  - CLI: `python3 scaffold.py next-number DIR WIDTH` and `python3 scaffold.py feature ROOT NAME`
- Templates:
  - `spec.md`: headings `What`, `Constraints`, `Acceptance checks` (numbered, each must become a test), `Out of scope`
  - `AGENTS.md`: headings `Purpose`, `Owns`, `Contracts`, `Never`, `Test command`, `Learnings`; ≤ 25 lines unfilled
  - `adr.md`: `Status`, `Context`, `Decision`, `Consequences`
- Skills (judgement only; numbers and files come from `scaffold.py`):
  - `interview-to-spec`: ask one question at a time until What, Constraints and Acceptance checks are concrete; write `specs/<next_number(specs,3)>-<slug>.md` from the template; list assumptions.
  - `feature-scaffold`: run the CLI, then fill in `AGENTS.md` from the spec.
  - `adr`: `docs/adr/<next_number(docs/adr,4)>-<slug>.md`.

- [ ] **Step 1: Write the failing tests:**

```python
def test_next_number_empty(tmp_path): assert next_number(tmp_path, 3) == "001"
def test_next_number_after_gap(tmp_path): touch(tmp_path, "000-a.md", "007-b.md", "notes.md"); assert next_number(tmp_path, 3) == "008"
def test_next_number_missing_dir(tmp_path): assert next_number(tmp_path/"none", 4) == "0001"
def test_scaffold_creates_files(tmp_path): paths = scaffold_feature(tmp_path, "schedule", TEMPLATES); assert (tmp_path/"backend/app/features/schedule/CLAUDE.md").read_text() == "@AGENTS.md\n" and len(paths) == 4
@pytest.mark.parametrize("bad", ["Schedule", "1x", "a-b", "../x", ""])
def test_scaffold_rejects_bad_names(tmp_path, bad): with pytest.raises(ValueError): scaffold_feature(tmp_path, bad, TEMPLATES)
def test_scaffold_refuses_existing(tmp_path): scaffold_feature(tmp_path, "a", TEMPLATES); with pytest.raises(ValueError): scaffold_feature(tmp_path, "a", TEMPLATES)
def test_scaffolded_feature_passes_budget(tmp_path): scaffold_feature(tmp_path, "a", TEMPLATES); assert find_violations(tmp_path) == []
```

- [ ] **Step 2: Run the tests.** Expected: FAIL.
- [ ] **Step 3: Implement `scaffold.py`, then write the templates and the three skills.** `README.md` covers what is in the plugin, `make claude`, and the loop: interview → spec → scaffold → build → review → PR.
- [ ] **Step 4: Run `make check`.** Expected: PASS (structure tests now cover 4 skills).
- [ ] **Step 5: Commit** `feat(harness): spec, scaffold and ADR skills`.

---

### Task 8: Root context, rules, settings, standing rules and PR template

**Files:**
- Create: `CLAUDE.md`: ≤ 80 lines; first line `@AGENTS.md`; then Claude-specific notes only: start with `make claude`, use the `fde-harness` skills for the loop, feature context loads from each folder's `CLAUDE.md`
- Create: `AGENTS.md`: ≤ 80 lines; repo map; commands (`make check` is the only test command); conventions; the build loop; off-limits areas (`docs/assets/**`, `uv.lock` edited only by `uv`); "write learnings back to the nearest AGENTS.md"
- Create: `.claude/rules/python.md` (`paths: ["**/*.py"]`), `.claude/rules/github-actions.md` (`paths: [".github/workflows/**"]`, which states the SHA-pin rule and least-privilege `permissions`)
- Create: `.claude/settings.json`: `permissions.defaultMode: "auto"`; `permissions.deny` for `Read(./.env)`, `Read(./.env.*)`, `Read(./.envrc)`, `Read(./**/secrets/**)`, `Bash(security find-generic-password:*)`, `Bash(security dump-keychain:*)`, `Bash(op:*)` (the second layer beside the Task 3b hook); `permissions.allow` for `Bash(make check)`, `Bash(make test)`, `Bash(uv run pytest:*)`, `Bash(git diff:*)`, `Bash(git status)`
- Create: `.claude/fde-harness.json`: `{"test_command": "make check"}`
- Create: `.env.example`: variable names with `keychain:<service>` references only, e.g. `ANTHROPIC_API_KEY=keychain:daily-briefing-anthropic`, plus a comment explaining how to add one (`security add-generic-password -s <service> -a $USER -w`, which the human runs)
- Create: `specs/000-standing-rules.md`: the 12 rules from spec §5, verbatim and numbered (the reviewers cite them by number)
- Create: `.github/pull_request_template.md` with sections: `Spec:` link · `One thing this PR does:` · checkboxes `[ ] Single purpose (dependency bump, refactor, OR behaviour change)`, `[ ] AI-assisted (say which parts)`, `[ ] Independent Claude review run with fresh context` · `Reviewer verdict:` block
- Modify: `README.md`: 10 lines max for now (what this is, `make check`, `make claude`, link to the plugin README). The full story is Phase 3.

- [ ] **Step 1: Write the files.**
- [ ] **Step 2: Run `make check`.** Expected: PASS. The context budget now checks the real root files.
- [ ] **Step 3: Check context loading.** In `make claude`, ask "what rules apply to editing a workflow file?" after reading `.github/workflows/` (or a scratch file there). Expected: the answer cites the github-actions rule. Then ask Claude to open `backend/app/__init__.py` and confirm `python.md` loaded.
- [ ] **Step 4: Commit** `docs: root agent context, scoped rules, standing rules, PR template`.

---

### Task 9: CI and the scheduled dependency loop

**Files:**
- Create: `.github/workflows/ci.yml`, `.github/dependabot.yml`

**Interfaces:**
- `ci.yml`: on `pull_request` and `push` to `main`; top-level `permissions: contents: read`. Jobs:
  - `check`: checkout → `astral-sh/setup-uv` → `uv sync --locked` → `make check`
  - `secrets`: checkout with `fetch-depth: 0` → `gitleaks/gitleaks-action` (`GITHUB_TOKEN` env)
  - `supply-chain`: `uv export --format requirements-txt --no-hashes > req.txt` → `uvx pip-audit -r req.txt --strict` → `anchore/sbom-action` with `format: cyclonedx-json`, `output-file: sbom.cdx.json`, `upload-artifact: true`
- `dependabot.yml`: ecosystems `github-actions` and `uv`, `interval: weekly`, no grouping (IBM note: separate PRs per bump).
  - Amended 2026-12-18: the shipped file had drifted to `interval: daily`. It is now weekly (Monday 06:00 Europe/London) with `cooldown.default-days: 14`, so only releases at least 14 days old are proposed. `backend/app/tests/test_dependabot_policy.py` pins the policy (standing rule 9).

- [ ] **Step 1: Resolve the SHA for each action tag** with `gh api repos/<owner>/<repo>/commits/<tag> --jq .sha`, for actions/checkout, astral-sh/setup-uv, gitleaks/gitleaks-action and anchore/sbom-action (latest major of each). Write `uses: owner/repo@<sha> # <tag>`.
- [ ] **Step 2: Run `make check`.** Expected: PASS (the pinned checker now scans real workflows). Then put one action back to a tag temporarily, confirm `make check` fails with `is not pinned to a commit SHA`, and restore it.
- [ ] **Step 3: Commit** `ci: make check, secret scan, pip-audit and SBOM; weekly Dependabot`.
- [ ] **Step 4: Ask the user**, then push branch `phase-0/checks-and-ci` and open PR #1 (Tasks 1, 2, 9). Expected: all three jobs green and the SBOM artifact attached to the run.

---

### Task 10: Event-driven Claude review on every PR

**Files:**
- Create: `.github/workflows/claude-review.yml`

**Interfaces:**
- Consumes: the verdict contract (Task 6), the `review` skill
- Trigger: `pull_request: [opened, synchronize, ready_for_review]`. Job permissions: `contents: read`, `pull-requests: write`, `id-token: write`.
- Steps: checkout (`fetch-depth: 0`, so `origin/main...HEAD` works) → `anthropics/claude-code-action@<sha> # v1` with `anthropic_api_key: ${{ secrets.ANTHROPIC_API_KEY }}` and `claude_args: --plugin-dir plugins/fde-harness --allowedTools "Read,Grep,Glob,Task,Bash(git diff:*),Bash(gh pr view:*),Bash(gh pr diff:*),Bash(gh pr comment:*)"`. The prompt says: run the fde-harness `review` skill on this PR against `origin/main`, then post the combined block with `gh pr comment`, starting with the `VERDICT:` line.

- [ ] **Step 1: Resolve the claude-code-action v1 SHA** as in Task 9 and write the workflow.
- [ ] **Step 2: Run `make check`.** Expected: PASS.
- [ ] **Step 3: Ask the user to add the secret:** `gh secret set ANTHROPIC_API_KEY` (the user types it themselves).
- [ ] **Step 4: Commit** `ci: fresh-context Claude review on every PR`.

PR grouping note: Tasks 3, 3b and 4–8 ship as PR #2 `phase-0/fde-harness` and Task 10 as PR #3. Each PR is opened only after the user agrees, and PR #3 should trigger its own review comment.

---

### Task 11: Exit test: the `schedule` feature through the whole harness

This proves the Phase 0 exit criterion. Each step is done **through the harness**, not by hand, and the evidence (spec, verdict comment, green CI run) is linked in the PR.

**Files:**
- Create (via skills): `specs/001-briefing-schedule.md`, `backend/app/features/schedule/{__init__.py, AGENTS.md, CLAUDE.md, schedule.py, tests/__init__.py, tests/test_schedule.py}`

**Interfaces:**
- Produces: `next_run_at(now: datetime, tz: str, at: time = time(6, 0)) -> datetime` in `backend/app/features/schedule/schedule.py`. Returns the earliest Monday–Friday datetime at local time `at` in `tz` strictly after `now`, as an aware datetime in `tz`. Phase 1's scheduler consumes it.

- [ ] **Step 1: Run `/fde-harness:interview-to-spec`** in `make claude`. Answer so the resulting `specs/001-briefing-schedule.md` holds exactly these acceptance checks:
  1. Mon 2027-03-01 05:59 Europe/London → Mon 2027-03-01 06:00
  2. Mon 2027-03-01 06:00 → Tue 2027-03-02 06:00 (strictly after)
  3. Fri 2027-03-05 06:01 → Mon 2027-03-08 06:00
  4. Sat 2027-03-06 12:00 → Mon 2027-03-08 06:00
  5. `now` given in UTC is compared in local time
  6. DST: Fri 2027-03-26 07:00 UTC → Mon 2027-03-29 06:00 Europe/London, which equals 05:00 UTC (clocks change Sun 2027-03-28)
  7. Naive `now` → `ValueError`
  8. Unknown tz `"Mars/Base"` → `ValueError`
  
  Constraints: stdlib `zoneinfo` only; no I/O.
- [ ] **Step 2: Run `/fde-harness:feature-scaffold schedule`.** Expected: 4 files created; `AGENTS.md` filled in from the spec; `make check` passes.
- [ ] **Step 3: Write the eight failing tests** in `tests/test_schedule.py`, one per acceptance check, named `test_ac1_…` to `test_ac8_…`. Run `uv run pytest backend/app/features/schedule -v`. Expected: FAIL (`next_run_at` not defined).
- [ ] **Step 4: Implement `next_run_at`.** Use `ZoneInfo(tz)` (wrap `ZoneInfoNotFoundError` in `ValueError`), convert `now` to `tz`, step forward a day at a time from today's candidate, skip weekends, and build each candidate with `datetime.combine(date, at, tzinfo=zone)`.
- [ ] **Step 5: Finish the session normally.** Expected: the Stop hook runs `make check` and passes.
- [ ] **Step 6: Run `/fde-harness:review`.** Expected: `VERDICT: approve`. If it says `not-done`, fix and re-run; if `unsure`, ask the user.
- [ ] **Step 7: Commit** `feat(schedule): next weekday 06:00 run time (spec 001)`, then **ask the user** before pushing `phase-0/exit-schedule` and opening PR #4 with the verdict in the template.
- [ ] **Step 8: Exit check.** PR #4 shows green `ci.yml` jobs, a `claude-review` comment starting `VERDICT: approve`, and a filled PR template. Phase 0 is done when the user merges it.

---

## PR grouping

| PR | Branch | Tasks | One thing it does |
|---|---|---|---|
| #1 | `phase-0/checks-and-ci` | 1, 2, 9 | Repo checks and CI |
| #2 | `phase-0/fde-harness` | 3, 3b, 4–8 | Harness plugin v0.1 and agent context |
| #3 | `phase-0/claude-review` | 10 | Event-driven reviewer |
| #4 | `phase-0/exit-schedule` | 11 | First feature through the full loop |

Task order in execution: 1 → 2 → 9 (PR #1), 3 → 3b → 4 … 8 (PR #2), 10 (PR #3), 11 (PR #4).

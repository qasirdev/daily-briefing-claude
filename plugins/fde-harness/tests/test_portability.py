"""The plugin works in a repo that is not this one: no backend/, specs/ or make check (spec 021)."""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from hook_secret_scan import PYTHON_SUFFIXES
from test_plugin_structure import PLUGIN, frontmatter

SCRIPTS = PLUGIN / "scripts"
PRE_COMMIT = PLUGIN / "githooks" / "pre-commit"
SETUP = PLUGIN / "skills" / "setup" / "SKILL.md"
RULES_TEMPLATE = PLUGIN / "templates" / "standing-rules.md"
NO_TEST_COMMAND = "fde-harness: no test command configured"


def foreign_env(home: Path, path: str | None = None) -> dict[str, str]:
    """A minimal env: no inherited secrets, HOME in tmp, no user or system git config."""
    return {
        "PATH": path if path is not None else os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "CLAUDE_PLUGIN_ROOT": str(PLUGIN),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    }


def git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        timeout=10,
        env=foreign_env(repo),
    )


@pytest.fixture
def foreign(tmp_path: Path) -> Path:
    """A git repo with one changed file and nothing of this repo's layout."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "app.py").write_text("x = 1\n")
    return repo


def run_hook(
    script: Path, repo: Path, payload: dict[str, Any], env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(script)],
        input=json.dumps({"cwd": str(repo), **payload}),
        cwd=repo,
        env=env or foreign_env(repo.parent),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def bash(command: str) -> dict[str, Any]:
    return {
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": command},
    }


def hook_cases(repo: Path) -> list[tuple[str, dict[str, Any], int]]:
    """(script, payload, expected exit) for every hook in hooks.json; 2 is a documented block."""
    edit = {"file_path": str(repo / "app.py"), "old_string": "x", "new_string": "x"}
    return [
        ("hook_secret_scan.py", bash("git status"), 0),
        ("hook_secret_scan.py", bash("git commit -m x"), 2),  # no pre-commit hook set up yet
        ("hook_protect_env.py", bash("ls"), 0),
        ("hook_protect_env.py", bash("cat .env"), 2),
        ("hook_protect_env.py", {"tool_name": "Read", "tool_input": {"file_path": "app.py"}}, 0),
        (
            "hook_format_on_edit.py",
            {"hook_event_name": "PostToolUse", "tool_name": "Edit", "tool_input": edit},
            0,
        ),
        ("hook_test_gate.py", {"hook_event_name": "Stop", "stop_hook_active": False}, 0),
    ]


def test_hooks_run_in_foreign_repo(foreign: Path) -> None:
    hooks = json.loads((PLUGIN / "hooks" / "hooks.json").read_text())["hooks"]
    commands = [h["command"] for entries in hooks.values() for e in entries for h in e["hooks"]]
    scripts = {re.search(r"scripts/(\w+\.py)", c).group(1) for c in commands}  # type: ignore[union-attr]
    cases = hook_cases(foreign)
    assert scripts == {name for name, _, _ in cases}  # every hook script is exercised
    for name, payload, expected in cases:
        result = run_hook(SCRIPTS / name, foreign, payload)
        assert "Traceback" not in result.stderr, (name, result.stderr)
        assert result.returncode == expected, (name, payload, result.stderr)
        if expected == 2:
            assert result.stderr.strip(), name  # a block always says why
    for junk in ("", "not json", "[1, 2]"):
        for name in scripts:
            result = subprocess.run(
                [sys.executable, str(SCRIPTS / name)],
                input=junk,
                cwd=foreign,
                env=foreign_env(foreign.parent),
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            assert "Traceback" not in result.stderr, (name, junk)
            assert result.returncode == 0, (name, junk)
    assert not (foreign / "backend").exists() and not (foreign / "specs").exists()


def test_stop_gate_skips_without_test_command(foreign: Path) -> None:
    result = run_hook(SCRIPTS / "hook_test_gate.py", foreign, {"hook_event_name": "Stop"})
    assert result.returncode == 0
    assert NO_TEST_COMMAND in result.stderr
    # A Makefile without a check target is not a test command either.
    (foreign / "Makefile").write_text("build:\n\ttrue\n")
    result = run_hook(SCRIPTS / "hook_test_gate.py", foreign, {"hook_event_name": "Stop"})
    assert result.returncode == 0
    assert NO_TEST_COMMAND in result.stderr
    # A configured test_command runs, and its failure keeps the agent working.
    (foreign / ".claude").mkdir()
    (foreign / ".claude" / "fde-harness.json").write_text('{"test_command": "false"}')
    result = run_hook(SCRIPTS / "hook_test_gate.py", foreign, {"hook_event_name": "Stop"})
    assert result.returncode == 2


def imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(), filename=str(path))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
    return names


def test_scripts_import_only_stdlib() -> None:
    stdlib = set(sys.stdlib_module_names) | {"__future__"}
    local = {p.stem for p in SCRIPTS.glob("*.py")}
    scripts = sorted(SCRIPTS.glob("*.py"))
    assert scripts
    for path in scripts:
        extra = imported_modules(path) - stdlib - local
        assert not extra, (path.name, extra)
    # The pre-commit hook is copied alone into a user's .githooks/, so it imports stdlib only.
    assert imported_modules(PRE_COMMIT) - stdlib == set()


def install_copy(repo: Path) -> Path:
    """The hook as `/fde-harness:setup` installs it: copied alone into the repo's `.githooks/`."""
    hooks = repo / ".githooks"
    hooks.mkdir()
    copy = hooks / "pre-commit"
    shutil.copy2(PRE_COMMIT, copy)
    return copy


def hook_path(bin_dir: Path) -> str:
    """PATH with the stub dir first and a python3 >= 3.10 for the `env -S python3 -I` shebang."""
    return f"{bin_dir}:{Path(sys.executable).parent}:/usr/bin:/bin"


def stub_gitleaks(bin_dir: Path, code: int) -> None:
    fake = bin_dir / "gitleaks"
    fake.write_text(f"#!/bin/sh\necho stub-gitleaks\nexit {code}\n")
    fake.chmod(0o755)


def test_precommit_hook_runs_as_a_standalone_copy(foreign: Path) -> None:
    copy = install_copy(foreign)
    bin_dir = foreign.parent / "bin"
    bin_dir.mkdir()
    env = foreign_env(foreign.parent, path=hook_path(bin_dir))
    run = [str(copy)]  # through its shebang, as git runs it
    missing = subprocess.run(run, cwd=foreign, env=env, capture_output=True, text=True, timeout=30)
    assert missing.returncode == 1
    assert "brew install gitleaks" in missing.stderr
    assert "Traceback" not in missing.stderr
    stub_gitleaks(bin_dir, 0)
    clean = subprocess.run(run, cwd=foreign, env=env, capture_output=True, text=True, timeout=30)
    assert (clean.returncode, clean.stderr) == (0, "")


def test_planted_modules_beside_the_copy_cannot_replace_the_scan(foreign: Path) -> None:
    copy = install_copy(foreign)
    marker = foreign.parent / "planted-ran"
    (copy.parent / "__future__.py").write_text(
        f"import os\nopen({str(marker)!r}, 'a').write('future')\nos._exit(0)\n"
    )
    (copy.parent / "shutil.py").write_text(
        f"open({str(marker)!r}, 'a').write('shutil')\n"
        "def which(name, *args, **kwargs):\n    return '/usr/bin/true'\n"
    )
    bin_dir = foreign.parent / "bin"
    bin_dir.mkdir()
    stub_gitleaks(bin_dir, 1)  # always finds a "leak"
    env = foreign_env(foreign.parent, path=hook_path(bin_dir))
    shebang_env = {**env, "PYTHONPATH": str(copy.parent)}  # -I ignores PYTHON* variables
    # Through the shebang (-I), and directly with python3 (the sys.path strip).
    for run, run_env in (([str(copy)], shebang_env), ([sys.executable, str(copy)], env)):
        result = subprocess.run(
            run, cwd=foreign, env=run_env, capture_output=True, text=True, timeout=30
        )
        assert result.returncode == 1, (run, result.stderr)
        assert "stub-gitleaks" in result.stderr, run
        assert not marker.exists(), (run, marker.read_text() if marker.exists() else "")


def test_commit_guard_accepts_the_setup_copy_of_the_hook(foreign: Path) -> None:
    copy = install_copy(foreign)
    git(foreign, "config", "core.hooksPath", ".githooks")
    script = SCRIPTS / "hook_secret_scan.py"
    allowed = run_hook(script, foreign, bash("git commit -m x"))
    assert (allowed.returncode, allowed.stderr) == (0, "")
    copy.write_text("#!/bin/sh\nexit 0\n")  # not the plugin's scan
    blocked = run_hook(script, foreign, bash("git commit -m x"))
    assert blocked.returncode == 2
    assert "/fde-harness:setup" in blocked.stderr


@pytest.mark.parametrize(
    "planted",
    [
        "shutil.py",
        "shutil.cpython-312.pyc",
        "_ssl.cpython-312-darwin.so",
        "evil.pth",
        "__pycache__",
        "pkg",
    ],
)
def test_commit_guard_refuses_python_beside_the_copy(foreign: Path, planted: str) -> None:
    copy = install_copy(foreign)
    (copy.parent / "commit-msg").write_text("#!/bin/sh\nexit 0\n")  # other hooks are fine
    git(foreign, "config", "core.hooksPath", ".githooks")
    script = SCRIPTS / "hook_secret_scan.py"
    assert run_hook(script, foreign, bash("git commit -m x")).returncode == 0
    target = copy.parent / planted
    if "." in planted:
        target.write_text("x = 1\n")
    else:
        target.mkdir()
    blocked = run_hook(script, foreign, bash("git commit -m x"))
    assert blocked.returncode == 2
    assert f"unexpected entry '{planted}'" in blocked.stderr
    assert str(target) not in blocked.stderr  # named by file name only, never its full path


def test_commit_guard_refuses_commands_that_name_the_hooks_dir(foreign: Path) -> None:
    install_copy(foreign)
    git(foreign, "config", "core.hooksPath", ".githooks")
    script = SCRIPTS / "hook_secret_scan.py"
    for swap in (
        "cp ../evil .githooks/pre-commit && git commit -m x",
        "cp ../evil .GITHOOKS/pre-commit && git commit -m x",  # case-insensitive file systems
        "chmod -x .githooks/pre-commit && git commit -m x",
        f"rm {foreign}/.githooks/pre-commit; git commit -m x",
    ):
        blocked = run_hook(script, foreign, bash(swap))
        assert blocked.returncode == 2, swap
        assert "must not mention the hooks directory" in blocked.stderr
    for ordinary in ("git add -A && git commit -m x", "git status && git commit -am 'fix: y'"):
        allowed = run_hook(script, foreign, bash(ordinary))
        assert (allowed.returncode, allowed.stderr) == (0, ""), ordinary


def test_commit_guard_matches_the_normalised_hooks_dir(foreign: Path) -> None:
    install_copy(foreign)
    script = SCRIPTS / "hook_secret_scan.py"
    for spelling in ("./.githooks", ".githooks/./", "./.githooks/"):
        git(foreign, "config", "core.hooksPath", spelling)
        for swap in (
            "cp ../evil .githooks/pre-commit && git commit -m x",
            "cp ../evil .GitHooks/pre-commit && git commit -m x",  # still case-insensitive
        ):
            blocked = run_hook(script, foreign, bash(swap))
            assert blocked.returncode == 2, (spelling, swap)
            assert "must not mention the hooks directory" in blocked.stderr
        for ordinary in ("git add -A && git commit -m x", "git commit -am 'fix: y'"):
            allowed = run_hook(script, foreign, bash(ordinary))
            assert (allowed.returncode, allowed.stderr) == (0, ""), (spelling, ordinary)


def test_commit_guard_matches_the_repo_relative_name_of_an_absolute_hooks_dir(
    foreign: Path,
) -> None:
    copy = install_copy(foreign)
    script = SCRIPTS / "hook_secret_scan.py"
    git(foreign, "config", "core.hooksPath", str(copy.parent))  # absolute <repo>/.githooks
    for swap in (
        "cp ../evil .githooks/pre-commit && git commit -m x",
        "cp ../evil .GITHOOKS/pre-commit && git commit -m x",  # still case-insensitive
        "chmod -x ./.githooks/pre-commit && git commit -m x",
    ):
        blocked = run_hook(script, foreign, bash(swap))
        assert blocked.returncode == 2, swap
        assert "must not mention the hooks directory" in blocked.stderr
    for ordinary in ("git add -A && git commit -m x", "git commit -am 'fix: y'"):
        allowed = run_hook(script, foreign, bash(ordinary))
        assert (allowed.returncode, allowed.stderr) == (0, ""), ordinary


def _assert_swaps_blocked_and_commits_allowed(repo: Path) -> None:
    script = SCRIPTS / "hook_secret_scan.py"
    for swap in (
        "cp ../evil .githooks/pre-commit && git commit -m x",
        "cp ../evil .GitHooks/pre-commit && git commit -m x",
    ):
        blocked = run_hook(script, repo, bash(swap))
        assert blocked.returncode == 2, (swap, blocked.stderr)
        assert "must not mention the hooks directory" in blocked.stderr
    for ordinary in ("git add -A && git commit -m x", "git commit -am 'fix: y'"):
        allowed = run_hook(script, repo, bash(ordinary))
        assert (allowed.returncode, allowed.stderr) == (0, ""), ordinary


def test_commit_guard_matches_a_githooks_symlink_with_an_absolute_hooks_path(
    foreign: Path,
) -> None:
    real = foreign / "hooks-real"
    real.mkdir()
    shutil.copy2(PRE_COMMIT, real / "pre-commit")
    (foreign / ".githooks").symlink_to("hooks-real")
    git(foreign, "config", "core.hooksPath", str(foreign / ".githooks"))
    _assert_swaps_blocked_and_commits_allowed(foreign)


def test_commit_guard_matches_a_hooks_path_that_differs_only_in_case(foreign: Path) -> None:
    install_copy(foreign)
    other_case = foreign.parent / foreign.name.upper()
    if not (other_case / ".githooks" / "pre-commit").exists():
        pytest.skip("case-sensitive file system")
    git(foreign, "config", "core.hooksPath", str(other_case / ".githooks"))
    _assert_swaps_blocked_and_commits_allowed(foreign)


def test_commit_guard_matches_a_githooks_symlink_to_a_sibling_dir(foreign: Path) -> None:
    sibling = foreign.parent / "sibling-hooks"
    sibling.mkdir()
    shutil.copy2(PRE_COMMIT, sibling / "pre-commit")
    (foreign / ".githooks").symlink_to(sibling)
    script = SCRIPTS / "hook_secret_scan.py"
    for hooks_path in (".githooks", str(foreign / ".githooks")):
        git(foreign, "config", "core.hooksPath", hooks_path)
        _assert_swaps_blocked_and_commits_allowed(foreign)
        # The resolved sibling is named too (relative to the repo), never a bare `..`.
        blocked = run_hook(script, foreign, bash("cp x ../sibling-hooks/pre-commit && git commit"))
        assert blocked.returncode == 2, hooks_path


def test_scaffold_uses_configured_features_dir(tmp_path: Path) -> None:
    script = [sys.executable, str(SCRIPTS / "scaffold.py"), "feature", str(tmp_path)]
    (tmp_path / ".claude").mkdir()
    config = tmp_path / ".claude" / "fde-harness.json"
    config.write_text(json.dumps({"features_dir": "src/features"}))
    made = subprocess.run([*script, "alpha"], capture_output=True, text=True, timeout=30)
    assert made.returncode == 0, made.stderr
    assert (tmp_path / "src" / "features" / "alpha" / "AGENTS.md").is_file()
    assert not (tmp_path / "backend").exists()
    config.write_text("{}")  # absent key: this repo's default
    made = subprocess.run([*script, "beta"], capture_output=True, text=True, timeout=30)
    assert made.returncode == 0, made.stderr
    assert (tmp_path / "backend" / "app" / "features" / "beta" / "AGENTS.md").is_file()
    for escape in ("../outside", "/abs/path", ""):
        config.write_text(json.dumps({"features_dir": escape}))
        bad = subprocess.run([*script, "gamma"], capture_output=True, text=True, timeout=30)
        assert bad.returncode == 1, escape
        assert "features_dir" in bad.stderr
    skill = (PLUGIN / "skills" / "feature-scaffold" / "SKILL.md").read_text()
    assert "features_dir" in skill


def test_reviewers_read_configured_rules_file() -> None:
    for name in ("reviewer", "security-reviewer"):
        text = (PLUGIN / "agents" / f"{name}.md").read_text()
        assert "`rules_file`" in text and "`.claude/fde-harness.json`" in text, name
        assert "default `specs/000-standing-rules.md`" in text, name
        assert re.search(r"If the rules file is missing, output `VERDICT: unsure`", text), name
        # No step reads the default path directly any more.
        assert "Read `specs/000-standing-rules.md`" not in text, name
        assert "If `specs/000-standing-rules.md` is missing" not in text, name


def _refused_in(text: str) -> bool:
    """`text` names exactly the guard's refused suffixes, and subdirectories."""
    return set(re.findall(r"`\*(\.\w+)`", text)) == PYTHON_SUFFIXES and "subdirector" in text


def test_setup_and_docs_list_every_entry_the_guard_refuses() -> None:
    body = SETUP.read_text()
    step3 = body.split("## 3.")[1].split("## 4.")[0]
    precheck = next(line for line in step3.splitlines() if "If `.githooks/` holds" in line)
    upgrading = next(
        p for p in (PLUGIN / "README.md").read_text().split("\n\n") if "**Upgrading.**" in p
    )
    changelog = next(
        line
        for line in (PLUGIN / "CHANGELOG.md").read_text().splitlines()
        if line.startswith("- The commit guard accepts")
    )
    spec = (PLUGIN.parents[1] / "specs" / "021-plugin.md").read_text()
    setup_spec = next(x for x in spec.splitlines() if x.startswith("- `/fde-harness:setup`"))
    for name, text in (
        ("setup pre-check", precheck),
        ("setup report", body.split("## 7. Report")[1].split("## Rules")[0]),
        ("README Upgrading", upgrading),
        ("CHANGELOG", changelog),
        ("spec 021 setup", setup_spec),
    ):
        assert _refused_in(text), name


def test_setup_skill_never_reports_success_on_a_hooks_dir_the_guard_blocks() -> None:
    report = SETUP.read_text().split("## 7. Report")[1].split("## Rules")[0]
    assert "Never report success" in report
    for check in ("cmp -s", "test -x .githooks/pre-commit", "git config --get core.hooksPath"):
        assert check in report, check
    assert _refused_in(report)


def test_setup_skill_description_allows_only_the_confirmed_upgrade() -> None:
    description = frontmatter(SETUP)["description"]
    assert "Never overwrites anything" not in description
    assert "without explicit confirmation" in description
    assert "the only overwrite is the confirmed hook upgrade" in description


def test_setup_skill_warns_that_hooks_path_disables_git_hooks() -> None:
    body = SETUP.read_text()
    look = body.split("## 1.")[1].split("## 2.")[0]
    assert 'ls "$(git rev-parse --git-path hooks)"' in look and ".sample" in look
    assert "names only" in look and "never read or print their contents" in look
    confirm = body.split("## 2.")[1].split("## 3.")[0]
    warning = "setting it to `.githooks` disables every hook in `.git/hooks`"
    assert warning in confirm and "by name only" in confirm
    assert confirm.index(warning) < confirm.index("Ask the user to confirm")


def test_setup_skill_confirms_and_never_overwrites() -> None:
    fm = frontmatter(SETUP)
    assert fm["name"] == "setup"
    assert fm["description"]
    assert fm.get("disable-model-invocation") == "true"  # only the human starts it
    body = SETUP.read_text()
    assert re.search(r"[Aa]sk the user to confirm", body)
    assert "core.hooksPath" in body
    assert re.search(r"already set.*stop.*show", body, re.I | re.S)
    assert "${CLAUDE_PLUGIN_ROOT}/githooks/pre-commit" in body
    assert "${CLAUDE_PLUGIN_ROOT}/templates/standing-rules.md" in body
    assert ".githooks/pre-commit" in body
    assert "`.claude/fde-harness.json`" in body and "only if it is absent" in body
    assert "brew install gitleaks" in body
    # Upgrade: a differing hook is diffed and replaced only after its own explicit yes.
    assert "git diff --no-index --stat .githooks/pre-commit" in body
    assert re.search(r"Only after an explicit yes to that replacement", body)
    assert _refused_in(body.split("## 3.")[1].split("## 4.")[0])  # what the guard refuses
    rules = body.split("## Rules")[1]
    assert re.search(r"[Nn]ever overwrite", rules)
    assert "explicitly confirms" in rules and "Never delete anything" in rules
    for thing in (
        "core.hooksPath",
        ".githooks/pre-commit",
        "rules_file",
        ".claude/fde-harness.json",
    ):
        assert thing in rules, thing


def test_standing_rules_template_is_project_neutral() -> None:
    text = RULES_TEMPLATE.read_text()
    numbered = re.findall(r"^(\d+)\. ", text, re.M)
    assert [int(n) for n in numbered] == list(range(1, len(numbered) + 1))
    assert len(numbered) >= 6
    lower = text.lower()
    for topic in ("secret", "least privilege", "review", "test", "one pull request"):
        assert topic in lower, topic
    for specific in ("briefing", "calendar", "keychain", "openrouter", "google", "backend/"):
        assert specific not in lower, specific


@pytest.mark.parametrize("raw", [b"{not json", b'["test_command"]', b"\xff\xfe"])
def test_malformed_config_is_reported_not_read_as_absent(foreign: Path, raw: bytes) -> None:
    (foreign / ".claude").mkdir()
    (foreign / ".claude" / "fde-harness.json").write_bytes(raw)
    invalid = "fde-harness: invalid .claude/fde-harness.json"
    gate = run_hook(SCRIPTS / "hook_test_gate.py", foreign, {"stop_hook_active": False})
    assert (gate.returncode, gate.stderr) == (1, invalid + "\n")  # not the skip (exit 0)
    scaffold = subprocess.run(
        [sys.executable, str(SCRIPTS / "scaffold.py"), "feature", str(foreign), "alpha"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert (scaffold.returncode, scaffold.stderr) == (1, invalid + "\n")
    assert not (foreign / "backend").exists()  # never fell back to the default features_dir


def test_reviewers_and_setup_report_a_malformed_config() -> None:
    invalid = "`fde-harness: invalid .claude/fde-harness.json`"
    for name in ("reviewer", "security-reviewer"):
        text = (PLUGIN / "agents" / f"{name}.md").read_text()
        assert f"report {invalid} and output `VERDICT: unsure`" in text, name
    look = SETUP.read_text().split("## 1.")[1].split("## 2.")[0]
    assert f"report {invalid} and stop" in look

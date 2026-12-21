"""Spec 019: static checks on the demo image, compose project, README block and CI job.

Nothing here starts Docker: the CI `stranger` job proves the running stack.
"""

import re
import subprocess
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import tomllib
import yaml

from backend.app.features.demo.guard import DEMO_ACCESS_TOKEN, DEMO_DATABASE_NAME
from backend.app.features.web.app import WEB_DIR, add_template_dir, templates
from scripts import stranger_check
from scripts.demo_block import START, DemoBlockError, extract

ROOT = Path(__file__).parents[5]
DOCKERFILE = ROOT / "Dockerfile"
DOCKERIGNORE = ROOT / ".dockerignore"
COMPOSE = ROOT / "deploy" / "demo" / "compose.yaml"
README = ROOT / "README.md"
CI = ROOT / ".github" / "workflows" / "ci.yml"
MAKEFILE = ROOT / "Makefile"
GITLEAKS = ROOT / ".gitleaks.toml"
DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")


def _compose() -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    return data


def _ci_steps() -> list[dict[str, Any]]:
    jobs = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]
    steps: list[dict[str, Any]] = jobs["stranger"]["steps"]
    return steps


def test_dockerfile_pins_digests_and_runs_non_root() -> None:
    text = DOCKERFILE.read_text(encoding="utf-8")
    images = re.findall(r"^FROM\s+(\S+)", text, re.MULTILINE)
    assert images, "no FROM line"
    for image in images:
        assert DIGEST.search(image), f"{image} is not pinned by digest"
    assert any(i.startswith("python:3.12-slim-bookworm@") for i in images)
    assert any(i.startswith("ghcr.io/astral-sh/uv:0.") for i in images)
    assert "COPY --from=uv /uv " in text
    assert "uv sync --frozen --no-dev" in text
    runtime = text.rsplit("\nFROM ", 1)[1]  # the last stage is what runs
    assert "COPY --from=builder /app/.venv /app/.venv" in runtime
    users = re.findall(r"^USER\s+(\S+)", runtime, re.MULTILINE)
    assert users == ["10001:10001"]
    assert "install -d -o 10001 -g 10001 -m 0700 /var/lib/briefing-demo/memory" in runtime
    assert not re.search(r"^(ENV|ARG)\s.*(SECRET|PASSWORD|API_KEY|TOKEN)", text, re.MULTILINE)


def test_compose_publishes_loopback_only_and_has_healthcheck() -> None:
    services = _compose()["services"]
    assert set(services) == {"db", "app"}
    db, app = services["db"], services["app"]
    assert db["image"].startswith("postgres:17@") and DIGEST.search(db["image"])
    assert "ports" not in db and "expose" not in db
    assert db["environment"]["POSTGRES_DB"] == DEMO_DATABASE_NAME
    assert "pg_isready" in " ".join(db["healthcheck"]["test"])
    assert app["ports"] == ["127.0.0.1:8000:8000"]
    assert app["build"]["context"] == "../.."
    assert app["depends_on"] == {"db": {"condition": "service_healthy"}}
    env = app["environment"]
    assert env["DEMO_MODE"] == "true"
    assert env["DATABASE_URL"].endswith(f"@db:5432/{DEMO_DATABASE_NAME}")
    for service in services.values():
        assert "env_file" not in service
    health = " ".join(app["healthcheck"]["test"])
    assert "urllib" in health and "http://127.0.0.1:8000/login" in health
    command = " ".join(app["command"])
    steps = ["cli migrate", "cli demo seed", "cli demo run", "cli serve --host 0.0.0.0"]
    positions = [command.index(step) for step in steps]
    assert positions == sorted(positions)
    assert "--port 8000" in command


def test_compose_token_is_the_documented_demo_token() -> None:
    env = _compose()["services"]["app"]["environment"]
    assert env["APP_ACCESS_TOKEN"] == DEMO_ACCESS_TOKEN
    block = README.read_text(encoding="utf-8").split(START, 1)[1]
    assert f"`{DEMO_ACCESS_TOKEN}`" in block
    assert stranger_check.DEMO_TOKEN == DEMO_ACCESS_TOKEN


def test_readme_demo_block_present_and_matches_ci_job() -> None:
    commands = extract(README.read_text(encoding="utf-8"))
    assert commands == ["make demo"]
    runs = [step.get("run", "") for step in _ci_steps()]
    assert 'python3 scripts/demo_block.py README.md > "$RUNNER_TEMP/demo.sh"' in runs
    assert 'bash -euo pipefail "$RUNNER_TEMP/demo.sh"' in runs
    assert runs.index('bash -euo pipefail "$RUNNER_TEMP/demo.sh"') < next(
        i for i, run in enumerate(runs) if "scripts/stranger_check.py" in run
    )
    make = MAKEFILE.read_text(encoding="utf-8")
    assert "demo:\n\tdocker compose -f deploy/demo/compose.yaml up --build --wait\n" in make
    assert "demo-down:\n\tdocker compose -f deploy/demo/compose.yaml down -v\n" in make


def test_stranger_job_needs_no_secrets_and_always_stops_the_demo() -> None:
    job = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]["stranger"]
    assert job["runs-on"] == "ubuntu-latest"
    assert job["permissions"] == {"contents": "read"}
    assert job["timeout-minutes"] == 25
    assert "secrets." not in yaml.safe_dump(job)
    steps = job["steps"]
    assert steps[0]["uses"].startswith("actions/checkout@")
    stop = [s for s in steps if s.get("run") == "make demo-down"]
    assert stop and stop[0]["if"] == "always()"
    logs = [s for s in steps if "compose -f deploy/demo/compose.yaml logs" in s.get("run", "")]
    assert logs and logs[0]["if"] == "failure()"
    assert steps.index(logs[0]) < steps.index(stop[0])


def test_every_workflow_checkout_does_not_persist_credentials() -> None:
    # No workflow pushes, so no checkout keeps the token in `.git/config` (rule 12).
    total = 0
    for workflow in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
        for job_name, job in yaml.safe_load(workflow.read_text(encoding="utf-8"))["jobs"].items():
            for step in job.get("steps", []):
                if "actions/checkout@" in step.get("uses", ""):
                    total += 1
                    where = f"{workflow.name}:{job_name}"
                    assert step.get("with", {}).get("persist-credentials") is False, where
                    assert "git push" not in yaml.safe_dump(job["steps"]), where
    # ci: check, secrets, supply-chain, stranger, plugin; evals; release; claude-review x2
    assert total >= 9
    jobs = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]
    for name in ("check", "stranger"):
        checkouts = [s for s in jobs[name]["steps"] if "actions/checkout@" in s.get("uses", "")]
        assert len(checkouts) == 1, name
        assert checkouts[0]["with"]["persist-credentials"] is False, name
        # Nothing later in the job reaches GitHub with the token.
        rest = yaml.safe_dump(jobs[name]["steps"][1:])
        assert "github.token" not in rest and "GITHUB_TOKEN" not in rest, name
        assert "git push" not in rest and "git fetch" not in rest, name


def test_readme_demo_block_starts_with_make_demo_and_has_no_clone() -> None:
    text = README.read_text(encoding="utf-8")
    block = text.split(START, 1)[1].split("<!-- demo:end -->", 1)[0]
    assert extract(text)[0] == "make demo"
    assert "git clone" not in block and "cd " not in block
    assert "git clone" in text.split(START, 1)[0]  # cloning is a README step before the block
    assert "http://127.0.0.1:8000" in block


def test_demo_block_extraction_rejects_broken_blocks() -> None:
    with pytest.raises(DemoBlockError):
        extract("no markers here")
    with pytest.raises(DemoBlockError):
        extract("<!-- demo:start -->\nprose only\n<!-- demo:end -->")
    with pytest.raises(DemoBlockError):
        extract("<!-- demo:start -->\n```bash\nmake demo\n<!-- demo:end -->")
    fenced = (
        "<!-- demo:start -->\n```text\nnot run\n```\n```bash\nmake demo\n```\n<!-- demo:end -->"
    )
    assert extract(fenced) == ["make demo"]


EXPECTED_DOCKERIGNORE = (
    ".git",
    ".env",
    ".env.*",
    ".envrc",
    "docs/assets/",
    ".superpowers/",
    ".venv/",
    "**/__pycache__/",
    ".mypy_cache/",
    ".ruff_cache/",
    ".pytest_cache/",
    "sbom.*.json",
    "node_modules/",
    ".devdb/",  # the dev Postgres cluster (spec 019 extends design §11.12)
    "eval-report.json",
    ".claude/",
)


def test_dockerignore_excludes_secrets_private_docs_and_caches() -> None:
    lines = {
        line.strip()
        for line in DOCKERIGNORE.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    }
    for pattern in EXPECTED_DOCKERIGNORE:
        assert pattern in lines, pattern
    assert not any(line.startswith("!") for line in lines)  # nothing is re-included


def _allowed(path: str) -> bool:
    return (
        path
        in {
            "deploy/demo/compose.yaml",
            "README.md",
            "specs/019-demo.md",
            "scripts/stranger_check.py",
            ".gitleaks.toml",
            # The Phase 3 design and plan, which fixed the token's value (design §10.3).
            "docs/superpowers/plans/2026-12-19-phase-3-polish-demo.md",
            "docs/superpowers/specs/2026-12-19-phase-3-polish-demo-design.md",
        }
        or path.startswith("backend/app/features/demo/")
        or "/tests/" in path
    )


def test_demo_token_appears_only_in_allowed_files() -> None:
    try:
        listed = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.splitlines()
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("not a git checkout")
    found = []
    for name in listed:
        path = ROOT / name
        if not path.is_file():
            continue
        try:
            if DEMO_ACCESS_TOKEN in path.read_text(encoding="utf-8"):
                found.append(name)
        except UnicodeDecodeError:
            continue
    assert "deploy/demo/compose.yaml" in found and "README.md" in found
    assert [name for name in found if not _allowed(name)] == []


def test_gitleaks_config_extends_defaults_and_allows_only_demo_token() -> None:
    if not GITLEAKS.exists():
        pytest.skip("no .gitleaks.toml: gitleaks does not flag the demo token")
    config = tomllib.loads(GITLEAKS.read_text(encoding="utf-8"))
    assert GITLEAKS.read_text(encoding="utf-8").lstrip().startswith("[extend]")
    assert config["extend"] == {"useDefault": True}
    assert set(config) <= {"extend", "allowlist", "title"}
    allowlist = config["allowlist"]
    assert allowlist.get("regexes") == [rf"^{re.escape(DEMO_ACCESS_TOKEN)}$"] or allowlist.get(
        "stopwords"
    ) == [DEMO_ACCESS_TOKEN]
    assert not {"paths", "commits"} & set(allowlist)


def _render(name: str, **context: Any) -> str:
    add_template_dir(WEB_DIR.parent / "approvals" / "templates")
    request = SimpleNamespace(url=SimpleNamespace(path="/"))
    return templates.env.get_template(name).render(request=request, **context)


def test_stranger_check_patterns_match_the_real_templates() -> None:
    proposal_id = "0b5f3b8e-1c2d-4e5f-8a9b-0c1d2e3f4a5b"
    card: dict[str, Any] = {
        "id": proposal_id,
        "kind": "Create task",
        "args": "title: x",
        "reason": "y",
        "sources": [],
        "status": "proposed",
        "message": None,
        "can_decide": True,
        "can_retry": False,
        "can_undo": False,
    }
    page = _render("cards.html", cards=[card])
    assert stranger_check.card_state(page, proposal_id) == "proposed"
    assert f'action="/proposals/{proposal_id}/approve"' in page
    summary = SimpleNamespace(
        id=proposal_id,
        run_date=date(2027, 1, 10),
        status="succeeded",
        verdict="escalate",
        cost_usd=Decimal("0"),
        llm_calls=3,
        started_at=datetime(2027, 1, 10, tzinfo=UTC),
    )
    runs = _render(
        "runs.html",
        runs=[{"summary": summary, "duration": "1 s", "delivery": "none", "votes": (0, 0)}],
        older=None,
        paged=False,
    )
    held = re.search(stranger_check.HELD_RUN, runs)
    assert held is not None and held.group(1) == proposal_id

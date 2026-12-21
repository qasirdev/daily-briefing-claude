"""Standing rule 9: dependency updates arrive weekly and only for releases at least 14 days old."""

import re
from pathlib import Path
from typing import Any

import tomllib
import yaml

DEPENDABOT = Path(__file__).parents[3] / ".github" / "dependabot.yml"
MIN_COOLDOWN_DAYS = 14
ECOSYSTEMS = {"github-actions", "uv", "docker", "docker-compose", "npm"}
# Where each ecosystem's manifests live (the demo image and its compose project, spec 019).
DIRECTORIES = {
    "github-actions": "/",
    "uv": "/",
    "docker": "/",
    "docker-compose": "/deploy/demo",
    "npm": "/plugins/fde-harness/ci",  # the pinned Claude Code CLI of the CI plugin job (spec 021)
}


def _updates() -> list[dict[str, Any]]:
    config = yaml.safe_load(DEPENDABOT.read_text(encoding="utf-8"))
    assert config["version"] == 2
    updates: list[dict[str, Any]] = config["updates"]
    return updates


def test_every_ecosystem_is_covered() -> None:
    assert {u["package-ecosystem"] for u in _updates()} == ECOSYSTEMS


def test_every_ecosystem_watches_its_manifest_directory() -> None:
    updates = _updates()
    assert len(updates) == len(ECOSYSTEMS)  # one entry per ecosystem
    for update in updates:
        assert update["directory"] == DIRECTORIES[update["package-ecosystem"]]
        assert update.get("open-pull-requests-limit") == 5, update["package-ecosystem"]


def test_docker_manifests_exist_where_dependabot_looks() -> None:
    root = DEPENDABOT.parents[1]
    assert (root / "Dockerfile").is_file()
    assert (root / "deploy" / "demo" / "compose.yaml").is_file()


def test_npm_lockfile_exists_where_dependabot_looks() -> None:
    ci = DEPENDABOT.parents[1] / "plugins" / "fde-harness" / "ci"
    assert (ci / "package.json").is_file()
    assert (ci / "package-lock.json").is_file()


def test_updates_run_weekly() -> None:
    for update in _updates():
        assert update["schedule"]["interval"] == "weekly", update["package-ecosystem"]


def test_cooldown_is_at_least_14_days() -> None:
    for update in _updates():
        cooldown = update.get("cooldown") or {}
        name = update["package-ecosystem"]
        assert cooldown.get("default-days", 0) >= MIN_COOLDOWN_DAYS, name
        for key in ("semver-major-days", "semver-minor-days", "semver-patch-days"):
            assert cooldown.get(key, MIN_COOLDOWN_DAYS) >= MIN_COOLDOWN_DAYS, (name, key)
        assert "include" not in cooldown and "exclude" not in cooldown, name


def test_one_pull_request_per_bump() -> None:
    for update in _updates():
        assert "groups" not in update, update["package-ecosystem"]


def test_uv_lock_cooldown_matches_policy() -> None:
    pyproject = tomllib.loads((DEPENDABOT.parents[1] / "pyproject.toml").read_text("utf-8"))
    exclude_newer = pyproject.get("tool", {}).get("uv", {}).get("exclude-newer")
    if exclude_newer is None:
        return
    match = re.fullmatch(r"(\d+) days?", exclude_newer)
    assert match is not None, exclude_newer
    assert int(match.group(1)) >= MIN_COOLDOWN_DAYS

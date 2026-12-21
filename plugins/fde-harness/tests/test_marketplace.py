"""The repo-root marketplace lists the plugin exactly as the README tells a stranger (spec 021)."""

from __future__ import annotations

import json
import re
from typing import Any

import yaml
from test_plugin_structure import MANIFEST, PLUGIN

ROOT = PLUGIN.parents[1]
MARKETPLACE = ROOT / ".claude-plugin" / "marketplace.json"
README = PLUGIN / "README.md"
CHANGELOG = PLUGIN / "CHANGELOG.md"
ROOT_CHANGELOG = ROOT / "CHANGELOG.md"
REPO = "qasirdev/daily-briefing-claude"
CI = ROOT / ".github" / "workflows" / "ci.yml"
CI_PACKAGE = PLUGIN / "ci"
PHASE_3_SPECS = ("004", "011", "017", "018", "019", "020", "021")


def marketplace() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(MARKETPLACE.read_text())
    return data


def manifest() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(MANIFEST.read_text())
    return data


def test_marketplace_lists_plugin_with_matching_name_and_source() -> None:
    m = marketplace()
    assert m["name"] == "qasirdev-tools"
    assert m["owner"] == {"name": "qasirdev"}
    assert m["description"]
    assert len(m["plugins"]) == 1
    entry = m["plugins"][0]
    assert entry["name"] == manifest()["name"] == "fde-harness"
    assert entry["source"] == "./plugins/fde-harness"
    assert (ROOT / entry["source"]).resolve() == PLUGIN
    assert entry["description"]


def test_plugin_manifest_fields_and_version() -> None:
    m = manifest()
    assert m["version"] == "0.2.0"
    if any(ROOT.glob("LICEN[CS]E*")):
        # Any SPDX expression the owner picks, e.g. `MIT` or `Apache-2.0 OR MIT`.
        assert re.fullmatch(
            r"[A-Za-z0-9.+()\-]+(?: (?:AND|OR|WITH) [A-Za-z0-9.+()\-]+)*", m["license"]
        )
        assert m["license"] != "UNLICENSED"
    else:
        assert m["license"] == "UNLICENSED"
    assert m["repository"] == f"https://github.com/{REPO}"
    assert m["homepage"] == f"https://github.com/{REPO}"
    assert isinstance(m["keywords"], list) and m["keywords"]
    assert all(isinstance(k, str) and k for k in m["keywords"])
    # The plugin changelog and the release changelog name the same version (release-check).
    assert f"## {m['version']}" in CHANGELOG.read_text()
    assert f"- Plugin: fde-harness {m['version']}" in ROOT_CHANGELOG.read_text()
    # The root section that ships this plugin version is the Phase 3 change record: it names
    # every Phase 3 spec, whether it is still `## Unreleased` or already renamed to `## vX.Y.Z`.
    sections = ROOT_CHANGELOG.read_text().split("\n## ")[1:]
    (shipping,) = [s for s in sections if f"- Plugin: fde-harness {m['version']}" in s]
    for spec in PHASE_3_SPECS:
        assert re.search(rf"\bspecs? (?:\d{{3}}, )*{spec}\b", shipping), spec


def test_readme_install_commands_match_marketplace() -> None:
    text = README.read_text()
    section = text.split("## Install in your repo")[1].split("\n## ")[0]
    market, plugin = marketplace()["name"], marketplace()["plugins"][0]["name"]
    assert f"/plugin marketplace add {REPO}" in section
    assert f"/plugin install {plugin}@{market}" in section
    assert f"/{plugin}:setup" in section
    # Every slash command in the section names this marketplace, repo or plugin exactly.
    for line in re.findall(r"^/plugin .+$", section, re.M):
        assert REPO in line or f"{plugin}@{market}" in line or f"--marketplace {REPO}" in line
    for word in ("git", "Python 3", "make"):
        assert word in section


def test_ci_plugin_job_validates_with_pinned_cli_and_no_secrets() -> None:
    job = yaml.safe_load(CI.read_text())["jobs"]["plugin"]
    assert job["permissions"] == {"contents": "read"}
    assert job["timeout-minutes"] <= 15
    assert "secrets." not in yaml.safe_dump(job)
    steps = job["steps"]
    assert steps[0]["with"]["persist-credentials"] is False
    runs = "\n".join(step.get("run", "") for step in steps)
    assert "npm ci --ignore-scripts" in runs
    prefix = "npx --prefix plugins/fde-harness/ci --no-install claude plugin validate"
    assert f"{prefix} . --strict" in runs
    assert f"{prefix} ./plugins/fde-harness --strict" in runs
    assert "test_portability.py" in runs and "test_marketplace.py" in runs
    # The CLI is pinned exactly and locked; node_modules is never committed.
    package = json.loads((CI_PACKAGE / "package.json").read_text())
    assert package["private"] is True
    version = package["devDependencies"]["@anthropic-ai/claude-code"]
    assert re.fullmatch(r"\d+\.\d+\.\d+", version), version
    lock = json.loads((CI_PACKAGE / "package-lock.json").read_text())
    assert lock["packages"]["node_modules/@anthropic-ai/claude-code"]["version"] == version

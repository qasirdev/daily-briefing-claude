"""Spec 020: syft is installed from a pinned, checksum-verified release (carry F1)."""

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).parents[3]
SCRIPT = ROOT / "scripts" / "install_syft.sh"
CI = ROOT / ".github" / "workflows" / "ci.yml"
CURL = "curl --fail --silent --show-error --location --retry 5 --retry-all-errors --retry-delay 3"


def _stub(bin_dir: Path, name: str, body: str) -> None:
    path = bin_dir / name
    path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
    path.chmod(0o755)


def _run(tmp_path: Path, *, os_name: str, arch: str) -> subprocess.CompletedProcess[str]:
    """Run the script with a stub `uname` and a stub `curl` that writes junk (no network)."""
    bin_dir = tmp_path / "stubs"
    bin_dir.mkdir()
    _stub(bin_dir, "uname", f'case "$1" in -s) echo {os_name};; -m) echo {arch};; esac')
    _stub(
        bin_dir,
        "curl",
        'while [ $# -gt 0 ]; do if [ "$1" = -o ]; then echo junk > "$2"; fi; shift; done',
    )
    runner_temp = tmp_path / "runner"
    runner_temp.mkdir()
    env = {"PATH": f"{bin_dir}:{os.environ['PATH']}", "RUNNER_TEMP": str(runner_temp)}
    return subprocess.run(
        ["bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=30, check=False
    )


def test_install_syft_pins_version_and_sha256_and_retries() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    assert os.access(SCRIPT, os.X_OK)
    assert text.startswith("#!/usr/bin/env bash\n")
    assert "set -euo pipefail" in text
    assert re.search(r'^SYFT_VERSION="\d+\.\d+\.\d+"$', text, re.M)
    assert re.search(r'^SYFT_SHA256="[0-9a-f]{64}"$', text, re.M)
    assert "syft_${SYFT_VERSION}_linux_amd64.tar.gz" in text
    assert CURL in text
    assert "${RUNNER_TEMP:-$(mktemp -d)}/bin" in text
    check = text.index("sha256sum -c -")
    assert "shasum -a 256 -c" in text  # the macOS fallback
    assert check < text.index("tar -")  # verified before anything is extracted


def test_install_syft_refuses_other_platforms(tmp_path: Path) -> None:
    result = _run(tmp_path, os_name="Darwin", arch="arm64")
    assert result.returncode == 2
    assert "linux amd64 only" in result.stderr
    assert result.stdout == ""


def test_install_syft_fails_closed_on_checksum_mismatch(tmp_path: Path) -> None:
    result = _run(tmp_path, os_name="Linux", arch="x86_64")
    assert result.returncode != 0
    assert "checksum mismatch" in result.stderr
    assert result.stdout == ""
    assert not (tmp_path / "runner" / "bin" / "syft").exists()


def test_install_syft_needs_a_sha256_tool(tmp_path: Path) -> None:
    """With neither sha256sum nor shasum on PATH it stops, and says why, before downloading."""
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    _stub(stubs, "uname", 'case "$1" in -s) echo Linux;; -m) echo x86_64;; esac')
    _stub(stubs, "curl", f'touch "{tmp_path}/curl-called"; exit 1')
    bash = shutil.which("bash")
    assert bash is not None
    result = subprocess.run(
        [bash, str(SCRIPT)],
        env={"PATH": str(stubs), "RUNNER_TEMP": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode != 0
    assert "no sha256 tool" in result.stderr
    assert "checksum mismatch" not in result.stderr
    assert result.stdout == ""
    assert not (tmp_path / "curl-called").exists()


def test_ci_supply_chain_uses_install_script() -> None:
    job: dict[str, Any] = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]["supply-chain"]
    assert "permissions" not in job  # unchanged: the workflow's contents: read
    uses = [str(step.get("uses", "")) for step in job["steps"]]
    assert not any(u.startswith("anchore/") for u in uses)
    runs = "\n".join(str(step.get("run", "")) for step in job["steps"])
    assert "scripts/install_syft.sh" in runs
    assert "syft scan dir:. -o cyclonedx-json=sbom.cdx.json" in runs
    assert "pip-audit" in runs
    upload = next(s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/upload-"))
    assert upload["with"]["path"] == "sbom.cdx.json"
    assert "anchore/sbom-action" not in CI.read_text(encoding="utf-8")

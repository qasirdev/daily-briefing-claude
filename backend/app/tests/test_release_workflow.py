"""Spec 020: the tag-triggered release workflow, checked statically (design §11.8)."""

import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import yaml
from check_pinned_actions import find_unpinned

ROOT = Path(__file__).parents[3]
RELEASE = ROOT / ".github" / "workflows" / "release.yml"
IMAGE = "ghcr.io/qasirdev/daily-briefing-demo"
SOURCE_ARCHIVE = "daily-briefing-claude-${VERSION}-src.tar.gz"
PLUGIN_ARCHIVE = "fde-harness-${PLUGIN_VERSION}.tar.gz"

# Design §11.8: jobs split by privilege, each with only what it needs.
PERMISSIONS = {
    "build": {"contents": "read"},
    "push-image": {"contents": "read", "packages": "write"},
    "attest": {
        "contents": "read",
        "id-token": "write",
        "attestations": "write",
        "artifact-metadata": "write",
        "packages": "write",
    },
    "publish": {"contents": "write"},
}
NEEDS = {
    "build": set(),
    "push-image": {"build"},
    "attest": {"build", "push-image"},
    "publish": {"build", "attest"},
}


def _workflow() -> dict[Any, Any]:
    data: dict[Any, Any] = yaml.safe_load(RELEASE.read_text(encoding="utf-8"))
    return data


def _steps(job: str) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = _workflow()["jobs"][job]["steps"]
    return steps


def _run_text(job: str) -> str:
    return "\n".join(str(step.get("run", "")) for step in _steps(job))


def _needs(job: dict[str, Any]) -> set[str]:
    needs = job.get("needs", [])
    return {needs} if isinstance(needs, str) else set(needs)


def _attest_steps() -> list[dict[str, Any]]:
    return [s for s in _steps("attest") if str(s.get("uses", "")).startswith("actions/attest@")]


def _shell_vars(value: Any) -> str:
    """Write the attest job's `${{ env.X }}` inputs as the build job's `${X}` shell variables."""
    return re.sub(r"\$\{\{ env\.(\w+) \}\}", r"${\1}", str(value))


def _kind(step: dict[str, Any]) -> str:
    inputs = step["with"]
    if inputs.get("subject-name") == IMAGE:
        return "image"
    path = _shell_vars(inputs.get("subject-path", ""))
    if path.endswith(SOURCE_ARCHIVE):
        return "source"
    if path.endswith(PLUGIN_ARCHIVE):
        return "plugin"
    raise AssertionError(f"attest step with an unknown subject: {inputs}")


def test_release_triggers_only_on_version_tags() -> None:
    workflow = _workflow()
    triggers = workflow.get("on", workflow.get(True))  # PyYAML reads the bare `on` key as True
    assert triggers == {"push": {"tags": ["v*"]}}
    assert workflow["concurrency"] == "release-${{ github.ref }}"
    text = RELEASE.read_text(encoding="utf-8")
    assert "pull_request_target" not in text
    assert "workflow_dispatch" not in text


def test_release_permissions_least_privilege_per_job() -> None:
    workflow = _workflow()
    assert workflow["permissions"] == {}
    jobs = workflow["jobs"]
    assert set(jobs) == set(PERMISSIONS)
    for name, job in jobs.items():
        assert job["permissions"] == PERMISSIONS[name], name
        assert _needs(job) == NEEDS[name], name
    # The attest job's packages: write is for push-to-registry only, and says so.
    attest_lines = RELEASE.read_text(encoding="utf-8").split("\n  attest:\n", 1)[1]
    assert re.search(r"packages: write\s+#.*push-to-registry", attest_lines.split("steps:")[0])
    text = RELEASE.read_text(encoding="utf-8")
    assert "secrets: inherit" not in text
    assert set(re.findall(r"secrets\.\w+", text)) == {"secrets.GITHUB_TOKEN"}  # GHCR login only
    # Nothing is interpolated into a shell script; values reach `run:` through `env:`.
    for name in jobs:
        for step in _steps(name):
            assert "${{" not in str(step.get("run", "")), (name, step.get("name"))


def test_every_artifact_kind_is_attested_with_provenance_and_sbom() -> None:
    steps = _attest_steps()
    predicate_inputs = {"sbom-path", "predicate", "predicate-path"}
    provenance = [s for s in steps if not predicate_inputs & set(s["with"])]
    sboms = [s for s in steps if "sbom-path" in s["with"]]
    assert len(provenance) + len(sboms) == len(steps)
    assert sorted(_kind(s) for s in provenance) == ["image", "plugin", "source"]
    assert sorted(_kind(s) for s in sboms) == ["image", "plugin", "source"]
    build_runs = _run_text("build")
    sbom_paths = [_shell_vars(s["with"]["sbom-path"]) for s in sboms]
    assert len(set(sbom_paths)) == 3
    for path in sbom_paths:
        assert path.endswith(".cdx.json")
        assert path.rsplit("/", 1)[-1] in build_runs  # the build job writes this SBOM
    for step in steps:
        if _kind(step) == "image":
            assert step["with"]["push-to-registry"] is True
            assert step["with"]["subject-digest"] == "${{ needs.push-image.outputs.digest }}"
        else:
            assert "push-to-registry" not in step["with"]


def test_build_makes_the_three_artifacts() -> None:
    runs = _run_text("build")
    assert 'git archive --format=tar.gz --prefix="daily-briefing-claude-${VERSION}/"' in runs
    assert SOURCE_ARCHIVE in runs
    assert PLUGIN_ARCHIVE in runs
    assert "plugins/fde-harness/.claude-plugin/plugin.json" in runs
    assert "docker build" in runs and "docker save" in runs
    pushes = _run_text("push-image")
    assert f"IMAGE: {IMAGE}" in RELEASE.read_text(encoding="utf-8")
    assert 'docker push "$IMAGE:$VERSION"' in pushes
    assert _workflow()["jobs"]["push-image"]["outputs"]["digest"]


def test_publish_attaches_archives_and_sboms_to_the_verified_tag() -> None:
    runs = _run_text("publish")
    assert 'gh release create "$GITHUB_REF_NAME" "${args[@]}"' in runs
    assert 'args=(--verify-tag --notes-file "$RUNNER_TEMP/notes.md"' in runs
    assert SOURCE_ARCHIVE in runs and PLUGIN_ARCHIVE in runs
    assert runs.count(".cdx.json") == 3
    assert "image.tar" not in runs  # the image ships through GHCR, not the release


def test_publish_marks_prerelease_tags() -> None:
    step = next(s for s in _steps("publish") if "gh release create" in str(s.get("run", "")))
    assert step.get("shell") == "bash"  # the arguments are a bash array
    run = str(step["run"])
    condition = 'if [[ "$VERSION" == *-* ]]; then'
    assert condition in run
    branch = run.split(condition, 1)[1].split("fi", 1)[0]
    assert "args+=(--prerelease)" in branch
    assert run.index(condition) < run.index("gh release create")


def test_release_build_refuses_tags_not_on_main() -> None:
    steps = _steps("build")
    checkout = steps[0]
    assert str(checkout["uses"]).startswith("actions/checkout@")
    assert checkout["with"]["fetch-depth"] == 0
    runs = [str(s.get("run", "")) for s in steps]
    guard = next(i for i, run in enumerate(runs) if "merge-base --is-ancestor" in run)
    assert "git fetch --no-tags origin +refs/heads/main:refs/remotes/origin/main" in runs[guard]
    assert 'git merge-base --is-ancestor "$GITHUB_SHA" origin/main' in runs[guard]
    assert steps[guard].get("shell") == "bash"  # errexit and pipefail
    # It runs before anything is built.
    first_build = next(i for i, run in enumerate(runs) if "git archive" in run or "docker" in run)
    assert guard < first_build


def test_release_actions_pinned_by_sha(tmp_path: Path) -> None:
    shutil.copy(RELEASE, tmp_path / RELEASE.name)
    assert find_unpinned(tmp_path) == []
    uses = [line for line in RELEASE.read_text(encoding="utf-8").splitlines() if "uses:" in line]
    assert uses
    for line in uses:
        assert re.search(r"@[0-9a-f]{40} # v\d", line), line  # SHA pin with its tag beside it


def test_release_uses_install_syft_script() -> None:
    runs = _run_text("build")
    assert "scripts/install_syft.sh" in runs
    assert runs.count("-o cyclonedx-json=") == 3
    assert "anchore/" not in RELEASE.read_text(encoding="utf-8")


RETRY_LOOP = ("for attempt in 1 2 3; do", 'if "$@"; then return 0; fi')


def _release_step() -> dict[str, Any]:
    return next(s for s in _steps("publish") if "gh release create" in str(s.get("run", "")))


def test_publish_gives_the_write_token_only_to_the_release_step() -> None:
    publish = _workflow()["jobs"]["publish"]
    assert "GH_TOKEN" not in publish.get("env", {})  # not job-level
    others = [s for s in publish["steps"] if "gh release create" not in str(s.get("run", ""))]
    assert others  # the artifact download
    for step in others:
        assert "GH_TOKEN" not in step.get("env", {}), step.get("name")
        assert "token" not in str(step.get("with", {})), step.get("name")
    assert _release_step()["env"] == {"GH_TOKEN": "${{ github.token }}"}


def test_release_network_writes_retry_three_times_with_backoff() -> None:
    push = next(s for s in _steps("push-image") if "docker push" in str(s.get("run", "")))
    for step in (push, _release_step()):
        run = str(step["run"])
        assert step.get("shell") == "bash"
        assert "retry() {" in run and all(part in run for part in RETRY_LOOP)
        assert "sleep $(( attempt * 5 ))" in run
        assert "uses" not in step  # a bash loop, no new action
    push_run = str(push["run"])
    assert 'retry docker push "$IMAGE:$VERSION"' in push_run
    assert '"$(retry docker buildx imagetools inspect "$IMAGE:$VERSION"' in push_run
    assert re.search(r"^retry publish$", str(_release_step()["run"]), re.MULTILINE)


def test_publish_uploads_with_clobber_when_the_release_exists() -> None:
    run = str(_release_step()["run"])
    exists = 'if gh release view "$GITHUB_REF_NAME" >/dev/null 2>&1; then'
    assert exists in run
    upload, create = run.split(exists, 1)[1].split("else", 1)
    assert 'gh release upload "$GITHUB_REF_NAME" "${files[@]}" --clobber' in upload
    assert 'gh release create "$GITHUB_REF_NAME" "${args[@]}" "${files[@]}"' in create


DRAFT_QUERY = "release view v1.2.3 --json isDraft -q .isDraft"


def _run_publish(
    tmp_path: Path, *, exists: bool, failures: int, draft: bool = False
) -> tuple[int, list[str]]:
    """Run the real publish script with stub `gh` and `sleep` on PATH: no network."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True)
    log = tmp_path / "gh.log"
    count = tmp_path / "count"
    count.write_text("0")
    gh = bin_dir / "gh"
    gh.write_text(
        "#!/usr/bin/env bash\n"
        f'echo "$*" >> "{log}"\n'
        f'if [[ "$2" == view && "$4" == --json ]]; then echo {str(draft).lower()}; exit 0; fi\n'
        f'if [[ "$2" == view ]]; then exit {0 if exists else 1}; fi\n'
        f'n=$(( $(cat "{count}") + 1 )); echo "$n" > "{count}"\n'
        f"if (( n <= {failures} )); then exit 1; fi\n"
    )
    sleep = bin_dir / "sleep"
    sleep.write_text(f'#!/usr/bin/env bash\necho "sleep $*" >> "{log}"\n')
    for stub in (gh, sleep):
        stub.chmod(0o755)
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "RUNNER_TEMP": str(tmp_path),
        "VERSION": "v1.2.3",
        "PLUGIN_VERSION": "0.2.0",
        "GH_REPO": "example/repo",
        "GITHUB_REF_NAME": "v1.2.3",
    }
    done = subprocess.run(  # noqa: S603 - bash with a fixed script from the workflow
        ["bash", "-eo", "pipefail", "-c", str(_release_step()["run"])],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    return done.returncode, log.read_text().splitlines()


def test_publish_script_retries_and_recovers_on_rerun(tmp_path: Path) -> None:
    code, calls = _run_publish(tmp_path / "fresh", exists=False, failures=0)
    assert code == 0
    assert [c.split()[1] for c in calls] == ["view", "create"]
    assert "--verify-tag" in calls[1] and calls[1].count(".cdx.json") == 3
    code, calls = _run_publish(tmp_path / "rerun", exists=True, failures=1)
    assert code == 0  # an existing release: upload --clobber, retried after one failure
    assert calls == [
        calls[0],
        calls[1],
        "sleep 5",
        calls[0],
        calls[1],
        DRAFT_QUERY,  # still a draft? no: nothing to edit
    ]
    assert calls[1].startswith("release upload v1.2.3 ") and calls[1].endswith("--clobber")
    code, calls = _run_publish(tmp_path / "down", exists=False, failures=9)
    assert code != 0  # three attempts, then the step fails
    assert sum(1 for c in calls if c.startswith("release create")) == 3
    assert [c for c in calls if c.startswith("sleep")] == ["sleep 5", "sleep 10"]


def test_publish_rerun_publishes_a_release_left_as_a_draft(tmp_path: Path) -> None:
    run = str(_release_step()["run"])
    assert 'gh release view "$GITHUB_REF_NAME" --json isDraft -q .isDraft' in run
    assert 'gh release edit "$GITHUB_REF_NAME" --draft=false' in run
    assert re.search(r"^  retry undraft$", run, re.MULTILINE)  # inside the existed branch
    code, calls = _run_publish(tmp_path / "draft", exists=True, failures=0, draft=True)
    assert code == 0
    assert [c.split()[1] for c in calls] == ["view", "upload", "view", "edit"]
    assert calls[2] == DRAFT_QUERY
    assert calls[3] == "release edit v1.2.3 --draft=false"
    code, calls = _run_publish(tmp_path / "fresh", exists=False, failures=0, draft=True)
    assert code == 0 and [c.split()[1] for c in calls] == ["view", "create"]  # no undraft

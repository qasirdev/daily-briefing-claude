from __future__ import annotations

import copy
import json
import subprocess
import time
from collections.abc import Callable
from typing import Any

import pytest
from merge_gate import evaluate, main

HEAD = "a" * 40
OLD = "b" * 40
REVIEWER = "qasirdev"


def review(verdict: str, head: str) -> str:
    return (
        f"VERDICT: {verdict}\nfindings here\n---\n"
        "Reviewer: fresh-context subagent (fde-harness reviewer contract)\n"
        f"Reviewed-Head: {head}\n"
    )


def comment(body: str, author: str = REVIEWER, at: str = "2026-12-12T10:00:00Z") -> dict[str, Any]:
    return {"author": {"login": author}, "body": body, "createdAt": at}


def pr(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "number": 1,
        "state": "OPEN",
        "isDraft": False,
        "mergeable": "MERGEABLE",
        "headRefOid": HEAD,
        "statusCheckRollup": [
            {
                "__typename": "CheckRun",
                "name": "check",
                "status": "COMPLETED",
                "conclusion": "SUCCESS",
            }
        ],
        "comments": [comment(review("approve", HEAD))],
    }
    base.update(copy.deepcopy(over))
    return base


def check(status: str, conclusion: str) -> dict[str, Any]:
    return {"__typename": "CheckRun", "name": "c", "status": status, "conclusion": conclusion}


def test_all_green_and_approved_passes() -> None:
    result = evaluate(pr(), REVIEWER)
    assert result.ok is True
    assert result.reasons == []


def test_status_context_success_passes() -> None:
    p = pr(statusCheckRollup=[{"__typename": "StatusContext", "state": "SUCCESS"}])
    assert evaluate(p, REVIEWER).ok is True


def test_pending_check_blocks() -> None:
    result = evaluate(pr(statusCheckRollup=[check("IN_PROGRESS", "")]), REVIEWER)
    assert not result.ok
    assert any("check pending" in r for r in result.reasons)


def test_failed_check_blocks() -> None:
    result = evaluate(pr(statusCheckRollup=[check("COMPLETED", "FAILURE")]), REVIEWER)
    assert not result.ok
    assert any("check failed" in r for r in result.reasons)


def test_no_checks_blocks() -> None:
    result = evaluate(pr(statusCheckRollup=[]), REVIEWER)
    assert not result.ok
    assert any("no checks" in r for r in result.reasons)


def test_approve_for_old_head_blocks() -> None:
    result = evaluate(pr(comments=[comment(review("approve", OLD))]), REVIEWER)
    assert not result.ok
    assert any("no approve for head" in r for r in result.reasons)


def test_later_not_done_overrides_earlier_approve() -> None:
    comments = [
        comment(review("approve", HEAD), at="2026-12-12T10:00:00Z"),
        comment(review("not-done", HEAD), at="2026-12-12T11:00:00Z"),
    ]
    assert not evaluate(pr(comments=comments), REVIEWER).ok


def test_approve_from_other_author_ignored() -> None:
    result = evaluate(pr(comments=[comment(review("approve", HEAD), author="mallory")]), REVIEWER)
    assert not result.ok
    assert any("no approve for head" in r for r in result.reasons)


def test_reviewed_head_in_findings_does_not_count() -> None:
    body = f"VERDICT: approve\nReviewed-Head: {HEAD}\n---\nReviewer: x\nReviewed-Head: {OLD}\n"
    assert not evaluate(pr(comments=[comment(body)]), REVIEWER).ok


def test_draft_blocks() -> None:
    assert not evaluate(pr(isDraft=True), REVIEWER).ok


def test_conflicting_blocks() -> None:
    assert not evaluate(pr(mergeable="CONFLICTING"), REVIEWER).ok


def test_closed_blocks() -> None:
    assert not evaluate(pr(state="MERGED"), REVIEWER).ok


def test_skipped_check_allowed() -> None:
    assert evaluate(pr(statusCheckRollup=[check("COMPLETED", "SKIPPED")]), REVIEWER).ok


def test_pending_status_context_blocks() -> None:
    p = pr(statusCheckRollup=[{"__typename": "StatusContext", "state": "PENDING"}])
    result = evaluate(p, REVIEWER)
    assert not result.ok
    assert any("check pending" in r for r in result.reasons)


def test_failed_status_context_blocks() -> None:
    p = pr(statusCheckRollup=[{"__typename": "StatusContext", "state": "FAILURE"}])
    result = evaluate(p, REVIEWER)
    assert not result.ok
    assert any("check failed" in r for r in result.reasons)


MERGE_ARGV = ["gh", "pr", "merge", "1", "--repo", "o/r", "--merge", "--match-head-commit", HEAD]


def fake_run(
    calls: list[list[str]], payload: dict[str, Any], merge_rc: int = 0
) -> Callable[..., subprocess.CompletedProcess[str]]:
    def run(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        if argv[:3] == ["gh", "pr", "view"]:
            return subprocess.CompletedProcess(argv, 0, json.dumps(payload), "")
        return subprocess.CompletedProcess(argv, merge_rc, "", "")

    return run


def test_main_merges_with_exact_argv_when_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", fake_run(calls, pr()))
    rc = main(["x", "1", "--repo", "o/r", "--reviewer", REVIEWER, "--merge"])
    assert rc == 0
    assert calls[-1] == MERGE_ARGV


def test_main_without_merge_flag_does_not_merge(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", fake_run(calls, pr()))
    assert main(["x", "1", "--repo", "o/r", "--reviewer", REVIEWER]) == 0
    assert all(c[:3] != ["gh", "pr", "merge"] for c in calls)


def test_main_does_not_merge_when_not_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", fake_run(calls, pr(isDraft=True)))
    assert main(["x", "1", "--repo", "o/r", "--reviewer", REVIEWER, "--merge"]) == 1
    assert all(c[:3] != ["gh", "pr", "merge"] for c in calls)


def test_main_gh_failure_exits_2_with_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def run(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 1, "", "boom")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    assert main(["x", "1", "--repo", "o/r", "--reviewer", REVIEWER, "--merge"]) == 2
    assert len(calls) == 3


def test_main_timeout_and_missing_gh_exit_2(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(time, "sleep", lambda _s: None)

    def timeout(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(argv, 60)

    def missing(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("gh")

    args = ["x", "1", "--repo", "o/r", "--reviewer", REVIEWER]
    monkeypatch.setattr(subprocess, "run", timeout)
    assert main(args) == 2
    monkeypatch.setattr(subprocess, "run", missing)
    assert main(args) == 2


def test_main_bad_json_exits_2(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        subprocess, "run", lambda argv, **_: subprocess.CompletedProcess(argv, 0, "not json", "")
    )
    assert main(["x", "1", "--repo", "o/r", "--reviewer", REVIEWER]) == 2

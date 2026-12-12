#!/usr/bin/env python3
"""Decide whether a PR may be merged: green checks plus a head-pinned reviewer approve."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from typing import Any, NamedTuple

PR_FIELDS = "number,state,isDraft,mergeable,headRefOid,statusCheckRollup,comments"
RETRIES = 2
BACKOFF_SECONDS = 1.0
OK_CONCLUSIONS = {"SUCCESS", "SKIPPED", "NEUTRAL"}
REVIEWED_HEAD = re.compile(r"^Reviewed-Head:\s*([0-9a-f]{40})\s*$")


class GateResult(NamedTuple):
    ok: bool
    reasons: list[str]


def _check_reasons(checks: list[dict[str, Any]]) -> list[str]:
    if not checks:
        return ["no checks reported"]
    reasons: list[str] = []
    for entry in checks:
        name = str(entry.get("name") or entry.get("context") or "unnamed")
        if entry.get("__typename") == "StatusContext":
            state = entry.get("state")
            if state == "SUCCESS":
                continue
            kind = "pending" if state in {"PENDING", "EXPECTED"} else "failed"
            reasons.append(f"check {kind}: {name} ({state})")
        elif entry.get("status") != "COMPLETED":
            reasons.append(f"check pending: {name} ({entry.get('status')})")
        elif entry.get("conclusion") not in OK_CONCLUSIONS:
            reasons.append(f"check failed: {name} ({entry.get('conclusion')})")
    return reasons


def _verdict(body: str) -> str | None:
    for line in body.splitlines():
        if line.startswith("VERDICT:"):
            return line.rstrip()
    return None


def _reviewed_head(body: str) -> str | None:
    lines = body.splitlines()
    separators = [i for i, line in enumerate(lines) if line.strip() == "---"]
    if not separators:
        return None
    for line in lines[separators[-1] + 1 :]:
        match = REVIEWED_HEAD.match(line.strip())
        if match:
            return match.group(1)
    return None


def _review_reasons(pr: dict[str, Any], reviewer_login: str) -> list[str]:
    head = str(pr.get("headRefOid", ""))
    mine = [
        c
        for c in pr.get("comments") or []
        if (c.get("author") or {}).get("login") == reviewer_login
        and _verdict(str(c.get("body", ""))) is not None
    ]
    mine.sort(key=lambda c: str(c.get("createdAt", "")))
    missing = f"no approve for head {head[:12]}"
    if not mine:
        return [missing]
    body = str(mine[-1].get("body", ""))
    verdict = _verdict(body)
    if _reviewed_head(body) != head:
        return [f"{missing}: latest review is for another head"]
    if verdict != "VERDICT: approve":
        return [f"{missing}: latest verdict is {verdict}"]
    return []


def evaluate(pr: dict[str, Any], reviewer_login: str) -> GateResult:
    reasons: list[str] = []
    if pr.get("state") != "OPEN":
        reasons.append(f"PR is not open ({pr.get('state')})")
    if pr.get("isDraft"):
        reasons.append("PR is a draft")
    if pr.get("mergeable") != "MERGEABLE":
        reasons.append(f"PR is not mergeable ({pr.get('mergeable')})")
    reasons.extend(_check_reasons(pr.get("statusCheckRollup") or []))
    reasons.extend(_review_reasons(pr, reviewer_login))
    return GateResult(not reasons, reasons)


def _fetch(number: str, repo: str) -> dict[str, Any] | None:
    argv = ["gh", "pr", "view", number, "--repo", repo, "--json", PR_FIELDS]
    reason = "unknown error"
    for attempt in range(RETRIES + 1):
        if attempt:
            time.sleep(BACKOFF_SECONDS * attempt)
        try:
            view = subprocess.run(argv, capture_output=True, text=True, timeout=60, check=False)
        except subprocess.TimeoutExpired:
            reason = "gh pr view timed out"
            continue
        except FileNotFoundError:
            print("merge gate: gh not found", file=sys.stderr)
            return None
        if view.returncode != 0:
            reason = f"gh pr view exited {view.returncode}"
            continue
        try:
            data = json.loads(view.stdout)
        except json.JSONDecodeError:
            reason = "gh pr view returned invalid JSON"
            continue
        if isinstance(data, dict):
            return data
        reason = "gh pr view returned unexpected JSON"
    print(f"merge gate: {reason}", file=sys.stderr)
    return None


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pr")
    parser.add_argument("--repo", required=True)
    parser.add_argument("--reviewer", required=True)
    parser.add_argument("--merge", action="store_true")
    args = parser.parse_args(argv[1:])

    pr = _fetch(args.pr, args.repo)
    if pr is None:
        return 2
    result = evaluate(pr, args.reviewer)
    if not result.ok:
        for reason in result.reasons:
            print(reason)
        return 1
    print("merge gate: ok")
    if args.merge:
        merged = subprocess.run(
            [
                "gh",
                "pr",
                "merge",
                args.pr,
                "--repo",
                args.repo,
                "--merge",
                "--match-head-commit",
                str(pr["headRefOid"]),
            ],
            timeout=60,
            check=False,
        )
        return merged.returncode
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

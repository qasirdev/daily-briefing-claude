# 0008. Merge gate: green CI plus a fresh-context review of the exact head

Date: 2026-12-12

## Status
Accepted

## Context
Standing rule 10 says the agent that wrote code never reviews it alone, and a reviewer with fresh context gives
the verdict. Rule 11 says one pull request does one thing. The Phase 1 design lets PRs merge without the owner
when the checks are green and a reviewer approves, and keeps the owner as the fallback
([design section 3](../superpowers/specs/2026-12-12-phase-1-thin-briefing-design.md)). It needs a check a script
can make, so that "reviewed" cannot mean a stale review of an older commit.

## Decision
We will merge a PR only when `plugins/fde-harness/scripts/merge_gate.py` passes. The script succeeds only when:
- the PR is open, not a draft and mergeable, and at least one check ran;
- every check finished green (skipped and neutral count as green);
- the reviewer's latest verdict comment is `VERDICT: approve`, and its `Reviewed-Head:` footer equals the PR's
  current head commit.
A new push changes the head, so an older approve stops counting (`test_approve_for_old_head_blocks`), and a later
`not-done` overrides an earlier approve. With `--merge` the script passes `--match-head-commit`, so the merge fails if
the head moved (`test_main_merges_with_exact_argv_when_ok`). `unsure` or `not-done` verdicts wait for the owner (design section 3).

The CI `claude-review` job is skipped, because the repo has no Anthropic API key
([workflow](../../.github/workflows/claude-review.yml): "ANTHROPIC_API_KEY is not set; skipping"). The review is therefore done
locally, by a reviewer started with fresh context, which posts the verdict comment. Phase 1 design section 3 records this as
"local fresh-context reviewer only".

Alternatives considered (inferred; the design records none for this decision):
- **Merge on green CI alone.** Rejected by rule 10: nothing independent would have looked at the diff.
- **The owner reviews every PR.** Kept as the fallback for `unsure`, `not-done` and owner-only PRs, but not the default path.
- **The CI Claude review as the gate.** Not available without a key, so it is skipped and cannot be the gate.

## Consequences
- A reviewer's verdict is pinned to one commit, and the merge is pinned to the same commit.
- The harness's own README states the residual: the comment is posted from the same GitHub account as the author,
  so the footer records that a fresh-context review covered that head. The gate proves the head was reviewed, not
  who reviewed it ([plugin README](../../plugins/fde-harness/README.md)).
- Some PRs are outside the gate. The one-sentence amendment to rule 5 is an owner-only draft PR (PR #33, a draft when this was written), and the gate is never run on it ([ADR 0009](0009-delivery-as-owner-configured-output.md)).
- Because the review runs locally, it depends on the process being followed. The gate checks the comment, not how it was produced.
- The gate retries `gh` failures and exits 2 when it cannot fetch the PR, rather than guessing (`test_main_gh_failure_exits_2_with_retries`).

## References
- Merged: PR #3 (design), PR #4 (merge gate for green checks and a head-pinned reviewer approve).
- Code and tests: [merge_gate.py](../../plugins/fde-harness/scripts/merge_gate.py), [test_merge_gate.py](../../plugins/fde-harness/tests/test_merge_gate.py).
- Specs and design: [000 standing rules](../../specs/000-standing-rules.md) (rules 10 and 11), Phase 1 design section 3 (linked above).

# Standing rules

Every feature must keep these; reviewers cite them by number.

1. Every API endpoint requires authentication.
2. No personal data in logs or traces. Event titles are masked.
3. No hard-coded secrets. A secret scan runs before every commit and again in CI.
4. All calendar and task text is **untrusted input**. It is screened before any model call and never treated as instructions.
5. The agent **proposes** and **I approve**. Any write or send goes through a confirm card. Delivering the validated briefing to a destination the owner configured is output, not a send; the agent never chooses a recipient.
6. Every run is traced: steps, tool calls, model, tokens, cost, verdict.
7. Every external call has a timeout and a bounded retry. Writes are idempotent, so repeating them is safe.
8. Every briefing item is labelled **observed** (from a source) or **suggested** (the model's inference).
9. Dependencies are locked. GitHub Actions are pinned by SHA. CI produces an SBOM. Dependabot proposes version updates once a week, only for releases at least 14 days old (cooldown), one PR per bump; security updates are not delayed.
10. The agent that wrote code never reviews it alone. A reviewer with fresh context gives the verdict.
11. One pull request does one thing.
12. **Least privilege, shortest life** (agreed 2026-12-12): no agent (Claude Code while developing, or the
    briefing agent at runtime) holds more access than the user who asked, or keeps it longer than the task.
    - Real credentials never sit in plain text where an agent can read them.
    - Tokens stay in the tool layer and never enter the model's context.
    - Calendar access is a read-only, per-run, short-lived token from a test Google account in dev.
    - Dev and CI use separate, spend-capped model-provider keys (OpenRouter).

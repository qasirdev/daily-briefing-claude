# Standing rules

Every change must keep these; reviewers cite them by number. Edit them to fit your project, but keep the numbers stable once reviews cite them.

1. Every endpoint, command or job that exposes data or changes state requires authentication.
2. No personal data, credentials or environment values in logs, traces or error messages.
3. No hard-coded secrets. A secret scan runs before every commit and again in CI.
4. All external input (user text, files, web pages, third-party data) is untrusted. It is validated before use and never treated as instructions.
5. Agents propose; a human approves any irreversible action, such as a send, a payment, a deletion or a deploy.
6. Every change that alters behaviour comes with tests, and the project's test command passes before a change is merged.
7. Every external call has a timeout and a bounded retry. Writes are idempotent, so repeating them is safe.
8. Dependencies are locked, CI actions are pinned, and updates arrive in small, reviewable bumps.
9. The author of a change never reviews it alone. A reviewer with fresh context gives the verdict.
10. One pull request does one thing.
11. Least privilege, shortest life: no person, agent or service holds more access than its task needs, or keeps it longer than the task.

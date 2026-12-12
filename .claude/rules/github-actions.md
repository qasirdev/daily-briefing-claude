---
paths: [".github/workflows/**"]
---

# GitHub Actions rules

- Pin every `uses:` to a full 40-hex commit SHA, with the tag in a trailing comment
  (`uses: actions/checkout@<sha> # v4.2.2`). `make pinned` enforces this.
- Set top-level `permissions: contents: read`; a job widens only what it needs.
- Never echo secrets or print them to logs.

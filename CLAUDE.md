@AGENTS.md

# Claude Code notes

- Start sessions with `make claude` (loads the `fde-harness` plugin in auto permission mode).
- Skills for the loop: `/fde-harness:interview-to-spec`, `/fde-harness:feature-scaffold`,
  `/fde-harness:review`, `/fde-harness:adr`.
- Feature context loads from each folder's `CLAUDE.md`, which imports its `AGENTS.md`.
- The Stop hook runs `make check` before you finish; fix failures instead of stopping.

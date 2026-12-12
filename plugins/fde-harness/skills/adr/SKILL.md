---
name: adr
description: Record an architecture decision as a short ADR in docs/adr/<NNNN>-<slug>.md from the plugin template, with the next number taken from the scaffold script.
---

# Architecture decision record

Argument: the decision title. Ask if it is missing.

## Steps

1. Read `${CLAUDE_PLUGIN_ROOT}/templates/adr.md`.
2. Ask the user, one question at a time, only what the conversation has not already answered:
   - **Context**: what problem forces a decision now?
   - **Decision**: what was chosen, and which alternatives were rejected and why?
   - **Consequences**: what gets easier, what gets harder, and what follow-up work it creates?
3. Pick the slug: the title in lowercase, words joined by hyphens, only `a-z`, `0-9` and `-`.
4. Get the number from the script, never by counting yourself:

   `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/scaffold.py" next-number docs/adr 4`

5. Write `docs/adr/<number>-<slug>.md` from the template, creating `docs/adr/` if it is missing. Set Status to `Proposed` unless the user says it is accepted. Keep it to one page.
6. Show the user the path and a two-line summary.

## Rules

- ADRs are append-only. To change an earlier decision, write a new ADR and set the old one's Status to `Superseded by <NNNN>`; touch nothing else in it.
- Never commit or push.

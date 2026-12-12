---
name: interview-to-spec
description: Interview the user one question at a time about a new feature, then write a concrete numbered spec to specs/<NNN>-<slug>.md from the plugin template, with assumptions listed.
---

# Interview to spec

Argument: the feature name or a one-line idea. Ask if it is missing.

## Steps

1. Read `${CLAUDE_PLUGIN_ROOT}/templates/spec.md`. Skim the repo's `README.md` and any existing `specs/` so questions do not repeat what is known.
2. Interview the user. Ask **one question at a time** and wait for the answer before the next. Prefer a multiple-choice question with a recommended option when the choices are clear. Keep going until all three are concrete:
   - **What**: what the feature does, for whom, and why.
   - **Constraints**: technical, security, data and performance limits.
   - **Acceptance checks**: observable results. Each must be specific enough to become one test. Reject vague ones ("works well") and ask for a number, an input and an expected output.
3. Ask what is out of scope. Anything the user cannot settle becomes an assumption, not a guess hidden in the text.
4. Pick the slug: the feature name in lowercase, words joined by hyphens, only `a-z`, `0-9` and `-`.
5. Get the number from the script, never by counting yourself:

   `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/scaffold.py" next-number specs 3`

6. Create `specs/` if it is missing, then write `specs/<number>-<slug>.md` from the template: the sections What, Constraints, Acceptance checks (numbered), Out of scope, and Assumptions.
7. Show the user the path and the acceptance checks, and ask them to confirm or correct.

## Rules

- Never commit or push. Leave the file for the user to review.
- Do not write code. The next step is `feature-scaffold`, then the build.
- Do not overwrite an existing spec; the script's number is always new.

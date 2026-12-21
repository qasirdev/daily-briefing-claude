---
name: feature-scaffold
description: Create a new feature folder (AGENTS.md, CLAUDE.md, package files, tests) with the scaffold script, then fill in AGENTS.md from the feature's spec.
---

# Feature scaffold

Arguments: the feature name (lowercase letters, digits and underscores, starting with a letter) and, if there is one, the path of its spec in `specs/`.

## Steps

1. Run the script from the repo root:

   `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/scaffold.py" feature . <name>`

   It creates the folder under the repo's `features_dir` (from `.claude/fde-harness.json`, default `backend/app/features`) and prints the four created paths. If it exits with an error (bad name, the folder exists, or a `features_dir` outside the repo), report the message to the user and stop. Do not create files by hand to work around it.
2. Read the spec (ask for its path if unknown). Edit only the `AGENTS.md` the script printed:
   - **Purpose**: one or two sentences from the spec's What.
   - **Owns**: the modules, tables and endpoints this feature will hold.
   - **Contracts**: the public functions, routes and schemas other code may rely on.
   - **Never**: the spec's Constraints that an agent could break by accident.
   - **Test command**: the exact command that runs this feature's tests.
   - **Learnings**: leave the heading with no entries.
3. Replace the `<feature>` placeholders in the file with the name.
4. Check the budget: `AGENTS.md` must stay at or under 60 lines. Be terse and link to the spec instead of copying it.

## Rules

- `CLAUDE.md` in the folder must stay exactly `@AGENTS.md` and one newline. Do not edit it.
- Do not write feature code here; that is the build step, driven by the spec's acceptance checks.
- Never commit or push.

# <feature>

## Purpose
One or two sentences: what this feature does and for whom.

## Owns
- Modules, tables and endpoints this feature is responsible for.

## Contracts
- Public functions, routes and schemas other code may rely on.

## Never
- Things an agent must not do here (for example, import from other features' internals).

## Test command
`uv run pytest backend/app/features/<feature>`

## Learnings
- Add short notes here when a mistake is corrected. Keep this file under 60 lines.

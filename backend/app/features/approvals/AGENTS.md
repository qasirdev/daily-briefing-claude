# approvals

## Purpose
Stores the action proposals the briefing model suggests, with their briefing, and expires them. Later tasks add approve, reject, execute and undo. Spec: `specs/014-approvals.md`.

## Owns
- `repo.py`: `ProposalStatus`, `ProposalView`, `end_of_day`, `insert_proposals`, `expire_superseded`, `expire_for_run`, `list_for_run`.
- Table `action_proposals` (model `db.models.ActionProposal`, migration `0004_proposals`).

## Contracts
- Writers take a session and never commit; `SqlBriefingStore.save` and `review(..., "discard")` call them inside their own transaction.
- `insert_proposals(..., positions=None)`: `position` is the proposal's ORIGINAL index in the model reply (0-4), never renumbered after drops; `ON CONFLICT (run_id, position) DO NOTHING`; args are `canonical_args`, sources `"kind:id"`.
- `expires_at = end_of_day(briefing_date, BRIEFING_TZ)`: local midnight starting the next day. `effective_status` is `expired` for a `proposed`/`approved` row once `now >= expires_at`; the stored status is not rewritten on read.
- A replacing run expires the date's other `proposed` and `approved` proposals; discard expires the run's `proposed` ones. `executed`, `failed`, `unknown` and `rejected` are never touched.
- Proposals of a `needs_review` briefing are stored too; they are not cards until the briefing is published.

## Never
- Execute anything here: no task writes, no memory writes, no calendar writes.
- Log, trace or put in an error code a proposal `reason` or args (standing rule 2); ids, codes and counts only.
- Commit inside a repo function; the caller owns the transaction.

## Test command
`uv run pytest backend/app/features/approvals` (db tests need `TEST_DATABASE_URL`)

## Learnings

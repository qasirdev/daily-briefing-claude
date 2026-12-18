# approvals

## Purpose
Stores the action proposals the briefing model suggests, with their briefing, and expires them. The executor approves, rejects, executes and undoes them idempotently. Spec: `specs/014-approvals.md`.

## Owns
- `repo.py`: `ProposalStatus`, `ProposalView`, `AuditEntry`, `ExecutionEntry`, `end_of_day`, `insert_proposals`, `expire_superseded`, `expire_for_run`, `list_for_run`, `audit_for_run`.
- `executor.py`: `Executor` (`approve`, `reject`, `execute`, `undo`), `ActionResult`, `idempotency_key`, `undo_key`, `canonical_json`, `memory_prefix`, `MemoryWriter`, `HookPoint`.
- `routes.py`: `POST /proposals/{id}/approve|reject|retry|undo`, `REFUSAL_MESSAGES`; `cards.py` (`build_cards`, `STATUS_MESSAGES`, no web imports); `templates/cards.html`. `repo.audit_for_run` feeds the run page (ids, states, codes, timestamps only).
- Tables `action_proposals` (migration `0004_proposals`) and `action_executions` (`0005_approvals`); models in `db.models`.
- `tests/fakes.py`: `LossySessionmaker` (loses commit responses).

## Contracts
- Writers take a session and never commit; `SqlBriefingStore.save` and `review(..., "discard")` call them inside their own transaction.
- `insert_proposals(..., positions=None)`: `position` is the proposal's ORIGINAL index in the model reply (0-4), never renumbered after drops; `ON CONFLICT (run_id, position) DO NOTHING`; args are `canonical_args`, sources `"kind:id"`.
- `expires_at = end_of_day(briefing_date, BRIEFING_TZ)`: local midnight starting the next day. `effective_status` is `expired` for a `proposed`/`approved` row once `now >= expires_at`; the stored status is not rewritten on read.
- A replacing run expires the date's other `proposed` and `approved` proposals; discard expires the run's `proposed` ones. `executed`, `failed`, `unknown` and `rejected` are never touched.
- Proposals of a `needs_review` briefing are stored too; they are not cards until the briefing is published.

- Executor: one transaction holds the task write, the `apply` row (unique key) and `proposal.status='executed'`; it locks the proposal row (`FOR UPDATE`) and re-checks inside. A commit that errors sets `unknown` only from the status read at the start (never over `executed`); a retry finds the keyed row first. All time decisions use the injected `clock()`.
- `remember` is two-phase: commit a `pending` apply row (`ON CONFLICT DO NOTHING`), then in a new transaction lock the proposal then the apply row (`FOR UPDATE`), append unless `has_marker`, and commit `executed`. `_precheck` and `reconcile_pending()` (startup and `GET /memory`) settle a `pending` row from the marker first: present is `executed` even after expiry, absent and dead is `failed`/`expired`. Retry and a lost final commit run the same locked phase 2. Terminal: `memory_full`, `memory_line_invalid`; transient: `memory_io`. Undo removes the marked line; no line text is stored in the database.
- Global lock order: the proposal row `FOR UPDATE`, then the apply row `FOR UPDATE`, in `execute`, `_precheck`, phase 2, `reconcile_pending` and `undo` (the `undo` row's foreign key takes `KEY SHARE` on the proposal).
- Undo (24 h) applies the inverse only when the task still equals the `after` snapshot, else `changed_since`.

## Never
- Write to the calendar or send anything; the executor only touches `tasks` and, through `MemoryWriter`, the memory file.
- Import `briefing.store`, `briefing.graph` or `web` from the executor.
- Log, trace or put in an error code a proposal `reason` or args (standing rule 2); ids, codes and counts only.
- Commit inside a repo function; the caller owns the transaction.

- Import `openai`, `llm.client` or `calendar.google` (directly or through `runs`/`briefing` imports): the web process never loads them. `cli.py` imports them only inside `run`, `google-auth` and `eval`, so the `serve` entrypoint stays clean; `test_boundaries.py` and `test_serve_command_import_graph_has_no_model_or_google_client` enforce it.

## Test command
`uv run pytest backend/app/features/approvals` (db tests need `TEST_DATABASE_URL`)

## Learnings

# briefing

## Purpose
The briefing contract, versioned prompt and reply validation, plus the checkpointed LangGraph agent that
loads tasks and events, screens them, asks the model, validates/repairs and saves the briefing.
Spec: `specs/010-briefing.md`.

## Owns
- `schema.py`: `Source`, `BriefingItem`, `Briefing` (with `proposals`, max 5), proposal and args models, `canonical_args`, input models, `BRIEFING_JSON_SCHEMA`.
- `validate.py`: `parse_reply`, `validate_briefing`.
- `prompt.py` and `prompts/briefing_v{1,2}.md` (v2 current): `PROMPT_VERSION`, `build_messages`, `build_repair_messages`.
- `graph.py`: `BriefingState`, `GraphDeps`, `RunRecorder`, `build_graph`, `MAX_ATTEMPTS`, `task_input`.
- `store.py`: `BriefingStore`, `SqlBriefingStore(sessionmaker, *, tz)`, `MemoryBriefingStore`, `BriefingView` (writes `briefings`/`briefing_items`).
- `service.py`: `run_briefing`, `RunResult`, `prune_checkpoints`, `postgres_checkpointer`, `CHECKPOINT_RETENTION_DAYS`. No endpoints.

## Contracts
- `parse_reply(text) -> Briefing | str`; the string is `invalid_json` or `schema:<loc>` and never contains reply text or model-chosen strings (unknown loc parts become `?`).
- `validate_briefing(b, inputs) -> list[str]` with `wrong_date`, `unknown_source:<kind>:<pos>`, `duplicate_item:<pos>`, `time_mismatch:<pos>`, `proposal_unknown_source:<pos>`, `proposal_unknown_task:<pos>` (0-based). Proposal args text is screened (NFKC, Cc/Cf removed) before length checks; `title` and `line` are single-line.
- `build_messages(inputs, *, degraded=(), preferences="") -> (system, user)`; inputs only ever appear inside `render_untrusted`. Non-empty `preferences` add the fixed line and `render_preferences(text)` (defanged `<user_preferences>` block) before the untrusted block, never in the system message; `PROMPT_VERSION` unchanged (spec 015). `"calendar" in degraded` adds `CALENDAR_DEGRADED_NOTE` before the block (repair too).
- Models use `extra="forbid"`. Schema max 15 items; the prompt asks for at most 10.
- Graph: `load_inputs → screen → generate → validate → guard | repair (attempts < 3) | mark_failed`; `repair → validate`. Review: `guard` (tier 1, no call) → `decide` on a fixable hit, else `classify` → `judge` (only when `judge_keys` is non-empty) → `decide` → `repair | persist | mark_failed`. `classify`/`judge` catch only `LlmError` or an unparsable reply (step `error`, `outcome=unavailable`, the review escalates); budget, cancel and timeout propagate. `GraphDeps.classifier/judge = None` means unavailable. `guard` clears earlier verdicts. Compile with a checkpointer; `thread_id = str(run_id)`.
- `run_briefing(deps, checkpointer, *, run_date=None, tz=None, resume_run_id=None)`: new runs need date and tz; resume ignores them, checks `run_state` (else `unknown_run`; a terminal budget code is returned as is; graph untouched), then `ainvoke(None, config)`.
- `load_inputs`: a plain `CalendarError` → no events, `degraded=["calendar"]`, `runs.mark_degraded`, step `ok` with `calendar=degraded`, `error=<class>`. `CalendarScopeError`/`CalendarAuthError` propagate (`calendar_auth`). `GraphDeps.memory` (`PreferencesSource`, `None` = none, not degraded) is read once into state `preferences`; `unavailable` adds `"memory"` to `degraded` (detail `memory=degraded`; else `ok`/`absent`); a resume never re-reads, and a checkpoint without it means no block. Preferences text never reaches logs, spans, details or codes.
- Resuming an `in_progress` run (crashed process) records `aget_state(config).next[0]` as an `unknown` step, `reason=interrupted`, before `ainvoke`; resuming a non-terminal `failed` run first calls `reopen_run`. `load_inputs` always writes `mark_degraded(id, bool(degraded))`. `RunResult.degraded` mirrors the state.
- Every model call goes through `call_llm` (one `limited_call` reservation; step detail `call`/`attempts`/`fallback`). `runs=None` still enforces `deps.limits` in memory.
- `ainvoke` runs inside `asyncio.timeout(limits.timeout_s)` with `RUN_DEADLINE` set: deadline → `run_timeout` (resumable). `finish_run` once per invocation.
- Exceptions → `finish_run(failed, error_code=error_code_for(exc))` (budget code or class name); cancellation is recorded then re-raised; a failing `finish_run` in that path is logged by class name and never replaces the outcome. `persist` → `succeeded/allow` (stored `published`) or `succeeded/escalate` (stored `needs_review`; `RunResult.verdict`); `mark_failed` → `failed/block/<state error_code>` (`validation_failed`, `repair_exhausted`, `all_items_dropped`). `guard` also runs `check_proposals` (state `proposal_drops`, original positions); only the remaining proposals are classified and judged (`proposal:<pos>`). `persist` drops `decide`'s `drop_items`, then tier-1 and `drop_proposals`, and saves the survivors with their original `proposal_positions`; a missing `drop_proposals` is recomputed like `drop_items`. `RunResult.error_code` mirrors the run.
- New runs first delete the checkpoints of every run older than 14 days (`run_ids_before(run_date-14d)`, no lower bound: fail closed).
- `SqlBriefingStore.save` upserts by date in one `INSERT … ON CONFLICT` (replacing sets `created_at = now()`); the same run twice is a no-op; a replacing run also overwrites `status` and clears `reviewed_at`. `latest()` returns the newest `published` briefing only; `latest_for(day)` returns any status. Sources stored as `"<kind>:<id>"`. `save` also writes the proposals (`approvals.repo`, `expires_at` = end of the date in `tz`) and expires the date's other runs' `proposed`/`approved` ones in the same transaction; `review(..., "discard")` expires the run's `proposed` ones.

## Never
- Log or trace task or event text (standing rule 2). Spans: ids, counts, model, cost only.
- Put model or task text in a prompt outside `render_untrusted`.
- Put deps, clients, tokens or secrets in graph state; state is JSON-safe plain data (rule 12).
- Open a span in app code without `app_span`/`traced_step` (the SDK would record exception text).
- Change the prompt without bumping `PROMPT_VERSION` and adding a new `prompts/briefing_vN.md`.

## Test command
`uv run pytest backend/app/features/briefing` (store and checkpointer db tests need `TEST_DATABASE_URL`)

## Learnings
- Problem codes are recorded and shown to the model: never put model-chosen strings in them. Repair problems go inside `render_untrusted`.
- `ainvoke(None, config)` on a thread with no checkpoint raises `EmptyInputError`; on a finished thread it returns the final state without re-running nodes.
- Type test states as `BriefingState`: mypy rejects `dict[str, Any]` for `ainvoke`.
- A node that raises `CancelledError` surfaces as `NodeCancelledError` (an `Exception`); only cancelling the outer task gives `CancelledError`.

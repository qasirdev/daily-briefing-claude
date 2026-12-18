"""Approve, reject, execute and undo proposals, idempotently (spec 014).

Writes to `tasks` happen directly in one transaction with the execution row and the proposal
status, so a crash leaves either all of it or none. Nothing here logs, traces or raises text
from a proposal (standing rule 2): results carry codes only.
"""

import asyncio
import hashlib
import json
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal, Protocol

from sqlalchemy import exists, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.features.db.models import ActionExecution, ActionProposal, Task
from backend.app.features.db.models import Briefing as BriefingRow
from backend.app.features.db.session import DB_CONNECTION_ERRORS
from backend.app.features.memory.store import MARKER_PREFIX_LEN, MemoryFullError

# Lock order, everywhere (execute, _precheck, remember phase 2 and undo): the proposal row
# `FOR UPDATE` first, then the apply row `FOR UPDATE`. The `undo` row insert takes
# `FOR KEY SHARE` on the proposal row through its foreign key, so an undo that held the apply
# row first could deadlock against a phase 2 that holds the proposal row.

REFUSAL_CODES = frozenset(
    {
        "not_found",
        "not_proposed",
        "expired",
        "briefing_not_published",
        "not_retryable",
        "not_executed",
        "undo_expired",
        "changed_since",
        "memory_not_configured",
    }
)
TRANSIENT_CODES = frozenset({"db_unavailable", "commit_unknown", "memory_io"})
UNDO_WINDOW = timedelta(hours=24)

HookPoint = Literal[
    "after_approve_commit", "after_pending_commit", "after_memory_write", "before_final_commit"
]
_TASK_FIELDS = ("title", "notes", "due_date", "priority", "status")
_UPDATABLE = ("title", "notes", "due_date", "priority")


def canonical_json(args: Mapping[str, Any]) -> str:
    return json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def idempotency_key(proposal_id: uuid.UUID, args: Mapping[str, Any]) -> str:
    return hashlib.sha256(f"{proposal_id}:{canonical_json(args)}".encode()).hexdigest()


def memory_prefix(key: str) -> str:
    """The marker id of a `remember` line: the first 12 hex digits of its idempotency key."""
    return key[:MARKER_PREFIX_LEN]


def undo_key(apply_key: str) -> str:
    return hashlib.sha256(f"undo:{apply_key}".encode()).hexdigest()


@dataclass(frozen=True)
class ActionResult:
    """`refused` changed nothing; the other statuses are the proposal's resulting state."""

    status: str  # executed | rejected | failed | unknown | refused
    code: str | None = None


class MemoryWriter(Protocol):
    def has_marker(self, prefix: str) -> bool: ...

    def append_line(self, line: str, prefix: str) -> None: ...

    def remove_marked(self, prefix: str) -> bool: ...


@dataclass(frozen=True)
class _Change:
    target_id: str
    before: dict[str, Any] | None
    after: dict[str, Any]
    inverse: dict[str, Any]


def _is_live(proposal: ActionProposal) -> bool:
    """A proposal whose `remember` may still be applied: approved, unknown or transient-failed."""
    return proposal.status in ("approved", "unknown") or (
        proposal.status == "failed" and proposal.error_code in TRANSIENT_CODES
    )


def _refused(code: str) -> ActionResult:
    return ActionResult("refused", code)


def _snapshot(task: Task) -> dict[str, Any]:
    return {
        "title": task.title,
        "notes": task.notes,
        "due_date": task.due_date.isoformat() if task.due_date else None,
        "priority": task.priority,
        "status": task.status,
    }


def _set_fields(task: Task, fields: Mapping[str, Any]) -> None:
    for name, value in fields.items():
        if name not in _TASK_FIELDS:
            continue
        if name == "due_date" and value is not None:
            value = date.fromisoformat(value)
        setattr(task, name, value)


async def _find_task(session: AsyncSession, task_id: Any) -> Task | None:
    try:
        key = uuid.UUID(str(task_id))
    except ValueError:
        return None
    return await session.get(Task, key, with_for_update=True)


async def _apply(session: AsyncSession, proposal: ActionProposal) -> _Change | str:
    """Write the domain change. A string is a terminal or transient failure code."""
    args = proposal.args
    if proposal.kind == "create_task":
        task = Task(
            id=uuid.uuid4(),
            title=args["title"],
            notes=args.get("notes"),
            due_date=date.fromisoformat(args["due_date"]) if args.get("due_date") else None,
            priority=args.get("priority", 2),
            status="open",
        )
        session.add(task)
        target = str(task.id)
        return _Change(target, None, _snapshot(task), {"op": "delete_task", "task_id": target})
    if proposal.kind in ("update_task", "complete_task"):
        found = await _find_task(session, args.get("task_id"))
        if found is None:
            return "task_not_found"
        before = _snapshot(found)
        target = str(found.id)
        if proposal.kind == "update_task":
            changes = {k: args[k] for k in _UPDATABLE if args.get(k) is not None}
        elif found.status == "done":
            return _Change(target, before, before, {"op": "noop"})
        else:
            changes = {"status": "done"}
        _set_fields(found, changes)
        inverse = {
            "op": "restore_task",
            "task_id": target,
            "fields": {k: before[k] for k in changes},
        }
        return _Change(target, before, _snapshot(found), inverse)
    return "memory_io"  # `remember` never gets here: it has its own two-phase path


class Executor:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        *,
        memory: MemoryWriter | None = None,
        clock: Callable[[], datetime] | None = None,
        hook: Callable[[HookPoint], Awaitable[None]] | None = None,
    ) -> None:
        self._maker = sessionmaker
        self._memory = memory
        self._clock = clock or (lambda: datetime.now(UTC))
        self._hook = hook

    async def _hit(self, point: HookPoint) -> None:
        if self._hook is not None:
            await self._hook(point)

    async def approve(self, proposal_id: uuid.UUID) -> ActionResult:
        now = self._clock()
        async with self._maker() as session:
            kind = await session.scalar(
                select(ActionProposal.kind).where(ActionProposal.id == proposal_id)
            )
            if kind is None:
                return _refused("not_found")
            if kind == "remember" and self._memory is None:
                return _refused("memory_not_configured")
            published = exists().where(
                BriefingRow.run_id == ActionProposal.run_id, BriefingRow.status == "published"
            )
            result = await session.execute(
                update(ActionProposal)
                .where(
                    ActionProposal.id == proposal_id,
                    ActionProposal.status == "proposed",
                    ActionProposal.expires_at > now,
                    published,
                )
                .values(status="approved", decided_at=now)
                .execution_options(synchronize_session=False)
            )
            if result.rowcount != 1:  # type: ignore[attr-defined]
                refusal = await self._refusal(session, proposal_id, now)
                await session.commit()  # keeps the `expired` marking, if one was made
                return refusal
            await session.commit()
        await self._hit("after_approve_commit")
        return await self.execute(proposal_id)

    async def _refusal(
        self, session: AsyncSession, proposal_id: uuid.UUID, now: datetime
    ) -> ActionResult:
        row = (
            await session.execute(
                select(ActionProposal.status, ActionProposal.expires_at).where(
                    ActionProposal.id == proposal_id
                )
            )
        ).one_or_none()
        if row is None:
            return _refused("not_found")
        if row.status == "expired":
            return _refused("expired")
        if row.status != "proposed":
            return _refused("not_proposed")
        if row.expires_at <= now:
            await session.execute(
                update(ActionProposal)
                .where(ActionProposal.id == proposal_id, ActionProposal.status == "proposed")
                .values(status="expired")
                .execution_options(synchronize_session=False)
            )
            return _refused("expired")
        return _refused("briefing_not_published")

    async def reject(self, proposal_id: uuid.UUID) -> ActionResult:
        async with self._maker() as session:
            result = await session.execute(
                update(ActionProposal)
                .where(ActionProposal.id == proposal_id, ActionProposal.status == "proposed")
                .values(status="rejected", decided_at=self._clock())
                .execution_options(synchronize_session=False)
            )
            await session.commit()
            if result.rowcount == 1:  # type: ignore[attr-defined]
                return ActionResult("rejected")
            return _refused(await self._absent_or(session, proposal_id, "not_proposed"))

    @staticmethod
    async def _absent_or(session: AsyncSession, proposal_id: uuid.UUID, code: str) -> str:
        """`not_found` when the proposal does not exist, else `code`."""
        found = await session.scalar(
            select(ActionProposal.id).where(ActionProposal.id == proposal_id)
        )
        return code if found is not None else "not_found"

    async def execute(self, proposal_id: uuid.UUID) -> ActionResult:
        """Apply an approved proposal; also the Retry for `unknown` and transient `failed`."""
        now = self._clock()
        start_status: str | None = None
        committing = False
        key = line = ""

        async def mark_committing() -> None:
            nonlocal committing
            committing = True  # an error from here on leaves the outcome unknown

        try:
            async with self._maker() as session:
                proposal = await session.scalar(
                    select(ActionProposal).where(ActionProposal.id == proposal_id).with_for_update()
                )
                if proposal is None:
                    return _refused("not_found")
                start_status = proposal.status
                key = idempotency_key(proposal.id, proposal.args)

                async def commit() -> None:
                    await mark_committing()
                    await session.commit()

                early = await self._precheck(session, proposal, key, now, commit)
                if early is not None:
                    return early
                if proposal.kind == "remember":
                    line = str(proposal.args.get("line", ""))
                    await self._begin_remember(session, proposal, key, commit)
                else:
                    change = await _apply(session, proposal)
                    if isinstance(change, str):
                        proposal.status, proposal.error_code = "failed", change
                        await commit()
                        return ActionResult("failed", change)
                    session.add(
                        ActionExecution(
                            proposal_id=proposal.id,
                            action="apply",
                            idempotency_key=key,
                            status="executed",
                            target_id=change.target_id,
                            before=change.before,
                            after=change.after,
                            inverse=change.inverse,
                            finished_at=now,
                        )
                    )
                    proposal.status, proposal.error_code = "executed", None
                    await self._hit("before_final_commit")
                    await commit()
                    return ActionResult("executed")
            await self._hit("after_pending_commit")
            return await self._finish_remember(proposal_id, key, line, now, mark_committing)
        except IntegrityError:
            # Lost the unique-key race: the transaction (domain write included) rolled back.
            try:
                recovered = await self._recover_duplicate(proposal_id)
            except DB_CONNECTION_ERRORS:
                return ActionResult("unknown", "commit_unknown")
            if recovered is None:
                # The driver message would carry SQL parameters (proposal text): code only.
                raise RuntimeError("execute_integrity") from None
            return recovered
        except DB_CONNECTION_ERRORS:
            if committing:
                await self._mark(proposal_id, start_status, "unknown", "commit_unknown")
                return ActionResult("unknown", "commit_unknown")
            await self._mark(proposal_id, start_status, "failed", "db_unavailable")
            return ActionResult("failed", "db_unavailable")

    async def _begin_remember(
        self,
        session: AsyncSession,
        proposal: ActionProposal,
        key: str,
        commit: Callable[[], Awaitable[None]],
    ) -> None:
        """Phase 1: commit a `pending` apply row (a no-op when another executor already did)."""
        await session.execute(
            pg_insert(ActionExecution)
            .values(
                id=uuid.uuid4(),
                proposal_id=proposal.id,
                action="apply",
                idempotency_key=key,
                status="pending",
                target_id=memory_prefix(key),
            )
            .on_conflict_do_nothing(index_elements=["idempotency_key"])
        )
        await commit()

    async def _finish_remember(
        self,
        proposal_id: uuid.UUID,
        key: str,
        line: str,
        now: datetime,
        mark_committing: Callable[[], Awaitable[None]],
    ) -> ActionResult:
        """Phase 2: under a row lock on the keyed apply row, append unless the marker is
        already in the file, then record `executed`. Recovery runs exactly this."""
        memory = self._memory
        if memory is None:  # `_precheck` refused already; kept for the type
            return _refused("memory_not_configured")
        prefix = memory_prefix(key)
        async with self._maker() as session:
            # Lock order everywhere (see the top of this module): proposal, then apply row.
            proposal = await session.get(ActionProposal, proposal_id, with_for_update=True)
            row = await session.scalar(
                select(ActionExecution)
                .where(ActionExecution.idempotency_key == key, ActionExecution.action == "apply")
                .with_for_update()
            )
            if row is None or proposal is None:
                raise RuntimeError("remember_row_missing")  # code only
            if row.status == "pending" and not _is_live(proposal):
                # The proposal moved on (expired, replaced) since phase 1: never append now;
                # resolve the row from the file as recovery does.
                try:
                    outcome = await self._settle_pending(session, proposal, row, key, now)
                except OSError:
                    return ActionResult("failed", "memory_io")
                await mark_committing()
                await session.commit()
                return ActionResult("executed") if outcome == "executed" else _refused("expired")
            if row.status != "pending":
                # A concurrent precheck or reconcile already closed the row: never append and
                # never flip the proposal; answer with the row's settled outcome.
                if row.status in ("executed", "undone"):
                    return ActionResult("executed")
                if row.error_code == "expired":
                    return _refused("expired")
                return ActionResult("failed", row.error_code)
            failure = await self._append_once(memory, line, prefix)
            if failure is not None:
                return await self._fail_remember(session, proposal, row, failure, mark_committing)
            await self._hit("after_memory_write")
            await self._hit("before_final_commit")
            row.status = "executed"
            row.after = {"prefix": prefix}
            row.inverse = {"op": "remove_memory_line", "prefix": prefix}
            row.error_code = None
            row.finished_at = now
            proposal.status, proposal.error_code = "executed", None
            await mark_committing()
            await session.commit()  # releases the row lock
            return ActionResult("executed")

    @staticmethod
    async def _append_once(memory: MemoryWriter, line: str, prefix: str) -> str | None:
        """None when the line is in the file (now or already); else a failure code. File I/O
        (with its fsync) runs off the event loop."""
        try:
            if not await asyncio.to_thread(memory.has_marker, prefix):
                await asyncio.to_thread(memory.append_line, line, prefix)
        except MemoryFullError:
            return "memory_full"
        except ValueError:
            return "memory_line_invalid"
        except OSError:
            return "memory_io"
        return None

    @staticmethod
    async def _fail_remember(
        session: AsyncSession,
        proposal: ActionProposal,
        row: ActionExecution,
        code: str,
        mark_committing: Callable[[], Awaitable[None]],
    ) -> ActionResult:
        proposal.status, proposal.error_code = "failed", code
        if code not in TRANSIENT_CODES:  # terminal; a transient failure keeps the pending row
            row.status, row.error_code = "failed", code
        await mark_committing()
        await session.commit()
        return ActionResult("failed", code)

    async def _precheck(
        self,
        session: AsyncSession,
        proposal: ActionProposal,
        key: str,
        now: datetime,
        commit: Callable[[], Awaitable[None]],
    ) -> ActionResult | None:
        """A result when there is nothing to apply; None to go on. Commits what it changes."""
        status = proposal.status
        if status == "executed":
            return ActionResult("executed")  # a repeat is a no-op
        retryable = _is_live(proposal)
        if (
            proposal.kind == "remember"
            and self._memory is not None
            and (retryable or status == "expired")
        ):
            # A crash or lost commit may have left the line in the file. Settle that first,
            # whatever the status: a line that is in effect is finished (undoable), even after
            # expiry or replacement; otherwise the `pending` row is closed as `expired`.
            pending = await self._lock_pending(session, key)
            if pending is not None:
                try:
                    outcome = await self._settle_pending(session, proposal, pending, key, now)
                except OSError:
                    if status == "expired":
                        return _refused("expired")
                    proposal.status, proposal.error_code = "failed", "memory_io"
                    await commit()
                    return ActionResult("failed", "memory_io")
                if outcome == "executed":
                    await commit()
                    return ActionResult("executed")
                if outcome == "expired":
                    await commit()
                    return _refused("expired")
        if status == "expired":
            return _refused("expired")
        if not retryable:
            return _refused("not_retryable")
        if proposal.kind == "remember" and self._memory is None:
            return _refused("memory_not_configured")
        applied = await session.scalar(
            select(ActionExecution.id).where(
                ActionExecution.idempotency_key == key, ActionExecution.status == "executed"
            )
        )
        if applied is not None:  # a lost response: the work is done, only the status is stale
            proposal.status, proposal.error_code = "executed", None
            await commit()
            return ActionResult("executed")
        if await self._past_use(session, proposal, now):
            proposal.status = "expired"
            await commit()
            return _refused("expired")
        return None

    @staticmethod
    async def _lock_pending(session: AsyncSession, key: str) -> ActionExecution | None:
        return await session.scalar(
            select(ActionExecution)
            .where(
                ActionExecution.idempotency_key == key,
                ActionExecution.action == "apply",
                ActionExecution.status == "pending",
            )
            .with_for_update()
        )

    @staticmethod
    async def _past_use(session: AsyncSession, proposal: ActionProposal, now: datetime) -> bool:
        """Expired by time, or its run no longer owns a published briefing."""
        still_published = await session.scalar(
            select(
                exists().where(
                    BriefingRow.run_id == proposal.run_id, BriefingRow.status == "published"
                )
            )
        )
        return proposal.expires_at <= now or not still_published

    async def _settle_pending(
        self,
        session: AsyncSession,
        proposal: ActionProposal,
        row: ActionExecution,
        key: str,
        now: datetime,
    ) -> Literal["executed", "expired", "live"]:
        """Resolve a `pending` `remember` row (both rows locked by the caller; the caller
        commits). Marker in the file: the line is in effect, so row and proposal are
        `executed`. No marker and the proposal is dead (expired, replaced, rejected, past
        use): the row is `failed`/`expired` and a live proposal becomes `expired`. Otherwise
        `live`: the caller may still apply it. Raises OSError when the file cannot be read."""
        assert self._memory is not None  # noqa: S101 - callers check
        prefix = memory_prefix(key)
        if await asyncio.to_thread(self._memory.has_marker, prefix):
            row.status, row.error_code = "executed", None
            row.after = {"prefix": prefix}
            row.inverse = {"op": "remove_memory_line", "prefix": prefix}
            row.finished_at = now
            proposal.status, proposal.error_code = "executed", None
            return "executed"
        if _is_live(proposal) and not await self._past_use(session, proposal, now):
            return "live"
        row.status, row.error_code = "failed", "expired"
        if _is_live(proposal):
            proposal.status, proposal.error_code = "expired", None
        return "expired"

    async def reconcile_pending(self) -> int:
        """Resolve every `pending` apply row left by a crash (startup and the memory page), so
        none stays `pending` for ever. Returns how many rows it settled."""
        if self._memory is None:
            return 0
        now = self._clock()
        async with self._maker() as session:
            found = (
                await session.execute(
                    select(ActionExecution.idempotency_key, ActionExecution.proposal_id).where(
                        ActionExecution.action == "apply", ActionExecution.status == "pending"
                    )
                )
            ).all()
        settled = 0
        for key, proposal_id in found:
            async with self._maker() as session:
                proposal = await session.get(ActionProposal, proposal_id, with_for_update=True)
                row = await self._lock_pending(session, key)
                if proposal is None or row is None or proposal.kind != "remember":
                    continue
                try:
                    outcome = await self._settle_pending(session, proposal, row, key, now)
                except OSError:
                    continue
                if outcome != "live":
                    await session.commit()
                    settled += 1
        return settled

    async def _recover_duplicate(self, proposal_id: uuid.UUID) -> ActionResult | None:
        async with self._maker() as session:
            proposal = await session.scalar(
                select(ActionProposal).where(ActionProposal.id == proposal_id).with_for_update()
            )
            if proposal is None:
                return None
            applied = await session.scalar(
                select(ActionExecution.id).where(
                    ActionExecution.proposal_id == proposal_id,
                    ActionExecution.action == "apply",
                    ActionExecution.status == "executed",
                )
            )
            if applied is None:
                return None
            proposal.status, proposal.error_code = "executed", None
            await session.commit()
            return ActionResult("executed")

    async def _mark(
        self, proposal_id: uuid.UUID, from_status: str | None, status: str, code: str
    ) -> None:
        """Best effort, in a fresh session. Only moves the status read at the start, so it can
        never overwrite `executed`; a failure here is swallowed."""
        if from_status is None or from_status == "executed":
            return
        try:
            async with self._maker() as session:
                await session.execute(
                    update(ActionProposal)
                    .where(ActionProposal.id == proposal_id, ActionProposal.status == from_status)
                    .values(status=status, error_code=code)
                    .execution_options(synchronize_session=False)
                )
                await session.commit()
        except DB_CONNECTION_ERRORS:
            return

    async def undo(self, proposal_id: uuid.UUID) -> ActionResult:
        now = self._clock()
        committing = False
        apply_key: str | None = None
        try:
            async with self._maker() as session:
                locked = await session.scalar(
                    select(ActionProposal.id)
                    .where(ActionProposal.id == proposal_id)
                    .with_for_update()
                )
                if locked is None:
                    return _refused("not_found")
                applied = await session.scalar(
                    select(ActionExecution)
                    .where(
                        ActionExecution.proposal_id == proposal_id,
                        ActionExecution.action == "apply",
                    )
                    .with_for_update()
                )
                if applied is None:
                    return _refused("not_executed")  # the proposal exists: it was locked above
                apply_key = applied.idempotency_key
                if applied.status == "undone":  # a repeat, or the retry of a lost response
                    if await self._undo_recorded(session, apply_key):
                        return ActionResult("executed")
                    return _refused("not_executed")
                if applied.status != "executed":
                    return _refused("not_executed")
                if applied.finished_at is None or now - applied.finished_at > UNDO_WINDOW:
                    return _refused("undo_expired")
                inverse = applied.inverse or {}
                current: dict[str, Any] | None = None
                task = None
                if inverse.get("op") == "remove_memory_line":
                    if self._memory is None:
                        return _refused("memory_not_configured")
                    try:
                        # A line that is already gone is a no-op success.
                        await asyncio.to_thread(
                            self._memory.remove_marked, str(inverse.get("prefix", ""))
                        )
                    except OSError:
                        return ActionResult("failed", "memory_io")
                    except ValueError:
                        return ActionResult("failed", "memory_line_invalid")
                if inverse.get("op") in ("delete_task", "restore_task"):
                    task = await _find_task(session, inverse.get("task_id"))
                    current = _snapshot(task) if task is not None else None
                    if task is not None and current != applied.after:
                        return _refused("changed_since")
                    if task is None and inverse["op"] == "restore_task":
                        return _refused("changed_since")
                if task is not None:
                    if inverse["op"] == "delete_task":
                        await session.delete(task)
                    else:
                        _set_fields(task, inverse.get("fields", {}))
                session.add(
                    ActionExecution(
                        proposal_id=proposal_id,
                        action="undo",
                        idempotency_key=undo_key(applied.idempotency_key),
                        status="executed",
                        target_id=applied.target_id,
                        before=current,
                        after=_snapshot(task)
                        if inverse.get("op") == "restore_task" and task
                        else None,
                        inverse=None,
                        finished_at=now,
                    )
                )
                applied.status = "undone"
                committing = True
                await session.commit()
                return ActionResult("executed")
        except IntegrityError:
            if apply_key is not None:
                try:
                    async with self._maker() as session:
                        if await self._undo_recorded(session, apply_key):
                            return ActionResult("executed")  # another request won the race
                except DB_CONNECTION_ERRORS:
                    return ActionResult("unknown", "commit_unknown")
            raise RuntimeError("undo_integrity") from None  # code only: no SQL parameters
        except DB_CONNECTION_ERRORS:
            if committing:
                return ActionResult("unknown", "commit_unknown")
            return ActionResult("failed", "db_unavailable")

    @staticmethod
    async def _undo_recorded(session: AsyncSession, apply_key: str) -> bool:
        found = await session.scalar(
            select(ActionExecution.id).where(
                ActionExecution.idempotency_key == undo_key(apply_key),
                ActionExecution.action == "undo",
                ActionExecution.status == "executed",
            )
        )
        return found is not None

"""Acceptance checks for the executor in specs/014-approvals.md."""

import asyncio
import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.features.approvals.executor import (
    ActionResult,
    Executor,
    HookPoint,
    idempotency_key,
    memory_prefix,
    undo_key,
)
from backend.app.features.approvals.repo import expire_superseded
from backend.app.features.approvals.tests.fakes import LossySessionmaker
from backend.app.features.approvals.tests.test_repo import _briefing  # noqa: PLC2701
from backend.app.features.briefing.store import SqlBriefingStore
from backend.app.features.briefing.tests.fakes import RUN_DATE
from backend.app.features.db.models import ActionExecution, ActionProposal, Task
from backend.app.features.db.models import Briefing as BriefingRow
from backend.app.features.memory.store import PREFERENCES_FILE, MemoryFile, marker
from backend.app.features.runs.repo import RunStore

Sessions = async_sessionmaker[AsyncSession]
NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
EXPIRES = datetime(2026, 12, 15, 0, 0, tzinfo=UTC)
EXECUTED = ActionResult("executed")


class Clock:
    def __init__(self, now: datetime = NOW) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


async def _seed(
    maker: Sessions,
    kind: str = "create_task",
    args: dict[str, Any] | None = None,
    *,
    status: str = "proposed",
    error_code: str | None = None,
    briefing_status: str = "published",
) -> tuple[uuid.UUID, uuid.UUID]:
    """A run with a briefing and one proposal. Returns (run id, proposal id)."""
    run_id = await RunStore(maker).create_run(RUN_DATE, "v1")
    proposal_id = uuid.uuid4()
    async with maker() as session:
        session.add(BriefingRow(run_id=run_id, briefing_date=RUN_DATE, status=briefing_status))
        session.add(
            ActionProposal(
                id=proposal_id,
                run_id=run_id,
                briefing_date=RUN_DATE,
                position=0,
                kind=kind,
                args=args if args is not None else {"title": "Book the room", "priority": 1},
                reason="Because",
                sources=["task:t1"],
                status=status,
                error_code=error_code,
                expires_at=EXPIRES,
            )
        )
        await session.commit()
    return run_id, proposal_id


async def _task(
    maker: Sessions, *, status: str = "open", title: str = "Old", **fields: Any
) -> uuid.UUID:
    task_id = uuid.uuid4()
    async with maker() as session:
        session.add(Task(id=task_id, title=title, status=status, **fields))
        await session.commit()
    return task_id


async def _count(maker: Sessions, model: type[Task] | type[ActionExecution]) -> int:
    async with maker() as session:
        return int(await session.scalar(select(func.count()).select_from(model)) or 0)


async def _proposal(maker: Sessions, proposal_id: uuid.UUID) -> ActionProposal:
    async with maker() as session:
        return (
            await session.scalars(select(ActionProposal).where(ActionProposal.id == proposal_id))
        ).one()


async def _task_row(maker: Sessions, task_id: uuid.UUID) -> Task | None:
    async with maker() as session:
        return await session.get(Task, task_id)


async def _executions(maker: Sessions, action: str) -> list[ActionExecution]:
    async with maker() as session:
        rows = await session.scalars(
            select(ActionExecution).where(ActionExecution.action == action)
        )
        return list(rows)


async def _replace(maker: Sessions, old_run_id: uuid.UUID, *, expire: bool = True) -> None:
    """Run B publishes a new briefing for the date, as `SqlBriefingStore.save` does."""
    new_run = await RunStore(maker).create_run(RUN_DATE, "v1")
    async with maker() as session:
        old = (
            await session.scalars(select(BriefingRow).where(BriefingRow.run_id == old_run_id))
        ).one()
        await session.delete(old)
        await session.flush()
        session.add(BriefingRow(run_id=new_run, briefing_date=RUN_DATE, status="published"))
        if expire:
            await expire_superseded(session, RUN_DATE, new_run)
        await session.commit()


@pytest.mark.db
async def test_approve_then_execute_creates_task_once(db_sessionmaker: Sessions) -> None:
    _, pid = await _seed(db_sessionmaker, args={"title": "Book", "notes": "n", "priority": 1})
    clock = Clock()
    assert await Executor(db_sessionmaker, clock=clock).approve(pid) == EXECUTED
    async with db_sessionmaker() as session:
        task = (await session.scalars(select(Task))).one()
    assert (task.title, task.notes, task.priority, task.status) == ("Book", "n", 1, "open")
    (apply,) = await _executions(db_sessionmaker, "apply")
    assert (apply.status, apply.target_id, apply.finished_at) == ("executed", str(task.id), NOW)
    assert apply.before is None
    assert apply.after == {
        "title": "Book",
        "notes": "n",
        "due_date": None,
        "priority": 1,
        "status": "open",
    }
    assert apply.inverse == {"op": "delete_task", "task_id": str(task.id)}
    proposal = await _proposal(db_sessionmaker, pid)
    assert (proposal.status, proposal.decided_at) == ("executed", NOW)


@pytest.mark.db
async def test_repeated_approve_is_refused_and_applies_nothing(db_sessionmaker: Sessions) -> None:
    _, pid = await _seed(db_sessionmaker)
    executor = Executor(db_sessionmaker, clock=Clock())
    assert await executor.approve(pid) == EXECUTED
    assert await executor.approve(pid) == ActionResult("refused", "not_proposed")
    assert await _count(db_sessionmaker, Task) == 1
    assert await _count(db_sessionmaker, ActionExecution) == 1


@pytest.mark.db
async def test_concurrent_approves_apply_once(db_sessionmaker: Sessions) -> None:
    _, pid = await _seed(db_sessionmaker)
    executor = Executor(db_sessionmaker, clock=Clock())
    results = await asyncio.gather(executor.approve(pid), executor.approve(pid))
    assert sorted(r.status for r in results) == ["executed", "refused"]
    assert await _count(db_sessionmaker, Task) == 1
    assert await _count(db_sessionmaker, ActionExecution) == 1


@pytest.mark.db
async def test_concurrent_executes_apply_once(db_sessionmaker: Sessions) -> None:
    _, pid = await _seed(db_sessionmaker, status="approved")
    executor = Executor(db_sessionmaker, clock=Clock())
    results = await asyncio.gather(executor.execute(pid), executor.execute(pid))
    assert all(r in (EXECUTED, ActionResult("refused", "not_retryable")) for r in results)
    assert EXECUTED in results
    assert await _count(db_sessionmaker, Task) == 1
    assert await _count(db_sessionmaker, ActionExecution) == 1
    assert (await _proposal(db_sessionmaker, pid)).status == "executed"


@pytest.mark.db
async def test_lost_response_after_commit_not_applied_twice(db_sessionmaker: Sessions) -> None:
    _, pid = await _seed(db_sessionmaker)
    lossy = LossySessionmaker(db_sessionmaker, mode="after_commit", skip=1)
    result = await Executor(lossy, clock=Clock()).approve(pid)
    assert result == ActionResult("unknown", "commit_unknown")
    assert await _count(db_sessionmaker, Task) == 1  # the commit really happened
    assert (await _proposal(db_sessionmaker, pid)).status == "executed"  # `unknown` must not win
    assert await Executor(db_sessionmaker, clock=Clock()).execute(pid) == EXECUTED
    assert await _count(db_sessionmaker, Task) == 1
    assert await _count(db_sessionmaker, ActionExecution) == 1
    assert (await _proposal(db_sessionmaker, pid)).status == "executed"


@pytest.mark.db
async def test_retry_after_lost_commit_applies_once(db_sessionmaker: Sessions) -> None:
    _, pid = await _seed(db_sessionmaker)
    lossy = LossySessionmaker(db_sessionmaker, mode="before_commit", skip=1)
    result = await Executor(lossy, clock=Clock()).approve(pid)
    assert result == ActionResult("unknown", "commit_unknown")
    proposal = await _proposal(db_sessionmaker, pid)
    assert (proposal.status, proposal.error_code) == ("unknown", "commit_unknown")
    assert await _count(db_sessionmaker, Task) == 0
    assert await Executor(db_sessionmaker, clock=Clock()).execute(pid) == EXECUTED
    assert await _count(db_sessionmaker, Task) == 1
    assert await _count(db_sessionmaker, ActionExecution) == 1


@pytest.mark.db
async def test_retry_from_approved_after_crash_executes_once(db_sessionmaker: Sessions) -> None:
    _, pid = await _seed(db_sessionmaker)

    async def crash(point: HookPoint) -> None:
        if point == "after_approve_commit":
            raise RuntimeError("crash")

    with pytest.raises(RuntimeError):
        await Executor(db_sessionmaker, clock=Clock(), hook=crash).approve(pid)
    assert (await _proposal(db_sessionmaker, pid)).status == "approved"
    assert await _count(db_sessionmaker, ActionExecution) == 0
    assert await Executor(db_sessionmaker, clock=Clock()).execute(pid) == EXECUTED
    assert await _count(db_sessionmaker, Task) == 1


@pytest.mark.db
@pytest.mark.parametrize("expire_helper", [True, False])
async def test_retry_of_approved_after_replacement_expires(
    db_sessionmaker: Sessions, expire_helper: bool
) -> None:
    run_id, pid = await _seed(db_sessionmaker, status="approved")
    await _replace(db_sessionmaker, run_id, expire=expire_helper)
    result = await Executor(db_sessionmaker, clock=Clock()).execute(pid)
    assert result == ActionResult("refused", "expired")
    assert (await _proposal(db_sessionmaker, pid)).status == "expired"
    assert await _count(db_sessionmaker, Task) == 0


@pytest.mark.db
async def test_update_applies_only_proposed_fields(db_sessionmaker: Sessions) -> None:
    task_id = await _task(
        db_sessionmaker, notes="keep", due_date=date(2026, 12, 20), priority=3, title="Old"
    )
    _, pid = await _seed(db_sessionmaker, "update_task", {"task_id": str(task_id), "title": "New"})
    assert await Executor(db_sessionmaker, clock=Clock()).approve(pid) == EXECUTED
    task = await _task_row(db_sessionmaker, task_id)
    assert task is not None
    assert (task.title, task.notes, task.due_date, task.priority) == (
        "New",
        "keep",
        date(2026, 12, 20),
        3,
    )
    (apply,) = await _executions(db_sessionmaker, "apply")
    assert apply.before is not None and apply.before["title"] == "Old"
    assert apply.after is not None and apply.after["due_date"] == "2026-12-20"
    assert apply.inverse == {
        "op": "restore_task",
        "task_id": str(task_id),
        "fields": {"title": "Old"},
    }


@pytest.mark.db
async def test_update_of_deleted_task_fails_terminal(db_sessionmaker: Sessions) -> None:
    _, pid = await _seed(
        db_sessionmaker, "update_task", {"task_id": str(uuid.uuid4()), "title": "New"}
    )
    executor = Executor(db_sessionmaker, clock=Clock())
    assert await executor.approve(pid) == ActionResult("failed", "task_not_found")
    proposal = await _proposal(db_sessionmaker, pid)
    assert (proposal.status, proposal.error_code) == ("failed", "task_not_found")
    assert await executor.execute(pid) == ActionResult("refused", "not_retryable")
    assert await _count(db_sessionmaker, Task) == 0
    assert await _count(db_sessionmaker, ActionExecution) == 0


@pytest.mark.db
async def test_complete_already_done_is_noop_executed(db_sessionmaker: Sessions) -> None:
    task_id = await _task(db_sessionmaker, status="done")
    _, pid = await _seed(db_sessionmaker, "complete_task", {"task_id": str(task_id)})
    assert await Executor(db_sessionmaker, clock=Clock()).approve(pid) == EXECUTED
    (apply,) = await _executions(db_sessionmaker, "apply")
    assert apply.inverse == {"op": "noop"}
    assert apply.before == apply.after
    task = await _task_row(db_sessionmaker, task_id)
    assert task is not None and task.status == "done"


@pytest.mark.db
async def test_approve_expired_refused(db_sessionmaker: Sessions) -> None:
    _, pid = await _seed(db_sessionmaker)
    late = Clock(EXPIRES)
    result = await Executor(db_sessionmaker, clock=late).approve(pid)
    assert result == ActionResult("refused", "expired")
    assert (await _proposal(db_sessionmaker, pid)).status == "expired"
    assert await _count(db_sessionmaker, Task) == 0


@pytest.mark.db
async def test_approve_after_replacement_refused(db_sessionmaker: Sessions) -> None:
    run_id, pid = await _seed(db_sessionmaker)
    await _replace(db_sessionmaker, run_id)
    result = await Executor(db_sessionmaker, clock=Clock()).approve(pid)
    assert result == ActionResult("refused", "expired")
    assert await _count(db_sessionmaker, Task) == 0


@pytest.mark.db
async def test_approve_held_briefing_refused(db_sessionmaker: Sessions) -> None:
    _, pid = await _seed(db_sessionmaker, briefing_status="needs_review")
    result = await Executor(db_sessionmaker, clock=Clock()).approve(pid)
    assert result == ActionResult("refused", "briefing_not_published")
    assert (await _proposal(db_sessionmaker, pid)).status == "proposed"
    assert await _count(db_sessionmaker, Task) == 0


@pytest.mark.db
async def test_approve_unknown_proposal_and_remember_without_memory(
    db_sessionmaker: Sessions,
) -> None:
    executor = Executor(db_sessionmaker, clock=Clock())
    assert await executor.approve(uuid.uuid4()) == ActionResult("refused", "not_found")
    _, pid = await _seed(db_sessionmaker, "remember", {"line": "Prefer mornings"})
    assert await executor.approve(pid) == ActionResult("refused", "memory_not_configured")
    assert (await _proposal(db_sessionmaker, pid)).status == "proposed"


@pytest.mark.db
async def test_reject_sets_rejected(db_sessionmaker: Sessions) -> None:
    _, pid = await _seed(db_sessionmaker)
    executor = Executor(db_sessionmaker, clock=Clock())
    assert await executor.reject(pid) == ActionResult("rejected")
    proposal = await _proposal(db_sessionmaker, pid)
    assert (proposal.status, proposal.decided_at) == ("rejected", NOW)
    assert await executor.reject(pid) == ActionResult("refused", "not_proposed")
    assert await executor.approve(pid) == ActionResult("refused", "not_proposed")
    assert await _count(db_sessionmaker, Task) == 0


@pytest.mark.db
async def test_failed_transient_is_retryable(db_sessionmaker: Sessions) -> None:
    _, pid = await _seed(db_sessionmaker, status="failed", error_code="db_unavailable")
    assert await Executor(db_sessionmaker, clock=Clock()).execute(pid) == EXECUTED
    proposal = await _proposal(db_sessionmaker, pid)
    assert (proposal.status, proposal.error_code) == ("executed", None)
    assert await _count(db_sessionmaker, Task) == 1
    _, other = await _seed_second(db_sessionmaker)
    assert await Executor(db_sessionmaker, clock=Clock()).execute(other) == ActionResult(
        "refused", "not_retryable"
    )


async def _seed_second(maker: Sessions) -> tuple[uuid.UUID, uuid.UUID]:
    """A `failed` proposal with a terminal code, on its own run (one briefing per date)."""
    run_id = await RunStore(maker).create_run(RUN_DATE, "v1")
    proposal_id = uuid.uuid4()
    async with maker() as session:
        session.add(
            ActionProposal(
                id=proposal_id,
                run_id=run_id,
                briefing_date=RUN_DATE,
                position=0,
                kind="create_task",
                args={"title": "Other"},
                reason="Because",
                status="failed",
                error_code="task_not_found",
                expires_at=EXPIRES,
            )
        )
        await session.commit()
    return run_id, proposal_id


async def _applied(maker: Sessions, kind: str, args: dict[str, Any], clock: Clock) -> uuid.UUID:
    _, pid = await _seed(maker, kind, args)
    assert await Executor(maker, clock=clock).approve(pid) == EXECUTED
    return pid


@pytest.mark.db
async def test_undo_create_deletes_task(db_sessionmaker: Sessions) -> None:
    clock = Clock()
    pid = await _applied(db_sessionmaker, "create_task", {"title": "Book"}, clock)
    (apply,) = await _executions(db_sessionmaker, "apply")
    assert await Executor(db_sessionmaker, clock=clock).undo(pid) == EXECUTED
    assert await _count(db_sessionmaker, Task) == 0
    (apply,) = await _executions(db_sessionmaker, "apply")
    assert apply.status == "undone"
    (undo,) = await _executions(db_sessionmaker, "undo")
    assert (undo.status, undo.idempotency_key) == ("executed", undo_key(apply.idempotency_key))
    assert (await _proposal(db_sessionmaker, pid)).status == "executed"


@pytest.mark.db
async def test_undo_update_restores_fields(db_sessionmaker: Sessions) -> None:
    clock = Clock()
    task_id = await _task(db_sessionmaker, notes="keep", priority=3, title="Old")
    args = {"task_id": str(task_id), "title": "New", "priority": 1}
    pid = await _applied(db_sessionmaker, "update_task", args, clock)
    assert await Executor(db_sessionmaker, clock=clock).undo(pid) == EXECUTED
    task = await _task_row(db_sessionmaker, task_id)
    assert task is not None
    assert (task.title, task.notes, task.priority) == ("Old", "keep", 3)


@pytest.mark.db
async def test_undo_complete_reopens(db_sessionmaker: Sessions) -> None:
    clock = Clock()
    task_id = await _task(db_sessionmaker)
    pid = await _applied(db_sessionmaker, "complete_task", {"task_id": str(task_id)}, clock)
    task = await _task_row(db_sessionmaker, task_id)
    assert task is not None and task.status == "done"
    assert await Executor(db_sessionmaker, clock=clock).undo(pid) == EXECUTED
    task = await _task_row(db_sessionmaker, task_id)
    assert task is not None and task.status == "open"


@pytest.mark.db
async def test_undo_refused_when_changed_since(db_sessionmaker: Sessions) -> None:
    clock = Clock()
    pid = await _applied(db_sessionmaker, "create_task", {"title": "Book"}, clock)
    async with db_sessionmaker() as session:
        task = (await session.scalars(select(Task))).one()
        task.title = "Edited by hand"
        await session.commit()
    result = await Executor(db_sessionmaker, clock=clock).undo(pid)
    assert result == ActionResult("refused", "changed_since")
    assert await _count(db_sessionmaker, Task) == 1
    (apply,) = await _executions(db_sessionmaker, "apply")
    assert apply.status == "executed"
    assert await _executions(db_sessionmaker, "undo") == []


@pytest.mark.db
async def test_undo_create_of_gone_task_is_noop(db_sessionmaker: Sessions) -> None:
    clock = Clock()
    pid = await _applied(db_sessionmaker, "create_task", {"title": "Book"}, clock)
    async with db_sessionmaker() as session:
        await session.delete((await session.scalars(select(Task))).one())
        await session.commit()
    assert await Executor(db_sessionmaker, clock=clock).undo(pid) == EXECUTED
    (apply,) = await _executions(db_sessionmaker, "apply")
    assert apply.status == "undone"


@pytest.mark.db
async def test_undo_after_24h_refused(db_sessionmaker: Sessions) -> None:
    clock = Clock()
    pid = await _applied(db_sessionmaker, "create_task", {"title": "Book"}, clock)
    executor = Executor(db_sessionmaker, clock=clock)
    clock.now = NOW + timedelta(hours=24, seconds=1)
    assert await executor.undo(pid) == ActionResult("refused", "undo_expired")
    assert await _count(db_sessionmaker, Task) == 1
    clock.now = NOW + timedelta(hours=24)  # the window is inclusive
    assert await executor.undo(pid) == EXECUTED


@pytest.mark.db
async def test_repeated_undo_applies_once(db_sessionmaker: Sessions) -> None:
    clock = Clock()
    pid = await _applied(db_sessionmaker, "create_task", {"title": "Book"}, clock)
    executor = Executor(db_sessionmaker, clock=clock)
    assert await executor.undo(pid) == EXECUTED
    assert await executor.undo(pid) == EXECUTED  # a repeat is a no-op success
    assert len(await _executions(db_sessionmaker, "undo")) == 1
    assert await _count(db_sessionmaker, Task) == 0
    assert await executor.undo(uuid.uuid4()) == ActionResult("refused", "not_found")


@pytest.mark.db
async def test_reject_and_undo_of_unknown_proposal_are_not_found(
    db_sessionmaker: Sessions,
) -> None:
    executor = Executor(db_sessionmaker, clock=Clock())
    assert await executor.reject(uuid.uuid4()) == ActionResult("refused", "not_found")
    assert await executor.undo(uuid.uuid4()) == ActionResult("refused", "not_found")
    _, pid = await _seed(db_sessionmaker)  # exists but was never applied
    assert await executor.undo(pid) == ActionResult("refused", "not_executed")


@pytest.mark.db
async def test_undo_lost_response_then_repeat_is_executed(db_sessionmaker: Sessions) -> None:
    clock = Clock()
    pid = await _applied(db_sessionmaker, "create_task", {"title": "Book"}, clock)
    lossy = LossySessionmaker(db_sessionmaker, mode="after_commit")
    result = await Executor(lossy, clock=clock).undo(pid)
    assert result == ActionResult("unknown", "commit_unknown")
    assert await Executor(db_sessionmaker, clock=clock).undo(pid) == EXECUTED
    assert len(await _executions(db_sessionmaker, "undo")) == 1
    assert await _count(db_sessionmaker, Task) == 0


@pytest.mark.db
async def test_connection_error_before_commit_is_failed_then_retry_executes(
    db_sessionmaker: Sessions,
) -> None:
    _, pid = await _seed(db_sessionmaker, status="approved")

    async def drop(point: HookPoint) -> None:
        if point == "before_final_commit":
            raise OperationalError("SELECT", None, ConnectionError("connection lost"))

    result = await Executor(db_sessionmaker, clock=Clock(), hook=drop).execute(pid)
    assert result == ActionResult("failed", "db_unavailable")
    proposal = await _proposal(db_sessionmaker, pid)
    assert (proposal.status, proposal.error_code) == ("failed", "db_unavailable")
    assert await _count(db_sessionmaker, Task) == 0
    assert await Executor(db_sessionmaker, clock=Clock()).execute(pid) == EXECUTED
    assert await _count(db_sessionmaker, Task) == 1


@pytest.mark.db
async def test_retry_of_unknown_after_expiry_is_refused(db_sessionmaker: Sessions) -> None:
    _, pid = await _seed(db_sessionmaker, status="unknown", error_code="commit_unknown")
    result = await Executor(db_sessionmaker, clock=Clock(EXPIRES)).execute(pid)
    assert result == ActionResult("refused", "expired")
    assert (await _proposal(db_sessionmaker, pid)).status == "expired"
    assert await _count(db_sessionmaker, Task) == 0


# Pins one path only: a connection error while undo re-reads after an `IntegrityError` must
# end `unknown/commit_unknown`. It mimics undo's internals (the apply-row shape and the order
# of `scalar`, `add` and `commit`), so an undo refactor may need to update it.
class _Dead:
    """A session whose reads and commits fail the way a dropped connection does."""

    def __init__(self, fail_commit: bool) -> None:
        self._fail_commit = fail_commit

    async def __aenter__(self) -> "_Dead":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def scalar(self, statement: Any) -> Any:
        if self._fail_commit:
            return SimpleNamespace(
                idempotency_key="k",
                status="executed",
                finished_at=NOW,
                inverse={"op": "noop"},
                target_id=None,
                after=None,
            )
        raise OperationalError("SELECT", None, ConnectionError("lost"))

    def add(self, row: object) -> None:
        return None

    async def commit(self) -> None:
        raise IntegrityError("INSERT", None, Exception("duplicate"))


async def test_undo_integrity_race_with_lost_connection_is_unknown() -> None:
    sessions = iter([_Dead(True), _Dead(False)])
    maker = cast(Sessions, lambda: next(sessions))
    result = await Executor(maker, clock=Clock()).undo(uuid.uuid4())
    assert result == ActionResult("unknown", "commit_unknown")


# --- remember: two-phase execution with locked, keyed recovery (spec 014) ---


class SpyMemory(MemoryFile):
    def __init__(self, directory: Path) -> None:
        super().__init__(directory)
        self.appends = 0

    def append_line(self, line: str, prefix: str) -> None:
        self.appends += 1
        super().append_line(line, prefix)


def _file_lines(directory: Path) -> list[str]:
    path = directory / PREFERENCES_FILE
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def _remember_args(line: str = "Prefer mornings") -> dict[str, Any]:
    return {"line": line}


async def _add_proposal(
    maker: Sessions, run_id: uuid.UUID, position: int, args: dict[str, Any]
) -> uuid.UUID:
    proposal_id = uuid.uuid4()
    async with maker() as session:
        session.add(
            ActionProposal(
                id=proposal_id,
                run_id=run_id,
                briefing_date=RUN_DATE,
                position=position,
                kind="remember",
                args=args,
                reason="Because",
                status="approved",
                expires_at=EXPIRES,
            )
        )
        await session.commit()
    return proposal_id


@pytest.mark.db
async def test_remember_appends_line_once(db_sessionmaker: Sessions, tmp_path: Path) -> None:
    _, pid = await _seed(db_sessionmaker, "remember", _remember_args())
    memory = SpyMemory(tmp_path)
    executor = Executor(db_sessionmaker, memory=memory, clock=Clock())
    assert await executor.approve(pid) == EXECUTED
    assert await executor.execute(pid) == EXECUTED  # a repeat is a no-op
    prefix = memory_prefix(idempotency_key(pid, _remember_args()))
    assert _file_lines(tmp_path) == [f"- Prefer mornings {marker(prefix)}"]
    assert memory.appends == 1
    (apply,) = await _executions(db_sessionmaker, "apply")
    assert (apply.status, apply.finished_at) == ("executed", NOW)
    assert apply.inverse == {"op": "remove_memory_line", "prefix": prefix}
    assert "mornings" not in str((apply.before, apply.after, apply.inverse, apply.target_id))
    assert (await _proposal(db_sessionmaker, pid)).status == "executed"


@pytest.mark.db
async def test_remember_recovery_checks_marker(db_sessionmaker: Sessions, tmp_path: Path) -> None:
    _, pid = await _seed(db_sessionmaker, "remember", _remember_args())
    memory = SpyMemory(tmp_path)

    async def crash(point: HookPoint) -> None:
        if point == "after_memory_write":
            raise RuntimeError("crash")

    with pytest.raises(RuntimeError):
        await Executor(db_sessionmaker, memory=memory, clock=Clock(), hook=crash).approve(pid)
    (apply,) = await _executions(db_sessionmaker, "apply")
    assert apply.status == "pending"
    prefix = memory_prefix(idempotency_key(pid, _remember_args()))
    assert memory.has_marker(prefix)
    assert await Executor(db_sessionmaker, memory=memory, clock=Clock()).execute(pid) == EXECUTED
    assert len(_file_lines(tmp_path)) == 1
    assert memory.appends == 1
    assert (await _proposal(db_sessionmaker, pid)).status == "executed"
    assert [e.status for e in await _executions(db_sessionmaker, "apply")] == ["executed"]


@pytest.mark.db
async def test_remember_final_commit_lost_recovers(
    db_sessionmaker: Sessions, tmp_path: Path
) -> None:
    _, pid = await _seed(db_sessionmaker, "remember", _remember_args())
    memory = SpyMemory(tmp_path)
    lossy = LossySessionmaker(db_sessionmaker, mode="before_commit", skip=2)
    result = await Executor(lossy, memory=memory, clock=Clock()).approve(pid)
    assert result == ActionResult("unknown", "commit_unknown")
    proposal = await _proposal(db_sessionmaker, pid)
    assert (proposal.status, proposal.error_code) == ("unknown", "commit_unknown")
    assert len(_file_lines(tmp_path)) == 1
    assert await Executor(db_sessionmaker, memory=memory, clock=Clock()).execute(pid) == EXECUTED
    assert len(_file_lines(tmp_path)) == 1
    assert memory.appends == 1


@pytest.mark.db
async def test_concurrent_remember_retries_append_once(
    db_sessionmaker: Sessions, tmp_path: Path
) -> None:
    _, pid = await _seed(db_sessionmaker, "remember", _remember_args(), status="approved")
    key = idempotency_key(pid, _remember_args())
    async with db_sessionmaker() as session:
        session.add(
            ActionExecution(proposal_id=pid, action="apply", idempotency_key=key, status="pending")
        )
        await session.commit()
    memory = SpyMemory(tmp_path)
    first = Executor(db_sessionmaker, memory=memory, clock=Clock())
    second = Executor(db_sessionmaker, memory=memory, clock=Clock())
    results = await asyncio.gather(first.execute(pid), second.execute(pid))
    assert list(results) == [EXECUTED, EXECUTED]
    assert len(_file_lines(tmp_path)) == 1
    assert memory.appends == 1
    assert [e.status for e in await _executions(db_sessionmaker, "apply")] == ["executed"]


@pytest.mark.db
async def test_concurrent_remember_first_execute_appends_once(
    db_sessionmaker: Sessions, tmp_path: Path
) -> None:
    _, pid = await _seed(db_sessionmaker, "remember", _remember_args(), status="approved")
    memory = SpyMemory(tmp_path)
    first = Executor(db_sessionmaker, memory=memory, clock=Clock())
    second = Executor(db_sessionmaker, memory=memory, clock=Clock())
    results = await asyncio.gather(first.execute(pid), second.execute(pid))
    assert list(results) == [EXECUTED, EXECUTED]
    assert len(_file_lines(tmp_path)) == 1
    assert memory.appends == 1
    assert await _count(db_sessionmaker, ActionExecution) == 1
    assert (await _proposal(db_sessionmaker, pid)).status == "executed"


@pytest.mark.db
async def test_two_different_remembers_concurrently_both_land(
    db_sessionmaker: Sessions, tmp_path: Path
) -> None:
    run_id, first_id = await _seed(
        db_sessionmaker, "remember", _remember_args("First"), status="approved"
    )
    second_id = await _add_proposal(db_sessionmaker, run_id, 1, _remember_args("Second"))
    memory = SpyMemory(tmp_path)
    executor = Executor(db_sessionmaker, memory=memory, clock=Clock())
    results = await asyncio.gather(executor.execute(first_id), executor.execute(second_id))
    assert list(results) == [EXECUTED, EXECUTED]
    lines = _file_lines(tmp_path)
    assert sorted(line.split(" <!--")[0] for line in lines) == ["- First", "- Second"]


@pytest.mark.db
async def test_remember_memory_full_is_terminal(db_sessionmaker: Sessions, tmp_path: Path) -> None:
    (tmp_path / PREFERENCES_FILE).write_text("x" * 4090 + "\n", encoding="utf-8")
    _, pid = await _seed(db_sessionmaker, "remember", _remember_args())
    executor = Executor(db_sessionmaker, memory=MemoryFile(tmp_path), clock=Clock())
    assert await executor.approve(pid) == ActionResult("failed", "memory_full")
    proposal = await _proposal(db_sessionmaker, pid)
    assert (proposal.status, proposal.error_code) == ("failed", "memory_full")
    assert await executor.execute(pid) == ActionResult("refused", "not_retryable")
    assert [(e.status, e.error_code) for e in await _executions(db_sessionmaker, "apply")] == [
        ("failed", "memory_full")
    ]
    assert len(_file_lines(tmp_path)) == 1  # untouched


@pytest.mark.db
@pytest.mark.parametrize(
    "line", ["two\nlines", "sep\u2028line", "forged <!-- k:0123456789ab -->", "bidi \u202e text"]
)
async def test_remember_invalid_line_is_terminal(
    db_sessionmaker: Sessions, tmp_path: Path, line: str
) -> None:
    _, pid = await _seed(db_sessionmaker, "remember", _remember_args(line))
    executor = Executor(db_sessionmaker, memory=MemoryFile(tmp_path), clock=Clock())
    assert await executor.approve(pid) == ActionResult("failed", "memory_line_invalid")
    assert await executor.execute(pid) == ActionResult("refused", "not_retryable")
    assert _file_lines(tmp_path) == []


@pytest.mark.db
async def test_remember_io_error_is_transient_then_retry_executes(
    db_sessionmaker: Sessions, tmp_path: Path
) -> None:
    _, pid = await _seed(db_sessionmaker, "remember", _remember_args())
    blocker = tmp_path / "blocked"
    blocker.write_text("a file, not a directory", encoding="utf-8")
    bad = Executor(db_sessionmaker, memory=MemoryFile(blocker), clock=Clock())
    assert await bad.approve(pid) == ActionResult("failed", "memory_io")
    assert [e.status for e in await _executions(db_sessionmaker, "apply")] == ["pending"]
    good = Executor(db_sessionmaker, memory=MemoryFile(tmp_path), clock=Clock())
    assert await good.execute(pid) == EXECUTED
    assert len(_file_lines(tmp_path)) == 1


async def _remembered(maker: Sessions, memory: MemoryFile, clock: Clock) -> uuid.UUID:
    _, pid = await _seed(maker, "remember", _remember_args())
    assert await Executor(maker, memory=memory, clock=clock).approve(pid) == EXECUTED
    return pid


@pytest.mark.db
async def test_undo_remember_removes_line(db_sessionmaker: Sessions, tmp_path: Path) -> None:
    memory = MemoryFile(tmp_path)
    clock = Clock()
    pid = await _remembered(db_sessionmaker, memory, clock)
    memory.append_line("Other line", "ffffffffffff")
    assert await Executor(db_sessionmaker, memory=memory, clock=clock).undo(pid) == EXECUTED
    assert [line.split(" <!--")[0] for line in _file_lines(tmp_path)] == ["- Other line"]
    (apply,) = await _executions(db_sessionmaker, "apply")
    assert apply.status == "undone"
    (undo,) = await _executions(db_sessionmaker, "undo")
    assert (undo.status, undo.idempotency_key) == ("executed", undo_key(apply.idempotency_key))


@pytest.mark.db
async def test_undo_remember_already_removed_is_noop(
    db_sessionmaker: Sessions, tmp_path: Path
) -> None:
    memory = MemoryFile(tmp_path)
    clock = Clock()
    pid = await _remembered(db_sessionmaker, memory, clock)
    (tmp_path / PREFERENCES_FILE).write_text("", encoding="utf-8")  # removed by hand
    assert await Executor(db_sessionmaker, memory=memory, clock=clock).undo(pid) == EXECUTED
    assert [e.status for e in await _executions(db_sessionmaker, "apply")] == ["undone"]
    assert [e.status for e in await _executions(db_sessionmaker, "undo")] == ["executed"]


async def _crash_after_write(
    maker: Sessions, memory: MemoryFile, pid: uuid.UUID, clock: Clock
) -> None:
    async def crash(point: HookPoint) -> None:
        if point == "after_memory_write":
            raise RuntimeError("crash")

    with pytest.raises(RuntimeError):
        await Executor(maker, memory=memory, clock=clock, hook=crash).approve(pid)
    assert [e.status for e in await _executions(maker, "apply")] == ["pending"]


@pytest.mark.db
async def test_remember_recovery_after_expiry_finishes_written_line(
    db_sessionmaker: Sessions, tmp_path: Path
) -> None:
    memory = MemoryFile(tmp_path)
    clock = Clock()
    _, pid = await _seed(db_sessionmaker, "remember", _remember_args())
    await _crash_after_write(db_sessionmaker, memory, pid, clock)
    clock.now = EXPIRES + timedelta(hours=1)
    executor = Executor(db_sessionmaker, memory=memory, clock=clock)
    assert await executor.execute(pid) == EXECUTED
    assert len(_file_lines(tmp_path)) == 1
    assert (await _proposal(db_sessionmaker, pid)).status == "executed"
    (apply,) = await _executions(db_sessionmaker, "apply")
    assert apply.status == "executed" and apply.inverse is not None
    assert await executor.undo(pid) == EXECUTED
    assert _file_lines(tmp_path) == []


@pytest.mark.db
async def test_remember_recovery_after_replacement_finishes_written_line(
    db_sessionmaker: Sessions, tmp_path: Path
) -> None:
    memory = MemoryFile(tmp_path)
    clock = Clock()
    run_id, pid = await _seed(db_sessionmaker, "remember", _remember_args())
    await _crash_after_write(db_sessionmaker, memory, pid, clock)
    await _replace(db_sessionmaker, run_id)  # with `expire_superseded`, as `save` does
    assert (await _proposal(db_sessionmaker, pid)).status == "expired"
    executor = Executor(db_sessionmaker, memory=memory, clock=clock)
    assert await executor.execute(pid) == EXECUTED
    assert len(_file_lines(tmp_path)) == 1
    assert await executor.undo(pid) == EXECUTED
    assert _file_lines(tmp_path) == []


@pytest.mark.db
async def test_remember_pending_without_marker_after_expiry_is_expired(
    db_sessionmaker: Sessions, tmp_path: Path
) -> None:
    _, pid = await _seed(db_sessionmaker, "remember", _remember_args(), status="approved")
    key = idempotency_key(pid, _remember_args())
    async with db_sessionmaker() as session:
        session.add(
            ActionExecution(proposal_id=pid, action="apply", idempotency_key=key, status="pending")
        )
        await session.commit()
    clock = Clock(EXPIRES + timedelta(hours=1))
    result = await Executor(db_sessionmaker, memory=MemoryFile(tmp_path), clock=clock).execute(pid)
    assert result == ActionResult("refused", "expired")
    assert _file_lines(tmp_path) == []
    assert (await _proposal(db_sessionmaker, pid)).status == "expired"
    (apply,) = await _executions(db_sessionmaker, "apply")
    assert (apply.status, apply.error_code) == ("failed", "expired")


@pytest.mark.db
async def test_undo_locks_proposal_before_apply_row(
    db_sessionmaker: Sessions, tmp_path: Path
) -> None:
    memory = MemoryFile(tmp_path)
    clock = Clock()
    pid = await _remembered(db_sessionmaker, memory, clock)
    async with db_sessionmaker() as holder:
        await holder.scalar(
            select(ActionProposal.id).where(ActionProposal.id == pid).with_for_update()
        )
        undoing = asyncio.create_task(
            Executor(db_sessionmaker, memory=memory, clock=clock).undo(pid)
        )
        await asyncio.sleep(0.5)
        assert not undoing.done()  # waiting on the proposal row
        assert len(_file_lines(tmp_path)) == 1  # nothing touched yet
        await holder.rollback()
    assert await asyncio.wait_for(undoing, 10) == EXECUTED
    assert _file_lines(tmp_path) == []


@pytest.mark.db
async def test_crash_then_real_replacement_then_reconcile_executes(
    db_sessionmaker: Sessions, tmp_path: Path
) -> None:
    memory = MemoryFile(tmp_path)
    clock = Clock()
    _, pid = await _seed(db_sessionmaker, "remember", _remember_args())
    await _crash_after_write(db_sessionmaker, memory, pid, clock)
    new_run = await RunStore(db_sessionmaker).create_run(RUN_DATE, "v1")
    await SqlBriefingStore(db_sessionmaker, tz="Europe/London").save(new_run, _briefing())
    assert (await _proposal(db_sessionmaker, pid)).status == "expired"
    executor = Executor(db_sessionmaker, memory=memory, clock=clock)
    assert await executor.reconcile_pending() == 1
    assert (await _proposal(db_sessionmaker, pid)).status == "executed"
    assert len(_file_lines(tmp_path)) == 1
    (apply,) = await _executions(db_sessionmaker, "apply")
    assert apply.status == "executed"
    assert await executor.reconcile_pending() == 0
    assert await executor.undo(pid) == EXECUTED


@pytest.mark.db
async def test_reconcile_pending_without_marker_expires_dead_rows(
    db_sessionmaker: Sessions, tmp_path: Path
) -> None:
    _, dead = await _seed(db_sessionmaker, "remember", _remember_args("Dead"), status="expired")
    async with db_sessionmaker() as session:
        session.add(
            ActionExecution(
                proposal_id=dead,
                action="apply",
                idempotency_key=idempotency_key(dead, _remember_args("Dead")),
                status="pending",
            )
        )
        await session.commit()
    executor = Executor(db_sessionmaker, memory=MemoryFile(tmp_path), clock=Clock())
    assert await executor.reconcile_pending() == 1
    (apply,) = await _executions(db_sessionmaker, "apply")
    assert (apply.status, apply.error_code) == ("failed", "expired")
    assert _file_lines(tmp_path) == []
    assert await Executor(db_sessionmaker, clock=Clock()).reconcile_pending() == 0  # no memory


@pytest.mark.db
async def test_reconcile_pending_leaves_live_unwritten_row_for_retry(
    db_sessionmaker: Sessions, tmp_path: Path
) -> None:
    _, pid = await _seed(db_sessionmaker, "remember", _remember_args(), status="approved")
    async with db_sessionmaker() as session:
        session.add(
            ActionExecution(
                proposal_id=pid,
                action="apply",
                idempotency_key=idempotency_key(pid, _remember_args()),
                status="pending",
            )
        )
        await session.commit()
    executor = Executor(db_sessionmaker, memory=MemoryFile(tmp_path), clock=Clock())
    assert await executor.reconcile_pending() == 0
    assert [e.status for e in await _executions(db_sessionmaker, "apply")] == ["pending"]
    assert await executor.execute(pid) == EXECUTED


@pytest.mark.db
async def test_phase_two_does_not_append_when_proposal_expired_meanwhile(
    db_sessionmaker: Sessions, tmp_path: Path
) -> None:
    _, pid = await _seed(db_sessionmaker, "remember", _remember_args())

    async def expire_now(point: HookPoint) -> None:
        if point == "after_pending_commit":
            async with db_sessionmaker() as session:
                await session.execute(
                    update(ActionProposal).where(ActionProposal.id == pid).values(status="expired")
                )
                await session.commit()

    memory = SpyMemory(tmp_path)
    executor = Executor(db_sessionmaker, memory=memory, clock=Clock(), hook=expire_now)
    assert await executor.approve(pid) == ActionResult("refused", "expired")
    assert memory.appends == 0 and _file_lines(tmp_path) == []
    (apply,) = await _executions(db_sessionmaker, "apply")
    assert (apply.status, apply.error_code) == ("failed", "expired")


@pytest.mark.db
async def test_phase_two_does_not_append_when_row_closed_meanwhile(
    db_sessionmaker: Sessions, tmp_path: Path
) -> None:
    _, pid = await _seed(db_sessionmaker, "remember", _remember_args())

    async def close_row(point: HookPoint) -> None:
        if point == "after_pending_commit":
            async with db_sessionmaker() as session:
                await session.execute(
                    update(ActionExecution)
                    .where(ActionExecution.proposal_id == pid)
                    .values(status="failed", error_code="expired")
                )
                await session.execute(
                    update(ActionProposal).where(ActionProposal.id == pid).values(status="expired")
                )
                await session.commit()

    memory = SpyMemory(tmp_path)
    executor = Executor(db_sessionmaker, memory=memory, clock=Clock(), hook=close_row)
    assert await executor.approve(pid) == ActionResult("refused", "expired")
    assert memory.appends == 0 and _file_lines(tmp_path) == []
    assert (await _proposal(db_sessionmaker, pid)).status == "expired"
    (apply,) = await _executions(db_sessionmaker, "apply")
    assert (apply.status, apply.error_code) == ("failed", "expired")


# No database: the fresh-session re-read after a duplicate-key error loses its connection.
class _RaceSession:
    """First session: an `approved` create_task whose commit hits a duplicate key."""

    def __init__(self) -> None:
        self._reads = iter(
            [
                SimpleNamespace(
                    id=uuid.uuid4(),
                    run_id=uuid.uuid4(),
                    kind="create_task",
                    args={"title": "x"},
                    status="approved",
                    error_code=None,
                    expires_at=EXPIRES,
                ),
                None,  # no executed row yet
                True,  # still published
            ]
        )

    async def __aenter__(self) -> "_RaceSession":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def scalar(self, statement: Any) -> Any:
        return next(self._reads)

    def add(self, row: object) -> None:
        return None

    async def commit(self) -> None:
        raise IntegrityError("INSERT", None, Exception("duplicate"))


class _DeadReread(_RaceSession):
    def __init__(self) -> None:
        super().__init__()

    async def scalar(self, statement: Any) -> Any:
        raise OperationalError("SELECT", None, ConnectionError("lost"))


async def test_recover_duplicate_connection_error_is_unknown() -> None:
    sessions = iter([_RaceSession(), _DeadReread()])
    maker = cast(Sessions, lambda: next(sessions))
    result = await Executor(maker, clock=Clock()).execute(uuid.uuid4())
    assert result == ActionResult("unknown", "commit_unknown")

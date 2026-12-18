"""What the confirm cards on the briefing page show (spec 014).

`reason` and args reach the template as plain strings and are autoescaped there; nothing
else carries proposal text (standing rule 2). Messages are fixed copy keyed by code.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.features.approvals.executor import TRANSIENT_CODES, UNDO_WINDOW
from backend.app.features.approvals.repo import (
    AuditEntry,
    ProposalView,
    audit_for_run,
    list_for_run,
)

KIND_LABELS = {
    "create_task": "Create task",
    "update_task": "Update task",
    "complete_task": "Complete task",
    "remember": "Remember",
}

STATUS_MESSAGES: dict[str, str] = {
    "task_not_found": "The task no longer exists; nothing was changed.",
    "db_unavailable": "The database was unavailable; nothing was changed. You can retry.",
    "commit_unknown": "The result is unknown. Retry to find out; it never applies twice.",
    "memory_io": "Memory could not be written. You can retry.",
    "memory_full": "Memory is full (4096 bytes); nothing was written.",
    "memory_line_invalid": "That line cannot be stored in memory; nothing was written.",
}


def _card(
    view: ProposalView, audit: AuditEntry | None, now: datetime, notice: str | None
) -> dict[str, Any]:
    status = view.effective_status
    apply = next((e for e in audit.executions if e.action == "apply"), None) if audit else None
    undone = status == "executed" and apply is not None and apply.status == "undone"
    can_undo = (
        status == "executed"
        and apply is not None
        and apply.status == "executed"
        and apply.finished_at is not None
        and now - apply.finished_at <= UNDO_WINDOW
    )
    retry = status in ("approved", "unknown") or (
        status == "failed" and view.error_code in TRANSIENT_CODES
    )
    stored = STATUS_MESSAGES.get(view.error_code or "") if status in ("failed", "unknown") else None
    # A notice is for the action that just failed: drop it once the card has moved on
    # (for example an Undo notice on a card that is now `undone`).
    # An uncertain-outcome notice only fits a card that can still be retried (or is failed or
    # unknown); on an executed card that offers only Undo it is stale.
    needs_retry = notice == "commit_unknown" or notice == "memory_io"
    if not (can_undo or retry or status in ("failed", "unknown")):
        notice = None
    elif needs_retry and not (retry or status in ("failed", "unknown")):
        notice = None
    return {
        "id": view.id,
        "kind": KIND_LABELS.get(view.kind, view.kind),
        "args": ", ".join(f"{key}: {value}" for key, value in sorted(view.args.items())),
        "reason": view.reason,
        "sources": view.sources,
        "status": "undone" if undone else status,
        "message": STATUS_MESSAGES[notice] if notice is not None else stored,  # the notice wins
        "can_decide": status == "proposed",
        "can_retry": retry,
        "can_undo": can_undo,
    }


async def build_cards(
    maker: async_sessionmaker[AsyncSession] | None,
    run_id: uuid.UUID,
    now: datetime,
    notice_code: str | None = None,
    notice_proposal: str | None = None,
) -> list[dict[str, Any]]:
    """The cards of a run. A result notice (from the redirect's query) applies to the one card
    whose id equals `notice_proposal`, and only when `notice_code` is a known code; anything
    else is ignored and never echoed."""
    if maker is None:
        return []
    target: uuid.UUID | None = None
    if notice_code in STATUS_MESSAGES and notice_proposal is not None:
        try:
            target = uuid.UUID(notice_proposal)
        except ValueError:
            target = None
    audit = {entry.proposal_id: entry for entry in await audit_for_run(maker, run_id)}
    return [
        _card(
            view,
            audit.get(view.id),
            now,
            notice_code if target is not None and view.id == target else None,
        )
        for view in await list_for_run(maker, run_id, now)
    ]

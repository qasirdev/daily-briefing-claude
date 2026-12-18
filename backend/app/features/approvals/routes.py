"""Approve, reject, retry and undo a proposal (specs 011, 014). Login and same-origin required.

Responses carry fixed copy only: a proposal's reason and args appear in the card on the page
and nowhere else (standing rule 2).
"""

import uuid
from typing import Annotated, Protocol

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse, Response

from backend.app.features.approvals.executor import REFUSAL_CODES, ActionResult
from backend.app.features.web.app import templates
from backend.app.features.web.auth import require_user, same_origin

router = APIRouter(dependencies=[Depends(require_user), Depends(same_origin)])

CONFLICT_MESSAGES: dict[str, str] = {
    "not_found": "That proposal no longer exists.",
    "not_proposed": "This proposal was already decided.",
    "expired": "This proposal has expired; reload the page.",
    "briefing_not_published": "This briefing is not published; its proposals cannot be approved.",
    "not_retryable": "This proposal cannot be retried.",
    "not_executed": "This proposal was not applied, so there is nothing to undo.",
    "undo_expired": "The 24 hour undo window has passed.",
    "changed_since": "The task changed since it was updated here, so it was not undone.",
    "memory_not_configured": "Memory is not set up, so this proposal cannot be applied yet.",
}
assert set(CONFLICT_MESSAGES) >= REFUSAL_CODES  # noqa: S101 - a startup guard, not validation

STATUS_MESSAGES: dict[str, str] = {
    "task_not_found": "The task no longer exists; nothing was changed.",
    "db_unavailable": "The database was unavailable; nothing was changed. You can retry.",
    "commit_unknown": "The result is unknown. Retry to find out; it never applies twice.",
    "memory_io": "Memory could not be written. You can retry.",
}


class ProposalActions(Protocol):
    async def approve(self, proposal_id: uuid.UUID) -> ActionResult: ...

    async def reject(self, proposal_id: uuid.UUID) -> ActionResult: ...

    async def execute(self, proposal_id: uuid.UUID) -> ActionResult: ...

    async def undo(self, proposal_id: uuid.UUID) -> ActionResult: ...


def get_executor(request: Request) -> ProposalActions:
    executor: ProposalActions | None = request.app.state.executor
    if executor is None:
        raise RuntimeError("App was built without a database sessionmaker")
    return executor


def _not_found(request: Request) -> Response:
    return templates.TemplateResponse(
        request, "not_found.html", {"what": "Proposal"}, status_code=404
    )


async def _respond(
    request: Request, proposal_id: str, action: str, executor: ProposalActions
) -> Response:
    try:
        target = uuid.UUID(proposal_id)
    except ValueError:
        return _not_found(request)
    result = await getattr(executor, action)(target)
    if result.status != "refused":
        return RedirectResponse(f"/#proposal-{target}", status_code=303)
    if result.code == "not_found":
        return _not_found(request)
    message = CONFLICT_MESSAGES.get(result.code or "", "This action was refused.")
    return templates.TemplateResponse(
        request, "conflict.html", {"message": message}, status_code=409
    )


@router.post("/proposals/{proposal_id}/approve")
async def approve(
    request: Request, proposal_id: str, executor: Annotated[ProposalActions, Depends(get_executor)]
) -> Response:
    return await _respond(request, proposal_id, "approve", executor)


@router.post("/proposals/{proposal_id}/reject")
async def reject(
    request: Request, proposal_id: str, executor: Annotated[ProposalActions, Depends(get_executor)]
) -> Response:
    return await _respond(request, proposal_id, "reject", executor)


@router.post("/proposals/{proposal_id}/retry")
async def retry(
    request: Request, proposal_id: str, executor: Annotated[ProposalActions, Depends(get_executor)]
) -> Response:
    return await _respond(request, proposal_id, "execute", executor)


@router.post("/proposals/{proposal_id}/undo")
async def undo(
    request: Request, proposal_id: str, executor: Annotated[ProposalActions, Depends(get_executor)]
) -> Response:
    return await _respond(request, proposal_id, "undo", executor)

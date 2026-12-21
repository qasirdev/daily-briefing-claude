"""Thumbs up or down on a briefing item (specs 011, 018). Login and same-origin required.

Responses carry fixed copy only: item text never appears in a response or a log (rule 2).
"""

import uuid
from typing import Annotated, Protocol

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response

from backend.app.features.briefing.store import BriefingView
from backend.app.features.feedback.store import Vote
from backend.app.features.web.app import templates
from backend.app.features.web.auth import require_user, same_origin
from backend.app.features.web.pages import (
    BriefingReader,
    RunReader,
    get_briefing_store,
    get_run_store,
    today_in_briefing_tz,
)

router = APIRouter(dependencies=[Depends(require_user), Depends(same_origin)])

VALUES = ("up", "down", "clear")
# Longer segments are never a real position, and int() refuses very long digit strings.
MAX_POSITION_DIGITS = 6
CHANGED_MESSAGE = "This briefing changed; reload the page."


class VoteWriter(Protocol):
    async def set_vote(self, run_id: uuid.UUID, position: int, value: Vote) -> None: ...


def get_feedback(request: Request) -> VoteWriter:
    feedback: VoteWriter | None = request.app.state.feedback
    if feedback is None:
        raise RuntimeError("App was built without a database sessionmaker")
    return feedback


def _not_found(request: Request, what: str) -> Response:
    return templates.TemplateResponse(request, "not_found.html", {"what": what}, status_code=404)


@router.post("/runs/{run_id}/items/{position}/feedback")
async def vote(
    request: Request,
    run_id: str,
    position: str,
    briefings: Annotated[BriefingReader, Depends(get_briefing_store)],
    runs: Annotated[RunReader, Depends(get_run_store)],
    feedback: Annotated[VoteWriter, Depends(get_feedback)],
    value: Annotated[str, Form()] = "",
) -> Response:
    if value not in VALUES:
        return templates.TemplateResponse(
            request, "bad_request.html", {"message": "Invalid vote."}, status_code=400
        )
    try:
        target = uuid.UUID(run_id)
    except ValueError:
        return _not_found(request, "Run")
    if await runs.get_run(target) is None:
        return _not_found(request, "Run")
    current: BriefingView | None = await briefings.latest_for(today_in_briefing_tz(request))
    if current is None or current.run_id != target or current.status != "published":
        return templates.TemplateResponse(
            request,
            "conflict.html",
            {"message": CHANGED_MESSAGE, "heading": "Review not applied"},
            status_code=409,
        )
    digits = position.isascii() and position.isdigit() and len(position) <= MAX_POSITION_DIGITS
    index = int(position) if digits else -1
    if index not in {item.position for item in current.items}:
        return _not_found(request, "Item")
    vote_value: Vote = "up" if value == "up" else "down" if value == "down" else "clear"
    await feedback.set_vote(target, index, vote_value)
    return RedirectResponse(f"/#item-{index}", status_code=303)

"""Retry one delivery from the run page (specs 011, 017). Login and same-origin required.

Only a `failed` or `unknown` row, or a claimed `pending` row no sender holds, may be retried.
It is an explicit human action, so such a row may be sent twice; the run page says so.
Responses carry fixed copy only.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from fastapi.responses import RedirectResponse, Response

from backend.app.features.delivery.service import DeliveryService
from backend.app.features.web.app import templates
from backend.app.features.web.auth import require_user, same_origin

router = APIRouter(dependencies=[Depends(require_user), Depends(same_origin)])

RETRY_CONFLICTS = {
    "not_retryable": "Only a failed, unknown or interrupted delivery can be retried.",
    "in_flight": "This delivery is being sent right now; reload the run page.",
    "replaced": "This briefing changed; it can no longer be delivered.",
    "not_configured": "This delivery channel is not configured.",
}


def get_deliveries(request: Request) -> DeliveryService:
    deliveries: DeliveryService | None = request.app.state.deliveries
    if deliveries is None:
        raise RuntimeError("App was built without a database sessionmaker")
    return deliveries


@router.post("/deliveries/{delivery_id}/retry")
async def retry_delivery(
    request: Request,
    delivery_id: str,
    background: BackgroundTasks,
    deliveries: Annotated[DeliveryService, Depends(get_deliveries)],
) -> Response:
    try:
        target = uuid.UUID(delivery_id)
    except ValueError:
        target = None
    start = await deliveries.start_retry(target) if target is not None else None
    if start is None or start.outcome == "not_found":
        return templates.TemplateResponse(
            request, "not_found.html", {"what": "Delivery"}, status_code=404
        )
    if start.outcome != "claimed":
        return templates.TemplateResponse(
            request,
            "conflict.html",
            {"message": RETRY_CONFLICTS[start.outcome], "heading": "Retry not applied"},
            status_code=409,
        )
    background.add_task(deliveries.finish_retry, start)
    return RedirectResponse(f"/runs/{start.run_id}#deliveries", status_code=303)

"""Briefing page (`/`) and run page (`/runs/{id}`). Both require login (rule 1)."""

import uuid
from datetime import UTC, date, datetime
from typing import Annotated, Any, Protocol
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.features.approvals.executor import TRANSIENT_CODES, UNDO_WINDOW
from backend.app.features.approvals.repo import (
    AuditEntry,
    ProposalView,
    audit_for_run,
    list_for_run,
)
from backend.app.features.approvals.routes import STATUS_MESSAGES
from backend.app.features.briefing.store import BriefingView, ReviewAction, ReviewOutcome
from backend.app.features.runs.repo import RunView
from backend.app.features.web.app import templates
from backend.app.features.web.auth import require_user, same_origin

router = APIRouter(dependencies=[Depends(require_user)])


class BriefingReader(Protocol):
    async def latest_for(self, day: date) -> BriefingView | None: ...

    async def latest(self) -> BriefingView | None: ...

    async def review(
        self, briefing_id: uuid.UUID, run_id: uuid.UUID, action: ReviewAction, today: date
    ) -> ReviewOutcome: ...


class RunReader(Protocol):
    async def get_run(self, run_id: uuid.UUID) -> RunView | None: ...


def get_briefing_store(request: Request) -> BriefingReader:
    store: BriefingReader | None = request.app.state.briefing_store
    if store is None:
        raise RuntimeError("App was built without a database sessionmaker")
    return store


def get_run_store(request: Request) -> RunReader:
    store: RunReader | None = request.app.state.run_store
    if store is None:
        raise RuntimeError("App was built without a database sessionmaker")
    return store


CONFLICT_MESSAGES = {
    "already_reviewed": "This briefing was already reviewed.",
    "replaced": "This briefing changed; reload the page.",
    "expired": "This briefing is from an earlier day; it can no longer be reviewed.",
}


def utc_now() -> datetime:
    return datetime.now(UTC)


def today_in_briefing_tz(request: Request) -> date:
    """Today's date in BRIEFING_TZ; `utc_now` is the one clock tests may replace."""
    return utc_now().astimezone(ZoneInfo(request.app.state.briefing_tz)).date()


KIND_LABELS = {
    "create_task": "Create task",
    "update_task": "Update task",
    "complete_task": "Complete task",
    "remember": "Remember",
}


def _card(view: ProposalView, audit: AuditEntry | None, now: datetime) -> dict[str, Any]:
    """What one confirm card shows. `args` and `reason` reach the template as plain strings
    and are autoescaped there; nothing else leaves this page (standing rule 2)."""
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
    return {
        "id": view.id,
        "kind": KIND_LABELS.get(view.kind, view.kind),
        "args": ", ".join(f"{key}: {value}" for key, value in sorted(view.args.items())),
        "reason": view.reason,
        "sources": view.sources,
        "status": "undone" if undone else status,
        "message": STATUS_MESSAGES.get(view.error_code or "")
        if status in ("failed", "unknown")
        else None,
        "can_decide": status == "proposed",
        "can_retry": retry,
        "can_undo": can_undo,
    }


async def _cards(
    maker: async_sessionmaker[AsyncSession] | None, run_id: uuid.UUID
) -> list[dict[str, Any]]:
    if maker is None:
        return []
    now = utc_now()
    audit = {entry.proposal_id: entry for entry in await audit_for_run(maker, run_id)}
    return [_card(view, audit.get(view.id), now) for view in await list_for_run(maker, run_id, now)]


def _held_codes(run: RunView | None) -> list[str]:
    """Reason codes from the run's latest `decide` step (codes only, never model text)."""
    if run is None:
        return []
    decides = [step for step in run.steps if step.name == "decide"]
    if not decides:
        return []
    return [code for code in str(decides[-1].detail.get("codes", "")).split(",") if code]


@router.get("/", response_class=HTMLResponse)
async def briefing_page(
    request: Request,
    store: Annotated[BriefingReader, Depends(get_briefing_store)],
    runs: Annotated[RunReader, Depends(get_run_store)],
) -> Response:
    today = today_in_briefing_tz(request)
    view = await store.latest_for(today)
    older = False
    if view is None:
        view = await store.latest()
        older = view is not None
    codes = (
        _held_codes(await runs.get_run(view.run_id))
        if view and view.status == "needs_review"
        else []
    )
    cards = (
        await _cards(request.app.state.sessionmaker, view.run_id)
        if view and not older and view.status == "published"
        else []
    )
    return templates.TemplateResponse(
        request, "briefing.html", {"view": view, "older": older, "codes": codes, "cards": cards}
    )


@router.post("/briefings/{briefing_id}/review", dependencies=[Depends(same_origin)])
async def review_briefing(
    request: Request,
    briefing_id: str,
    run_id: Annotated[str, Form()],
    action: Annotated[str, Form()],
    store: Annotated[BriefingReader, Depends(get_briefing_store)],
) -> Response:
    try:
        target = uuid.UUID(briefing_id)
    except ValueError:
        return templates.TemplateResponse(
            request, "not_found.html", {"what": "Briefing"}, status_code=404
        )
    try:
        run_uuid = uuid.UUID(run_id)
    except ValueError:
        return Response("Invalid review request", status_code=422)
    if action not in ("publish", "discard"):
        return Response("Invalid review request", status_code=422)
    review_action: ReviewAction = "publish" if action == "publish" else "discard"
    outcome = await store.review(target, run_uuid, review_action, today_in_briefing_tz(request))
    if outcome == "changed":
        return RedirectResponse("/", status_code=303)
    if outcome == "not_found":
        return templates.TemplateResponse(
            request, "not_found.html", {"what": "Briefing"}, status_code=404
        )
    message = CONFLICT_MESSAGES[outcome]
    return templates.TemplateResponse(
        request, "conflict.html", {"message": message}, status_code=409
    )


@router.get("/runs/{run_id}", response_class=HTMLResponse)
async def run_page(
    request: Request, run_id: str, store: Annotated[RunReader, Depends(get_run_store)]
) -> Response:
    try:
        run = await store.get_run(uuid.UUID(run_id))
    except ValueError:
        run = None
    if run is None:
        return templates.TemplateResponse(
            request, "not_found.html", {"what": "Run"}, status_code=404
        )
    steps = [
        {
            "name": step.name,
            "status": step.status,
            "ms": int((step.finished_at - step.started_at).total_seconds() * 1000),
            # Step detail holds codes and counts only (rule 2).
            "detail": " ".join(f"{key}={value}" for key, value in sorted(step.detail.items())),
        }
        for step in run.steps
    ]
    # A failed run stopped at its final step when that step did not finish `ok`; earlier
    # non-ok steps were followed by a resume and are not where it stopped.
    stopped_at = None
    if run.status == "failed" and run.steps and run.steps[-1].status != "ok":
        stopped_at = run.steps[-1].name
    maker: async_sessionmaker[AsyncSession] | None = request.app.state.sessionmaker
    audit = await audit_for_run(maker, run.id) if maker is not None else []
    return templates.TemplateResponse(
        request,
        "run.html",
        {"run": run, "steps": steps, "stopped_at": stopped_at, "audit": audit},
    )

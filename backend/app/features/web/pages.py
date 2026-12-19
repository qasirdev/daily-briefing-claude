"""Briefing page (`/`) and run page (`/runs/{id}`). Both require login (rule 1)."""

import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime
from typing import Annotated, Protocol
from zoneinfo import ZoneInfo

from fastapi import APIRouter, BackgroundTasks, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.features.approvals.cards import build_cards
from backend.app.features.approvals.repo import audit_for_run
from backend.app.features.briefing.store import BriefingView, ReviewAction, ReviewOutcome
from backend.app.features.db.session import DB_CONNECTION_ERRORS
from backend.app.features.delivery.render import Kind
from backend.app.features.delivery.store import DeliveryView
from backend.app.features.runs.repo import RunSummary, RunView
from backend.app.features.web.app import templates
from backend.app.features.web.auth import require_user, same_origin

router = APIRouter(dependencies=[Depends(require_user)])
PAGE_SIZE = 20


class BriefingReader(Protocol):
    async def latest_for(self, day: date) -> BriefingView | None: ...

    async def latest(self) -> BriefingView | None: ...

    async def review(
        self, briefing_id: uuid.UUID, run_id: uuid.UUID, action: ReviewAction, today: date
    ) -> ReviewOutcome: ...


class RunReader(Protocol):
    async def get_run(self, run_id: uuid.UUID) -> RunView | None: ...

    async def list_runs(
        self, before: datetime | None, *, before_id: uuid.UUID | None = None, limit: int = 20
    ) -> list[RunSummary]: ...


class FeedbackReader(Protocol):
    async def votes_for_run(self, run_id: uuid.UUID) -> dict[int, str]: ...

    async def counts_for_runs(
        self, run_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, tuple[int, int]]: ...


class DeliveryReader(Protocol):
    @property
    def enabled(self) -> bool: ...

    async def deliver(self, run_id: uuid.UUID, kind: Kind) -> object: ...

    async def reconcile_orphans(self) -> int: ...

    async def for_run(self, run_id: uuid.UUID) -> list[DeliveryView]: ...

    async def summaries(self, run_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, str]: ...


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


def _feedback(request: Request) -> FeedbackReader | None:
    # Pages degrade to zero counts without a database (tests build the app without one);
    # the vote route is a write and raises instead (feedback.routes.get_feedback).
    reader: FeedbackReader | None = request.app.state.feedback
    return reader


def _deliveries(request: Request) -> DeliveryReader | None:
    # Like feedback: pages show no deliveries without a database.
    reader: DeliveryReader | None = request.app.state.deliveries
    return reader


REVIEW_CONFLICT_MESSAGES = {
    "already_reviewed": "This briefing was already reviewed.",
    "replaced": "This briefing changed; reload the page.",
    "expired": "This briefing is from an earlier day; it can no longer be reviewed.",
}


def utc_now() -> datetime:
    return datetime.now(UTC)


def today_in_briefing_tz(request: Request) -> date:
    """Today's date in BRIEFING_TZ; `utc_now` is the one clock tests may replace."""
    return utc_now().astimezone(ZoneInfo(request.app.state.briefing_tz)).date()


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
    notice: str | None = None,
    proposal: str | None = None,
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
        await build_cards(request.app.state.sessionmaker, view.run_id, utc_now(), notice, proposal)
        if view and not older and view.status == "published"
        else []
    )
    can_vote = view is not None and not older and view.status == "published"
    feedback = _feedback(request)
    votes = (
        await feedback.votes_for_run(view.run_id)
        if view is not None and can_vote and feedback is not None
        else {}
    )
    return templates.TemplateResponse(
        request,
        "briefing.html",
        {
            "view": view,
            "older": older,
            "codes": codes,
            "cards": cards,
            "can_vote": can_vote,
            "votes": votes,
        },
    )


@router.post("/briefings/{briefing_id}/review", dependencies=[Depends(same_origin)])
async def review_briefing(
    request: Request,
    briefing_id: str,
    run_id: Annotated[str, Form()],
    action: Annotated[str, Form()],
    store: Annotated[BriefingReader, Depends(get_briefing_store)],
    background: BackgroundTasks,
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
        deliveries = _deliveries(request)
        if review_action == "publish" and deliveries is not None and deliveries.enabled:
            # After the response: delivery never blocks or changes the redirect (it never
            # raises), and a failed delivery never changes the briefing.
            background.add_task(deliveries.deliver, run_uuid, "briefing")
        return RedirectResponse("/", status_code=303)
    if outcome == "not_found":
        return templates.TemplateResponse(
            request, "not_found.html", {"what": "Briefing"}, status_code=404
        )
    message = REVIEW_CONFLICT_MESSAGES[outcome]
    return templates.TemplateResponse(
        request,
        "conflict.html",
        {"message": message, "heading": "Review not applied"},
        status_code=409,
    )


def _duration(run: RunSummary) -> str:
    if run.finished_at is None:
        return "running" if run.status == "in_progress" else "unknown"
    seconds = max(0, int((run.finished_at - run.started_at).total_seconds()))
    minutes, seconds = divmod(seconds, 60)
    return f"{minutes}m {seconds}s" if minutes else f"{seconds}s"


@router.get("/runs", response_class=HTMLResponse)
async def runs_page(
    request: Request,
    store: Annotated[RunReader, Depends(get_run_store)],
    before: str | None = None,
    before_id: str | None = None,
) -> Response:
    def bad_cursor() -> Response:
        return templates.TemplateResponse(
            request, "bad_request.html", {"message": "Invalid page cursor."}, status_code=400
        )

    cursor: datetime | None = None
    cursor_id: uuid.UUID | None = None
    if before is not None:
        try:
            cursor = datetime.fromisoformat(before)
            if cursor.tzinfo is None:
                cursor = cursor.replace(tzinfo=UTC)
            cursor = cursor.astimezone(UTC)  # can overflow near the datetime limits
            cursor_id = uuid.UUID(before_id) if before_id is not None else None
        except (ValueError, OverflowError):
            return bad_cursor()
    elif before_id is not None:
        return bad_cursor()
    fetched = await store.list_runs(cursor, before_id=cursor_id, limit=PAGE_SIZE + 1)
    rows = fetched[:PAGE_SIZE]
    older = (
        {"before": rows[-1].started_at.isoformat(), "before_id": str(rows[-1].id)}
        if len(fetched) > PAGE_SIZE
        else None
    )
    feedback = _feedback(request)
    counts = await feedback.counts_for_runs([row.id for row in rows]) if feedback else {}
    deliveries = _deliveries(request)
    delivered = await deliveries.summaries([row.id for row in rows]) if deliveries else {}
    runs = [
        {
            "summary": row,
            "duration": _duration(row),
            "votes": counts.get(row.id, (0, 0)),
            "delivery": delivered.get(row.id, "none"),
        }
        for row in rows
    ]
    return templates.TemplateResponse(
        request,
        "runs.html",
        {"runs": runs, "older": older, "paged": before is not None},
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
    feedback = _feedback(request)
    votes = await feedback.votes_for_run(run.id) if feedback is not None else {}
    counts = (
        sum(1 for v in votes.values() if v == "up"),
        sum(1 for v in votes.values() if v == "down"),
    )
    deliveries = _deliveries(request)
    sent: list[DeliveryView] = []
    if deliveries is not None:
        try:  # like /memory: a crashed sender's row shows `unknown` with Retry, not `pending`
            await deliveries.reconcile_orphans()
        except DB_CONNECTION_ERRORS:
            pass  # the listing below reports the outage if the database is really down
        sent = await deliveries.for_run(run.id)
    return templates.TemplateResponse(
        request,
        "run.html",
        {
            "run": run,
            "steps": steps,
            "stopped_at": stopped_at,
            "audit": audit,
            "votes": sorted(votes.items()),
            "vote_counts": counts,
            "deliveries": sent,
        },
    )

"""Briefing page (`/`) and run page (`/runs/{id}`). Both require login (rule 1)."""

import uuid
from datetime import date, datetime
from typing import Annotated, Protocol
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response

from backend.app.features.briefing.store import BriefingView
from backend.app.features.runs.repo import RunView
from backend.app.features.web.app import templates
from backend.app.features.web.auth import require_user

router = APIRouter(dependencies=[Depends(require_user)])


class BriefingReader(Protocol):
    async def latest_for(self, day: date) -> BriefingView | None: ...

    async def latest(self) -> BriefingView | None: ...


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


@router.get("/", response_class=HTMLResponse)
async def briefing_page(
    request: Request, store: Annotated[BriefingReader, Depends(get_briefing_store)]
) -> Response:
    today = datetime.now(ZoneInfo(request.app.state.briefing_tz)).date()
    view = await store.latest_for(today)
    older = False
    if view is not None and view.status == "discarded":
        view = None  # a discarded briefing is not shown; fall back to the latest published
    if view is None:
        view = await store.latest()
        older = view is not None
    return templates.TemplateResponse(request, "briefing.html", {"view": view, "older": older})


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
    return templates.TemplateResponse(
        request, "run.html", {"run": run, "steps": steps, "stopped_at": stopped_at}
    )

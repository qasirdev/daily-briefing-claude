"""Tasks JSON API and HTML page. Every route requires login (rule 1)."""

import uuid
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.features.tasks import repo
from backend.app.features.tasks.schemas import TaskIn, TaskOut, TaskUpdate
from backend.app.features.web.app import get_session, templates
from backend.app.features.web.auth import require_user, same_origin

router = APIRouter(dependencies=[Depends(require_user)])
write = [Depends(same_origin)]
Session = Annotated[AsyncSession, Depends(get_session)]
NOT_FOUND = HTTPException(status_code=404, detail="Task not found")


@router.get("/api/tasks")
async def api_list(session: Session) -> list[TaskOut]:
    return await repo.list_tasks(session)


@router.post("/api/tasks", status_code=201, dependencies=write)
async def api_create(data: TaskIn, session: Session) -> TaskOut:
    return await repo.create_task(session, data)


@router.patch("/api/tasks/{task_id}", dependencies=write)
async def api_update(task_id: uuid.UUID, data: TaskUpdate, session: Session) -> TaskOut:
    task = await repo.update_task(session, task_id, TaskIn.model_validate(data.model_dump()))
    if task is not None and data.status is not None:
        task = await repo.set_status(session, task_id, data.status)
    if task is None:
        raise NOT_FOUND
    return task


@router.delete("/api/tasks/{task_id}", status_code=204, dependencies=write)
async def api_delete(task_id: uuid.UUID, session: Session) -> Response:
    if not await repo.delete_task(session, task_id):
        raise NOT_FOUND
    return Response(status_code=204)


async def _page(request: Request, session: AsyncSession, error: str | None = None) -> Response:
    tasks = await repo.list_tasks(session)
    return templates.TemplateResponse(
        request,
        "tasks.html",
        {"tasks": tasks, "error": error},
        status_code=422 if error else 200,
    )


@router.get("/tasks", response_class=HTMLResponse)
async def page(request: Request, session: Session) -> Response:
    return await _page(request, session)


@router.post("/tasks", dependencies=write)
async def page_add(
    request: Request,
    session: Session,
    title: Annotated[str, Form()],
    notes: Annotated[str, Form()] = "",
    due_date: Annotated[str, Form()] = "",
    priority: Annotated[int, Form()] = 2,
) -> Response:
    try:
        data = TaskIn(
            title=title,
            notes=notes.strip() or None,
            due_date=date.fromisoformat(due_date) if due_date else None,
            priority=priority,
        )
    except (ValidationError, ValueError):
        return await _page(request, session, "Check the task fields")
    await repo.create_task(session, data)
    return RedirectResponse("/tasks", status_code=303)


@router.post("/tasks/{task_id}/done", dependencies=write)
async def page_done(task_id: uuid.UUID, session: Session) -> Response:
    if await repo.set_status(session, task_id, "done") is None:
        raise NOT_FOUND
    return RedirectResponse("/tasks", status_code=303)


@router.post("/tasks/{task_id}/delete", dependencies=write)
async def page_delete(task_id: uuid.UUID, session: Session) -> Response:
    if not await repo.delete_task(session, task_id):
        raise NOT_FOUND
    return RedirectResponse("/tasks", status_code=303)

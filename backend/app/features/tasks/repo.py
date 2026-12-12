"""Task persistence. Functions commit; nothing here logs task text (rule 2)."""

import uuid

from sqlalchemy import case, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.features.db.models import Task
from backend.app.features.tasks.schemas import Status, TaskIn, TaskOut


async def list_tasks(session: AsyncSession, status: str | None = None) -> list[TaskOut]:
    query = select(Task)
    if status is not None:
        query = query.where(Task.status == status)
    query = query.order_by(
        case((Task.status == "open", 0), else_=1),
        Task.due_date.asc().nulls_last(),
        Task.priority.asc(),
        Task.created_at.asc(),
    )
    rows = (await session.scalars(query)).all()
    return [TaskOut.model_validate(row) for row in rows]


async def list_open_tasks(session: AsyncSession) -> list[TaskOut]:
    return await list_tasks(session, "open")


async def create_task(session: AsyncSession, data: TaskIn) -> TaskOut:
    task = Task(**data.model_dump())
    session.add(task)
    await session.commit()
    return TaskOut.model_validate(task)


async def update_task(
    session: AsyncSession, task_id: uuid.UUID, data: TaskIn, status: Status | None = None
) -> TaskOut | None:
    """Replace the editable fields; set `status` too when given, in one commit."""
    task = await session.get(Task, task_id)
    if task is None:
        return None
    for field, value in data.model_dump().items():
        setattr(task, field, value)
    if status is not None:
        task.status = status
    await session.commit()
    return TaskOut.model_validate(task)


async def set_status(session: AsyncSession, task_id: uuid.UUID, status: Status) -> TaskOut | None:
    task = await session.get(Task, task_id)
    if task is None:
        return None
    task.status = status
    await session.commit()
    return TaskOut.model_validate(task)


async def delete_task(session: AsyncSession, task_id: uuid.UUID) -> bool:
    task = await session.get(Task, task_id)
    if task is None:
        return False
    await session.delete(task)
    await session.commit()
    return True

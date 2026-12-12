"""Task request and response models."""

import uuid
from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Status = Literal["open", "done"]


class TaskIn(BaseModel):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    notes: Annotated[str, Field(max_length=2000)] | None = None
    due_date: date | None = None
    priority: Annotated[int, Field(ge=1, le=3)] = 2


class TaskUpdate(TaskIn):
    status: Status | None = None


class TaskOut(TaskIn):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    status: Status

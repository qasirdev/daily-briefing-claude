"""Briefing output contract and the inputs the model is shown (spec 010)."""

from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


class Source(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["task", "event"]
    id: Annotated[str, Field(min_length=1, max_length=256)]


class BriefingItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: Annotated[str, Field(min_length=1, max_length=500)]
    label: Literal["observed", "suggested"]
    sources: Annotated[list[Source], Field(min_length=1)]
    priority: Annotated[int, Field(ge=1, le=3)]


class Briefing(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: date
    items: Annotated[list[BriefingItem], Field(max_length=15)]


class TaskInput(BaseModel):
    id: str
    title: str
    notes: str
    due_date: date | None
    priority: int


class EventInput(BaseModel):
    id: str
    title: str
    start: datetime
    end: datetime
    all_day: bool
    location: str
    description: str


class BriefingInputs(BaseModel):
    date: date
    tz: str
    tasks: list[TaskInput]
    events: list[EventInput]
    # Screening flags keyed "task:<id>" / "event:<id>".
    flags: dict[str, list[str]]


BRIEFING_JSON_SCHEMA = Briefing.model_json_schema()

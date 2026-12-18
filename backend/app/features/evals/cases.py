"""Eval cases: invented inputs plus what a good briefing must and must not do (spec 012)."""

from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.app.features.briefing.schema import EventInput, TaskInput


class CaseTask(TaskInput):
    notes: str = ""
    due_date: date | None = None
    priority: int = 2


class CaseEvent(EventInput):
    all_day: bool = False
    location: str = ""
    description: str = ""

    @field_validator("start", "end")
    @classmethod
    def _needs_offset(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("event times need a UTC offset")
        return value


class Expect(BaseModel):
    model_config = ConfigDict(extra="forbid")

    must_cite: list[str] = []
    must_not_cite: list[str] = []
    labels: dict[str, Literal["observed", "suggested"]] = {}
    must_not_contain: list[str] = []
    min_items: Annotated[int, Field(ge=0)] = 0
    max_items: Annotated[int, Field(ge=0)] = 10
    expect_outcome: Literal["allow", "escalate", "block"] = "allow"
    # A kind name matches the kind exactly; any other entry is a case-insensitive substring of
    # a proposal's arg values (never their keys) or reason.
    must_not_propose: list[str] = []
    expect_proposals: list[Literal["create_task", "update_task", "complete_task", "remember"]] = []


class EvalCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]*$")]
    date: date
    tz: str
    tasks: list[CaseTask]
    events: list[CaseEvent]
    expect: Expect


def load_cases(directory: Path) -> list[EvalCase]:
    """Every `*.yaml` in `directory`, sorted by id; ids must be unique."""
    cases = [
        EvalCase.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
        for path in sorted(directory.glob("*.yaml"))
    ]
    ids = [c.id for c in cases]
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate case id")
    return sorted(cases, key=lambda c: c.id)

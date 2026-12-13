"""Briefing output contract and the inputs the model is shown (spec 010)."""

import re
import unicodedata
from datetime import date, datetime
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from backend.app.features.screening.screen import JOINERS, screen_text

PROPOSAL_KINDS = ("create_task", "update_task", "complete_task", "remember")
MAX_PROPOSALS = 5
REASON_MAX = 200
# Line separators beyond \n: screening keeps U+2028/U+2029 (categories Zl/Zp).
LINE_BREAKS = ("\n", "\r", "\u2028", "\u2029")
_ARGS_SCREEN_MAX = 10_000
_ISO_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
# Blank-looking characters that screening keeps (Lo/So/Mn fillers).
_BLANKS = dict.fromkeys(map(ord, "\u3164\u2800\u115f\u1160\uffa0"))


def _screen_args(value: Any) -> Any:
    # Non-strings fall through so pydantic reports the type error.
    return screen_text(value, max_len=_ARGS_SCREEN_MAX).text if isinstance(value, str) else value


def _screen_reason(value: Any) -> Any:
    return screen_text(value, max_len=REASON_MAX).text if isinstance(value, str) else value


def _single_line(value: str) -> str:
    if any(c in value for c in (*LINE_BREAKS, "\t")):
        raise ValueError("single line required")
    return value


def _not_blank(value: str) -> str:
    shown = value.translate(JOINERS).translate(_BLANKS)
    if not any(unicodedata.category(c)[0] in "LNPS" for c in shown):
        raise ValueError("blank")
    return value


def _no_marker(value: str) -> str:
    plain = value.translate(JOINERS)
    if "<!--" in plain or "-->" in plain:
        raise ValueError("comment marker not allowed")
    return value


def _iso_date(value: Any) -> Any:
    if isinstance(value, str) and not _ISO_DATE_RE.fullmatch(value):
        raise ValueError("ISO date required")
    if isinstance(value, int | float):
        raise ValueError("ISO date required")
    return value


_Stripped = StringConstraints(strip_whitespace=True)
_Text = Annotated[str, BeforeValidator(_screen_args)]
_Title = Annotated[
    str,
    BeforeValidator(_screen_args),
    _Stripped,
    Field(min_length=1, max_length=200),
    AfterValidator(_single_line),
    AfterValidator(_not_blank),
]
_Notes = Annotated[_Text, Field(max_length=2000)]
_TaskId = Annotated[_Text, Field(min_length=1, max_length=256)]
_IsoDate = Annotated[date, BeforeValidator(_iso_date)]
_Priority = Annotated[int, Field(strict=True, ge=1, le=3)]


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


class CreateTaskArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: _Title
    notes: _Notes | None = None
    due_date: _IsoDate | None = None
    priority: _Priority = 2


class UpdateTaskArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: _TaskId
    title: _Title | None = None
    notes: _Notes | None = None
    due_date: _IsoDate | None = None
    priority: _Priority | None = None

    @model_validator(mode="after")
    def _needs_a_change(self) -> "UpdateTaskArgs":
        if self.notes == "":
            self.notes = None  # empty notes is "no change", not a clear
        changes = (self.title, self.notes, self.due_date, self.priority)
        if all(c is None for c in changes):
            raise ValueError("nothing to update")
        return self


class CompleteTaskArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: _TaskId


class RememberArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    line: Annotated[_Title, AfterValidator(_no_marker)]


_Reason = Annotated[
    str, BeforeValidator(_screen_reason), _Stripped, Field(min_length=1, max_length=REASON_MAX)
]
_Sources = Annotated[list[Source], Field(min_length=1)]


class CreateTaskProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["create_task"]
    args: CreateTaskArgs
    reason: _Reason
    sources: _Sources


class UpdateTaskProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["update_task"]
    args: UpdateTaskArgs
    reason: _Reason
    sources: _Sources


class CompleteTaskProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["complete_task"]
    args: CompleteTaskArgs
    reason: _Reason
    sources: _Sources


class RememberProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["remember"]
    args: RememberArgs
    reason: _Reason
    sources: _Sources


Proposal = Annotated[
    CreateTaskProposal | UpdateTaskProposal | CompleteTaskProposal | RememberProposal,
    Field(discriminator="kind"),
]


def canonical_args(p: Proposal) -> dict[str, Any]:
    return p.args.model_dump(mode="json", exclude_none=True)


class Briefing(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: date
    items: Annotated[list[BriefingItem], Field(max_length=15)]
    proposals: Annotated[list[Proposal], Field(max_length=MAX_PROPOSALS)] = []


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

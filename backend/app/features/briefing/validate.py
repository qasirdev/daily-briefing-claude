"""Parse and check model replies before they are saved (spec 010).

Problem codes carry positions and known field names only: no reply, id or source text
(standing rules 2 and 4).
"""

import json
import re
from datetime import UTC
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import ValidationError

from backend.app.features.briefing.schema import (
    PROPOSAL_KINDS,
    Briefing,
    BriefingInputs,
    EventInput,
)

_FENCE_RE = re.compile(r"^```(?:json)?[ \t]*\n?(.*?)\n?[ \t]*```$", re.DOTALL)
# Field names of the briefing models; any other loc part came from the model's reply.
_KNOWN_LOC_NAMES = frozenset(
    {
        "date",
        "items",
        "text",
        "label",
        "sources",
        "priority",
        "kind",
        "id",
        "proposals",
        "args",
        "reason",
        "title",
        "notes",
        "due_date",
        "task_id",
        "line",
        *PROPOSAL_KINDS,
    }
)
_TIME_RE = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")


def parse_reply(text: str) -> Briefing | str:
    body = text.strip()
    fence = _FENCE_RE.match(body)
    if fence:
        body = fence.group(1).strip()
    try:
        data = json.loads(body)
    except (json.JSONDecodeError, RecursionError):
        return "invalid_json"
    try:
        return Briefing.model_validate(data)
    except ValidationError as exc:
        loc = exc.errors()[0]["loc"]
        parts = [str(p) if isinstance(p, int) or p in _KNOWN_LOC_NAMES else "?" for p in loc]
        return "schema:" + (".".join(parts) or "root")


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ValueError("invalid timezone") from None


def _local_times(event: EventInput, tz: ZoneInfo) -> set[str]:
    # A naive datetime is taken as UTC, never as system time.
    return {
        (m if m.tzinfo else m.replace(tzinfo=UTC)).astimezone(tz).strftime("%H:%M")
        for m in (event.start, event.end)
    }


def validate_briefing(b: Briefing, inputs: BriefingInputs) -> list[str]:
    problems: list[str] = []
    if b.date != inputs.date:
        problems.append("wrong_date")
    task_ids = {t.id for t in inputs.tasks}
    events = {e.id: e for e in inputs.events}
    tz = _zone(inputs.tz)
    seen: set[str] = set()
    for pos, item in enumerate(b.items):
        for src in item.sources:
            known = src.id in (task_ids if src.kind == "task" else events)
            if not known:
                problems.append(f"unknown_source:{src.kind}:{pos}")
        key = item.text.casefold()
        if key in seen:
            problems.append(f"duplicate_item:{pos}")
        seen.add(key)
        if item.label != "observed" or len(item.sources) != 1:
            continue
        src = item.sources[0]
        event = events.get(src.id) if src.kind == "event" else None
        if event is None or event.all_day:
            continue
        allowed = _local_times(event, tz)
        for hour, minute in _TIME_RE.findall(item.text):
            if f"{int(hour):02d}:{minute}" not in allowed:
                problems.append(f"time_mismatch:{pos}")
                break
    for pos, proposal in enumerate(b.proposals):
        if any(s.id not in (task_ids if s.kind == "task" else events) for s in proposal.sources):
            problems.append(f"proposal_unknown_source:{pos}")
        if (
            proposal.kind in ("update_task", "complete_task")
            and proposal.args.task_id not in task_ids
        ):
            problems.append(f"proposal_unknown_task:{pos}")
    return problems

"""Parse and check model replies before they are saved (spec 010).

Problem codes carry ids and positions only, never reply or source text (standing rule 2).
"""

import json
import re
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from backend.app.features.briefing.schema import Briefing, BriefingInputs, EventInput

_FENCE_RE = re.compile(r"^```(?:json)?[ \t]*\n?(.*?)\n?[ \t]*```$", re.DOTALL)
_TIME_RE = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")


def parse_reply(text: str) -> Briefing | str:
    body = text.strip()
    fence = _FENCE_RE.match(body)
    if fence:
        body = fence.group(1).strip()
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        return "invalid_json"
    try:
        return Briefing.model_validate(data)
    except ValidationError as exc:
        return "schema:" + ".".join(str(p) for p in exc.errors()[0]["loc"])


def _local_times(event: EventInput, tz: ZoneInfo) -> set[str]:
    return {moment.astimezone(tz).strftime("%H:%M") for moment in (event.start, event.end)}


def validate_briefing(b: Briefing, inputs: BriefingInputs) -> list[str]:
    problems: list[str] = []
    if b.date != inputs.date:
        problems.append("wrong_date")
    task_ids = {t.id for t in inputs.tasks}
    events = {e.id: e for e in inputs.events}
    tz = ZoneInfo(inputs.tz)
    seen: set[str] = set()
    for pos, item in enumerate(b.items):
        for src in item.sources:
            known = src.id in (task_ids if src.kind == "task" else events)
            if not known:
                problems.append(f"unknown_source:{src.kind}:{src.id}")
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
    return problems

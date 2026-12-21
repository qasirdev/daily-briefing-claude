"""Local feedback export (spec 018): real text for the human, codes only for the eval skill.

`<day>.jsonl` holds item text and is for the human only. `<day>.shape.jsonl` holds codes: no
text, no ids. Both are written 0600 in a 0700 directory, never into the repo. Nothing here logs.
"""

import json
import os
import uuid
from collections.abc import Mapping
from datetime import date, datetime, time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.features.db.models import Briefing, BriefingItem, ItemFeedback, Run

DEFAULT_OUT_DIR = Path("~/.daily-briefing/feedback").expanduser()
SOURCE_KINDS = frozenset({"task", "event"})
UNKNOWN_KIND = "other"


def start_offset_min(
    source_ids: list[str], event_starts: Mapping[str, datetime], day: date, tz: str
) -> int | None:
    """Minutes from local midnight to the earliest cited event's start, or None."""
    zone = ZoneInfo(tz)
    midnight = datetime.combine(day, time.min, zone)
    starts = [event_starts[i].astimezone(zone) for i in source_ids if i in event_starts]
    if not starts:
        return None
    return int((min(starts) - midnight).total_seconds() // 60)


def shape_kinds(kinds: list[str]) -> list[str]:
    """Sorted unique source kinds for the codes-only file; anything unknown becomes a code."""
    return sorted({kind if kind in SOURCE_KINDS else UNKNOWN_KIND for kind in kinds})


def _write_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    body = "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in records)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        # Tighten an existing file's mode on the descriptor before any text is written.
        os.fchmod(fd, 0o600)
    except BaseException:
        os.close(fd)
        raise
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(body)


async def _rows(session: AsyncSession, day: date) -> list[tuple[uuid.UUID, int, str, bool]]:
    """(run id, position, vote, is-current-run) for every vote on a run of `day`."""
    current = select(Briefing.run_id).where(Briefing.briefing_date == day).scalar_subquery()
    result = await session.execute(
        select(ItemFeedback.run_id, ItemFeedback.position, ItemFeedback.value, Run.id == current)
        .join(Run, Run.id == ItemFeedback.run_id)
        .where(Run.run_date == day)
        .order_by(Run.started_at, Run.id, ItemFeedback.position)
    )
    return [(r[0], r[1], r[2], bool(r[3])) for r in result.all()]


async def export(
    maker: async_sessionmaker[AsyncSession],
    day: date,
    out_dir: Path,
    *,
    tz: str,
    event_starts: Mapping[str, datetime] | None = None,
) -> tuple[Path, Path]:
    """Write the day's votes; votes on a replaced run get null content fields."""
    starts = event_starts or {}
    text_records: list[dict[str, Any]] = []
    shape_records: list[dict[str, Any]] = []
    async with maker() as session:
        items = {
            (item.position): item
            for item in (
                await session.execute(
                    select(BriefingItem)
                    .join(Briefing, Briefing.id == BriefingItem.briefing_id)
                    .where(Briefing.briefing_date == day)
                )
            ).scalars()
        }
        for _run_id, position, vote, is_current in await _rows(session, day):
            item = items.get(position) if is_current else None
            if item is None:
                text_records.append({"label": None, "text": None, "sources": None, "vote": vote})
                shape_records.append(
                    {"label": None, "source_kinds": None, "start_offset_min": None, "vote": vote}
                )
                continue
            pairs = [key.partition(":")[::2] for key in item.sources]
            text_records.append(
                {
                    "label": item.label,
                    "text": item.text,
                    "sources": [{"kind": kind, "id": sid} for kind, sid in pairs],
                    "vote": vote,
                }
            )
            shape_records.append(
                {
                    "label": item.label,
                    "source_kinds": shape_kinds([kind for kind, _ in pairs]),
                    "start_offset_min": start_offset_min(
                        [sid for kind, sid in pairs if kind == "event"], starts, day, tz
                    ),
                    "vote": vote,
                }
            )
    # Directories that do not exist yet are all made 0700; existing ones keep their mode.
    missing = [d for d in (out_dir, *out_dir.parents) if not d.exists()]
    out_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    for created in missing:
        created.chmod(0o700)
    text_path = out_dir / f"{day.isoformat()}.jsonl"
    shape_path = out_dir / f"{day.isoformat()}.shape.jsonl"
    _write_jsonl(text_path, text_records)
    _write_jsonl(shape_path, shape_records)
    return text_path, shape_path

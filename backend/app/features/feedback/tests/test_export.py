"""Acceptance checks for the local feedback export (spec 018)."""

import json
import os
import stat
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app import cli
from backend.app.features.config.settings import Settings
from backend.app.features.db.models import Briefing, BriefingItem
from backend.app.features.feedback import export as export_module
from backend.app.features.feedback.export import (
    _write_jsonl,
    export,
    shape_kinds,
    start_offset_min,
)
from backend.app.features.feedback.store import set_vote
from backend.app.features.runs.repo import RunStore

Sessions = async_sessionmaker[AsyncSession]
DAY = date(2026, 12, 14)
MARKER = "text-marker-3f9a2"
EVENT_START = datetime(2026, 12, 14, 10, 30, tzinfo=UTC)  # 10:30 in Europe/London in December


def _read(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _items(first_text: str) -> list[BriefingItem]:
    return [
        BriefingItem(
            position=0,
            text=first_text,
            label="suggested",
            priority=1,
            sources=["event:evt-1", "task:t1"],
        ),
        BriefingItem(position=1, text="Other", label="observed", priority=2, sources=["task:t"]),
    ]


async def _briefing_with_votes(maker: Sessions, first_text: str) -> Any:
    run_id = await RunStore(maker).create_run(DAY, "briefing_v1")
    async with maker() as session:
        briefing = Briefing(run_id=run_id, briefing_date=DAY)
        briefing.items += _items(first_text)
        session.add(briefing)
        await session.commit()
    await set_vote(maker, run_id, 0, "up")
    await set_vote(maker, run_id, 1, "down")
    return run_id


def test_start_offset_is_minutes_from_local_midnight() -> None:
    starts = {"a": EVENT_START, "b": datetime(2026, 12, 14, 8, 0, tzinfo=UTC)}
    assert start_offset_min(["a", "b", "zzz"], starts, DAY, "Europe/London") == 8 * 60
    assert start_offset_min(["a"], starts, DAY, "America/New_York") == 5 * 60 + 30
    assert start_offset_min(["zzz"], starts, DAY, "Europe/London") is None
    assert start_offset_min([], starts, DAY, "Europe/London") is None


@pytest.mark.db
async def test_export_writes_text_and_shape_files(
    db_sessionmaker: Sessions, tmp_path: Path
) -> None:
    await _briefing_with_votes(db_sessionmaker, f"Prepare {MARKER}")
    out = tmp_path / "deep" / "feedback"
    text_path, shape_path = await export(
        db_sessionmaker, DAY, out, event_starts={"evt-1": EVENT_START}, tz="Europe/London"
    )
    assert text_path == out / "2026-12-14.jsonl" and shape_path == out / "2026-12-14.shape.jsonl"
    assert _read(text_path) == [
        {
            "label": "suggested",
            "text": f"Prepare {MARKER}",
            "sources": [{"kind": "event", "id": "evt-1"}, {"kind": "task", "id": "t1"}],
            "vote": "up",
        },
        {
            "label": "observed",
            "text": "Other",
            "sources": [{"kind": "task", "id": "t"}],
            "vote": "down",
        },
    ]
    assert _read(shape_path) == [
        {
            "label": "suggested",
            "source_kinds": ["event", "task"],
            "start_offset_min": 630,
            "vote": "up",
        },
        {"label": "observed", "source_kinds": ["task"], "start_offset_min": None, "vote": "down"},
    ]
    assert stat.S_IMODE(out.stat().st_mode) == 0o700
    assert stat.S_IMODE(out.parent.stat().st_mode) == 0o700  # created parents too
    assert stat.S_IMODE(text_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(shape_path.stat().st_mode) == 0o600


@pytest.mark.db
async def test_votes_on_a_replaced_run_export_with_null_content(
    db_sessionmaker: Sessions, tmp_path: Path
) -> None:
    await _briefing_with_votes(db_sessionmaker, f"Prepare {MARKER}")
    new = await RunStore(db_sessionmaker).create_run(DAY, "briefing_v1")
    async with db_sessionmaker() as session:  # a re-run takes over the date's briefing
        row = (await session.execute(select(Briefing))).scalar_one()
        row.run_id = new
        await session.commit()
    text_path, shape_path = await export(db_sessionmaker, DAY, tmp_path, tz="Europe/London")
    assert _read(text_path)[0] == {"label": None, "text": None, "sources": None, "vote": "up"}
    assert _read(shape_path)[0] == {
        "label": None,
        "source_kinds": None,
        "start_offset_min": None,
        "vote": "up",
    }
    assert MARKER not in text_path.read_text()


@pytest.mark.db
async def test_shape_file_has_no_text(db_sessionmaker: Sessions, tmp_path: Path) -> None:
    await _briefing_with_votes(db_sessionmaker, MARKER)
    text_path, shape_path = await export(db_sessionmaker, DAY, tmp_path, tz="Europe/London")
    assert MARKER in text_path.read_text()
    assert MARKER not in shape_path.read_text()
    assert set(_read(shape_path)[0]) == {"label", "source_kinds", "start_offset_min", "vote"}


@pytest.mark.db
async def test_export_refuses_a_symlink_at_the_target(
    db_sessionmaker: Sessions, tmp_path: Path
) -> None:
    await _briefing_with_votes(db_sessionmaker, MARKER)
    victim = tmp_path / "victim.txt"
    victim.write_text("keep")
    (tmp_path / "2026-12-14.jsonl").symlink_to(victim)
    with pytest.raises(OSError):
        await export(db_sessionmaker, DAY, tmp_path, tz="Europe/London")
    assert victim.read_text() == "keep"


def test_cli_export_uses_the_date_and_out_options(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: dict[str, Any] = {}
    resolved: list[Any] = []

    async def fake_export(settings: Any, day: date, out_dir: Path) -> int:
        seen.update(day=day, out=out_dir)
        return 0

    def fake_load(**kwargs: Any) -> Any:
        settings = Settings(_env_file=None)  # type: ignore[call-arg]
        resolve = kwargs["resolve"]  # refuses demo mode, then names the secrets
        resolved.append(tuple(resolve(settings)) if callable(resolve) else resolve)
        return settings

    monkeypatch.setattr(cli, "_feedback_export", fake_export)
    monkeypatch.setattr(cli, "load_settings", fake_load)
    code = cli.main(["feedback", "export", "--date", "2026-12-14", "--out", str(tmp_path)])
    assert code == 0
    assert seen == {"day": DAY, "out": tmp_path}
    assert resolved == [("database_url",)]  # least privilege: no model or Google secret


def test_export_tightens_a_loose_existing_file_before_writing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "2026-12-14.jsonl"
    target.write_text("old")
    target.chmod(0o644)
    modes_at_write: list[int] = []
    real_fdopen = os.fdopen

    def watching_fdopen(fd: int, *args: Any, **kwargs: Any) -> Any:
        modes_at_write.append(stat.S_IMODE(os.fstat(fd).st_mode))
        return real_fdopen(fd, *args, **kwargs)

    monkeypatch.setattr(os, "fdopen", watching_fdopen)
    _write_jsonl(target, [{"text": MARKER}])
    assert modes_at_write == [0o600]  # already 0600 before the writer exists
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert _read(target) == [{"text": MARKER}]


def test_shape_kinds_codes_unknown_source_kinds() -> None:
    assert shape_kinds(["task", "event", "task"]) == ["event", "task"]
    assert shape_kinds(["evt-1-no-colon-id", "task"]) == ["other", "task"]
    assert shape_kinds([]) == []


def test_cli_export_defaults_to_today_in_briefing_tz_and_default_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: dict[str, Any] = {}
    default_dir = tmp_path / "default-feedback"  # stands in for ~/.daily-briefing/feedback

    async def fake_export(settings: Any, day: date, out_dir: Path) -> int:
        seen.update(day=day, out=out_dir)
        return 0

    class FixedClock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> Any:  # 23:30 UTC on the 14th is the 15th in Tokyo
            return datetime(2026, 12, 14, 23, 30, tzinfo=UTC).astimezone(tz)

    parsed = cli._parser().parse_args(["feedback", "export"])
    assert parsed.out == export_module.DEFAULT_OUT_DIR  # the parser default, unpatched
    monkeypatch.setattr(cli, "DEFAULT_OUT_DIR", default_dir)
    monkeypatch.setattr(cli, "datetime", FixedClock)
    monkeypatch.setattr(cli, "_feedback_export", fake_export)
    monkeypatch.setattr(
        cli,
        "load_settings",
        lambda **_: Settings(_env_file=None, briefing_tz="Asia/Tokyo"),  # type: ignore[call-arg]
    )
    assert cli.main(["feedback", "export"]) == 0
    assert seen == {"day": date(2026, 12, 15), "out": default_dir}
    assert not default_dir.exists()  # the fake export writes nothing

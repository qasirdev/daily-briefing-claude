"""Seed the demo database and preferences file with invented data (spec 019).

Every date is relative to the demo's today. Fixture events keep their local wall-clock time
in `BRIEFING_TZ`: they are re-localised on today's date, not shifted as UTC instants, so the
recorded replies' `HH:MM` times stay valid on both sides of a clock change.
"""

import os
import uuid
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.features.briefing.prompt import PROMPT_VERSION
from backend.app.features.calendar.fixture import FixtureCalendarSource, load_fixture
from backend.app.features.calendar.source import CalendarEvent
from backend.app.features.config import settings as settings_module
from backend.app.features.db.models import Briefing, BriefingItem, Run, RunStep, Task
from backend.app.features.demo.guard import DEMO_DATABASE_NAME, check_current_database
from backend.app.features.memory.store import PREFERENCES_FILE

FIXTURE_PATH = Path(__file__).parents[1] / "calendar" / "fixtures" / "demo.yaml"
# The day the fixture and the recordings are written for; both move to the demo's today.
FIXTURE_DATE = date(2027, 3, 1)
DEFAULT_TZ = "Europe/London"

# Fixed ids: the recorded replies cite these tasks.
REPORT_TASK = uuid.UUID("00000000-0000-4000-8000-00000000d001")
OFFSITE_TASK = uuid.UUID("00000000-0000-4000-8000-00000000d002")
PLANTS_TASK = uuid.UUID("00000000-0000-4000-8000-00000000d003")
GUIDE_TASK = uuid.UUID("00000000-0000-4000-8000-00000000d004")
# (id, title, notes, due in days from today or None, priority)
DEMO_TASKS: tuple[tuple[uuid.UUID, str, str | None, int | None, int], ...] = (
    (
        REPORT_TASK,
        "Finish the quarterly report draft",
        "Sections two and three need numbers.",
        0,
        1,
    ),
    (OFFSITE_TASK, "Book a room for the team offsite", None, 2, 2),
    (PLANTS_TASK, "Water the office plants", None, -1, 3),
    (GUIDE_TASK, "Read the new onboarding guide", None, None, 3),
)
PREFERENCES = (
    "# Preferences (invented demo data)\n"
    "- Keep the briefing short: the top three things first.\n"
    "- Mention focus time before noon when the morning is free.\n"
)
# Children before parents; one TRUNCATE lists them all, so no CASCADE is needed.
APP_TABLES = (
    "item_feedback",
    "deliveries",
    "action_executions",
    "action_proposals",
    "briefing_items",
    "briefings",
    "run_steps",
    "runs",
    "tasks",
)
# LangGraph's tables (absent until the first run). `checkpoint_migrations` is kept, so the
# saver's `setup()` does not replay its migrations.
CHECKPOINT_TABLES = ("checkpoint_writes", "checkpoint_blobs", "checkpoints")
# Yesterday's held run: (step, seconds, detail). Codes and counts only (rule 2).
HELD_STEPS: tuple[tuple[str, int, dict[str, object]], ...] = (
    ("load_inputs", 1, {"memory": "ok"}),
    ("screen", 1, {}),
    ("generate", 6, {"call": "briefing", "attempts": 1, "fallback": "none"}),
    ("validate", 1, {}),
    ("guard", 1, {"codes": "", "outcome": "clean"}),
    ("classify", 4, {"call": "classifier", "attempts": 1, "fallback": "none"}),
    ("judge", 4, {"call": "judge", "attempts": 1, "fallback": "none"}),
    ("decide", 1, {"codes": "judge_unsure:item:1", "outcome": "escalate"}),
    ("persist", 1, {}),
)
# (text, label, priority, task id) for yesterday's held briefing.
HELD_ITEMS: tuple[tuple[str, str, int, uuid.UUID], ...] = (
    ("The quarterly report draft is due tomorrow.", "observed", 1, REPORT_TASK),
    ("A quiet afternoon could fit watering the office plants.", "suggested", 3, PLANTS_TASK),
)


def shift_event(event: CalendarEvent, today: date, tz: ZoneInfo) -> CalendarEvent:
    """The event on `today` (plus its own day offset), same local wall-clock time in `tz`."""

    def moved(moment: datetime) -> datetime:
        local = moment.astimezone(tz)
        day = today + (local.date() - FIXTURE_DATE)
        return datetime.combine(day, local.time(), tz)

    return replace(event, start=moved(event.start), end=moved(event.end))


def demo_events(today: date, tz: str = DEFAULT_TZ) -> list[CalendarEvent]:
    zone = ZoneInfo(tz)
    return [shift_event(e, today, zone) for e in load_fixture(FIXTURE_PATH).events]


def demo_calendar(today: date, tz: str = DEFAULT_TZ) -> FixtureCalendarSource:
    return FixtureCalendarSource(demo_events(today, tz))


def write_preferences(directory: Path) -> None:
    """The invented preferences file: directory 0700, file 0600, like `MemoryFile`."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(directory, 0o700)
    fd = os.open(directory / PREFERENCES_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(PREFERENCES)
    os.chmod(directory / PREFERENCES_FILE, 0o600)


async def _truncate(session: AsyncSession) -> None:
    existing = []
    for name in CHECKPOINT_TABLES:
        found = await session.scalar(
            text("SELECT to_regclass(CAST(:name AS text))"), {"name": name}
        )
        if found is not None:
            existing.append(name)
    names = ", ".join(f'"{name}"' for name in (*APP_TABLES, *existing))
    await session.execute(text(f"TRUNCATE {names} RESTART IDENTITY"))


def _held_run(yesterday: date, tz: ZoneInfo) -> tuple[Run, list[RunStep], Briefing]:
    started = datetime.combine(yesterday, time(9, 0), tz)
    run_id = uuid.uuid4()
    steps: list[RunStep] = []
    clock = started
    for name, seconds, detail in HELD_STEPS:
        finished = clock + timedelta(seconds=seconds)
        steps.append(
            RunStep(
                run_id=run_id,
                name=name,
                status="ok",
                started_at=clock,
                finished_at=finished,
                detail=detail,
            )
        )
        clock = finished
    run = Run(
        id=run_id,
        run_date=yesterday,
        status="succeeded",
        started_at=started,
        finished_at=clock,
        models="recorded",
        prompt_version=PROMPT_VERSION,
        input_tokens=0,
        output_tokens=0,
        cost_usd=Decimal("0"),
        verdict="escalate",
        llm_calls=3,
        degraded=False,
    )
    briefing = Briefing(
        run_id=run_id,
        briefing_date=yesterday,
        status="needs_review",
        items=[
            BriefingItem(
                position=pos,
                text=item_text,
                label=label,
                priority=priority,
                sources=[f"task:{task_id}"],
            )
            for pos, (item_text, label, priority, task_id) in enumerate(HELD_ITEMS)
        ],
    )
    return run, steps, briefing


async def seed(
    maker: async_sessionmaker[AsyncSession],
    today: date,
    *,
    memory_dir: Path | None = None,
    tz: str = DEFAULT_TZ,
    expected_db: str = DEMO_DATABASE_NAME,
) -> None:
    """Replace the demo data: truncate, insert the tasks and yesterday's held run, write the
    preferences file. Idempotent. `memory_dir` defaults to `DEMO_MEMORY_DIR`.

    Before anything is truncated the server must confirm the connection reached
    `expected_db` (`DemoRefused("not_demo_database")` otherwise), whoever the caller is."""
    zone = ZoneInfo(tz)
    tasks = [
        Task(
            id=task_id,
            title=title,
            notes=notes,
            due_date=None if due is None else today + timedelta(days=due),
            priority=priority,
            status="open",
        )
        for task_id, title, notes, due, priority in DEMO_TASKS
    ]
    run, steps, briefing = _held_run(today - timedelta(days=1), zone)
    async with maker() as session, session.begin():
        await check_current_database(session, expected_db)
        await _truncate(session)
        session.add_all(tasks)
        session.add(run)
        await session.flush()  # the run row first: steps and the briefing reference it
        session.add_all([*steps, briefing])
    write_preferences(memory_dir or Path(settings_module.DEMO_MEMORY_DIR))

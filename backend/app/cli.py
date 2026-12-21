"""Command line: `uv run python -m backend.app.cli <command>` (spec 011).

Commands: run, serve, migrate, google-auth, eval, feedback export, demo seed, demo run.

Output carries only ids, status, counts, cost and times, never task or event text (rule 2).
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
import uuid
from collections.abc import AsyncIterator, Callable, Collection, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Protocol
from zoneinfo import ZoneInfo

import uvicorn
from alembic import command
from alembic.config import Config
from langgraph.checkpoint.base import BaseCheckpointSaver
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from backend.app.features.briefing.schema import TaskInput
from backend.app.features.briefing.store import SqlBriefingStore
from backend.app.features.calendar.fixture import load_fixture
from backend.app.features.config.settings import Settings, load_settings, same_model
from backend.app.features.db.session import (
    DB_CONNECTION_ERRORS,
    make_engine,
    make_sessionmaker,
    with_connect_timeout,
)
from backend.app.features.delivery.channels import delivery_secrets
from backend.app.features.demo.guard import (
    DEMO_DATABASE_NAME,
    DemoRefused,
    check_current_database,
    check_demo_settings,
    uses_demo_token,
)
from backend.app.features.feedback.export import DEFAULT_OUT_DIR
from backend.app.features.memory.store import MemoryFile
from backend.app.features.runs.limits import RunLimits
from backend.app.features.runs.repo import RunStore, RunView
from backend.app.features.runs.tracing import disable_third_party_tracing
from backend.app.features.schedule.schedule import next_run_at
from backend.app.features.tasks.repo import list_open_tasks
from backend.app.features.web.app import SERVE_SECRETS as SERVE_SECRETS  # the base serve set
from backend.app.features.web.app import create_app, serve_secrets

if TYPE_CHECKING:
    from backend.app.features.briefing.graph import GraphDeps
    from backend.app.features.calendar.source import CalendarSource
    from backend.app.features.delivery.render import Kind
    from backend.app.features.evals.cases import EvalCase
    from backend.app.features.evals.runner import Judge, Recorded, RoleLlms
    from backend.app.features.llm.client import LlmClient

# Fixed key for the whole-command advisory lock ("dailybri" as a bigint).
RUN_LOCK_KEY = 0x6461696C79627269
# Least privilege (rule 12): these commands resolve only the secrets they use.
GOOGLE_AUTH_SECRETS = ("google_client_id", "google_client_secret")
LIVE_EVAL_SECRETS = ("openrouter_api_key",)
FEEDBACK_SECRETS = ("database_url",)
RUN_GOOGLE_SECRETS = ("google_client_id", "google_client_secret", "google_refresh_token")
# `serve` binds here; only demo mode (meant for its container) may pass another host.
LOOPBACK = "127.0.0.1"
Resolve = Callable[[Settings], Collection[str]]


def _run_secrets(settings: Settings) -> list[str]:
    google = list(RUN_GOOGLE_SECRETS) if settings.calendar_source == "google" else []
    return ["database_url", "openrouter_api_key", *google]


def run_secrets(settings: Settings) -> list[str]:
    """The run secret set: the base set plus the enabled delivery channels' secrets."""
    return [*_run_secrets(settings), *delivery_secrets(settings)]


def demo_resolve(settings: Settings) -> tuple[str, ...]:
    """Demo commands: the guard sees the raw (unresolved) settings, then nothing is resolved."""
    check_demo_settings(settings)
    return ()


def demo_command_resolve(settings: Settings) -> tuple[str, ...]:
    """`demo seed`/`demo run`: `demo_mode_off` comes first, so it is the code the owner sees."""
    if not settings.demo_mode:
        raise DemoRefused("demo_mode_off")
    return demo_resolve(settings)


def demo_guarded(base: Collection[str] | Resolve) -> Resolve:
    """`base` normally; with `DEMO_MODE=true`, the guard and an empty secret set instead."""

    def resolve(settings: Settings) -> Collection[str]:
        if settings.demo_mode:
            return demo_resolve(settings)
        return base(settings) if callable(base) else base

    return resolve


class CommandRefused(Exception):
    """A command refused before any secret is resolved (fixed codes, never a value)."""

    def __init__(self, command: str, code: str) -> None:
        super().__init__(f"{command} refused: {code}")
        self.command = command
        self.code = code


def _refuse_if_demo(command: str, settings: Settings) -> None:
    """Non-demo commands reach real secrets and services: `DEMO_MODE=true` refuses them
    (spec 019). Run on the raw settings, and again after loading for a loader that ignored
    `resolve`."""
    if settings.demo_mode:
        raise CommandRefused(command, "demo_mode")


def refuse_in_demo(command: str, base: Collection[str] | Resolve) -> Resolve:
    """`base` as the `resolve` function, after `_refuse_if_demo` on the raw settings, so the
    refusal comes before any secret is resolved."""

    def resolve(settings: Settings) -> Collection[str]:
        _refuse_if_demo(command, settings)
        return base(settings) if callable(base) else base

    return resolve


def serve_resolve(host: str) -> Resolve:
    """A non-loopback host outside demo mode resolves nothing: the command is refused next."""
    return demo_guarded(serve_secrets if host == LOOPBACK else ())


ROOT = Path(__file__).resolve().parents[2]
EVALS_DIR = Path(__file__).parent / "features" / "evals"


class EvalRefusedError(Exception):
    """A live eval refused at start-up (fixed message, never user data)."""


class RunLike(Protocol):
    @property
    def id(self) -> uuid.UUID: ...

    @property
    def status(self) -> str: ...

    @property
    def error_code(self) -> str | None: ...


class RunLookup(Protocol):
    async def has_succeeded_run(self, run_date: date) -> bool: ...

    async def find_run_for_day(self, run_date: date) -> RunLike | None: ...

    async def get_run(self, run_id: uuid.UUID) -> RunView | None: ...


@dataclass
class CliContext:
    graph_deps: GraphDeps
    checkpointer: BaseCheckpointSaver[str]


def configure_logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    # Their INFO lines hold request URLs, which contain the calendar id (rule 2).
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)


@asynccontextmanager
async def run_lock(settings: Settings) -> AsyncIterator[bool]:
    """Hold a Postgres session advisory lock for the whole command; yield False if taken.

    It uses its own unpooled connection, so no pool recycling can drop it. A transaction-mode
    pooler would break session locks: `DATABASE_URL` must be a direct or session-mode URL.
    """
    engine = create_async_engine(with_connect_timeout(settings.database_url), poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
            params = {"key": RUN_LOCK_KEY}
            got = bool(await conn.scalar(text("SELECT pg_try_advisory_lock(:key)"), params))
            try:
                yield got
            finally:
                if got:
                    # Shielded: a cancelled command still releases the lock.
                    await asyncio.shield(
                        conn.scalar(text("SELECT pg_advisory_unlock(:key)"), params)
                    )
    finally:
        await engine.dispose()


async def _open_calendar(settings: Settings, stack: AsyncExitStack) -> CalendarSource:
    if settings.calendar_source != "google":
        return load_fixture(settings.calendar_fixture_path)
    if (
        settings.google_client_id is None
        or settings.google_client_secret is None
        or settings.google_refresh_token is None
    ):
        raise RuntimeError("GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, GOOGLE_REFRESH_TOKEN needed")
    from backend.app.features.calendar.google import GoogleCalendarSource

    source = GoogleCalendarSource(
        settings.google_client_id,
        settings.google_client_secret,
        settings.google_refresh_token,
        settings.calendar_id,
    )
    return await stack.enter_async_context(source)


@asynccontextmanager
async def open_runs(settings: Settings) -> AsyncIterator[RunLookup]:
    """Run records only: enough for the no-op checks, without the LLM or calendar."""
    engine = make_engine(settings.database_url)
    try:
        yield RunStore(make_sessionmaker(engine))
    finally:
        await engine.dispose()


def _review_clients(settings: Settings) -> tuple[LlmClient, LlmClient]:
    """The classifier and the judge: each its own model, never a local fallback."""
    from backend.app.features.llm.client import client_from_settings

    classifier = client_from_settings(
        settings, models=[settings.llm_classifier_model], local_fallback=False
    )
    judge = client_from_settings(settings, models=[settings.llm_judge_model], local_fallback=False)
    return classifier, judge


@asynccontextmanager
async def build_deps(
    settings: Settings,
    *,
    roles: RoleLlms | None = None,
    calendar: CalendarSource | None = None,
) -> AsyncIterator[CliContext]:
    """Real dependencies; tests replace this. Closes the calendar source and the engine.

    `roles` and `calendar` replace the model clients and the calendar (the demo's replay and
    re-dated fixture); with `roles` no OpenRouter client is built.
    """
    from backend.app.features.briefing.graph import GraphDeps, task_input
    from backend.app.features.briefing.service import postgres_checkpointer
    from backend.app.features.llm.client import client_from_settings

    engine = make_engine(settings.database_url)
    maker = make_sessionmaker(engine)
    runs = RunStore(maker)

    async def load_tasks() -> list[TaskInput]:
        async with maker() as session:
            return [task_input(t) for t in await list_open_tasks(session)]

    try:
        async with AsyncExitStack() as stack:
            if calendar is None:
                calendar = await _open_calendar(settings, stack)
            saver = await stack.enter_async_context(postgres_checkpointer(settings))
            llm: LlmClient
            if roles is None:
                llm = client_from_settings(settings)
                classifier, judge = _review_clients(settings)
            else:
                llm, classifier, judge = roles.briefing, roles.classifier, roles.judge
            deps = GraphDeps(
                load_tasks=load_tasks,
                calendar=calendar,
                llm=llm,
                classifier=classifier,
                judge=judge,
                store=SqlBriefingStore(maker, tz=settings.briefing_tz),
                runs=runs,
                limits=RunLimits.from_settings(settings),
                memory=MemoryFile(settings.memory_path()),
            )
            yield CliContext(deps, saver)
    finally:
        await engine.dispose()


def _resumable(run: RunLike) -> bool:
    """An interrupted run, or one that hit the run timeout (budget failures are final)."""
    return run.status == "in_progress" or (
        run.status == "failed" and run.error_code == "run_timeout"
    )


def _refusal(settings: Settings) -> str | None:
    """Why a run must not start: a reviewer model that is not independent of the writer."""
    if settings.in_briefing_chain(settings.llm_classifier_model):
        return "LLM_CLASSIFIER_MODEL must not be in the briefing model chain"
    if settings.in_briefing_chain(settings.llm_judge_model):
        return "LLM_JUDGE_MODEL must not be in the briefing model chain"
    if same_model(settings.llm_classifier_model, settings.llm_judge_model):
        return "LLM_CLASSIFIER_MODEL must differ from LLM_JUDGE_MODEL"
    return None


async def _run(
    settings: Settings, run_date: date | None, resume: uuid.UUID | None, force: bool
) -> int:
    from backend.app.features.briefing.service import run_briefing

    refusal = _refusal(settings)
    if refusal is not None:  # before any client or database connection
        print(f"run refused: {refusal}", file=sys.stderr)
        return 1
    today = run_date or datetime.now(ZoneInfo(settings.briefing_tz)).date()
    async with run_lock(settings) as got:
        if not got:
            print("another run is in progress")
            return 0
        async with open_runs(settings) as runs:
            resume_id = resume
            if resume_id is None and not force:
                if await runs.has_succeeded_run(today):
                    print("already done")
                    return 0
                existing = await runs.find_run_for_day(today)
                if existing is not None and _resumable(existing):
                    resume_id = existing.id
            if resume_id is not None:
                before = await runs.get_run(resume_id)
                if before is not None:  # an unknown id gets only `error: unknown_run`
                    print(f"resuming after: {before.last_confirmed_step or 'start'}")
            async with build_deps(settings) as ctx:
                result = await run_briefing(
                    ctx.graph_deps,
                    ctx.checkpointer,
                    run_date=today,
                    tz=settings.briefing_tz,
                    resume_run_id=resume_id,
                )
            if result.status == "succeeded":
                await deliver_run(settings, result.run_id, result.verdict)
            record = await runs.get_run(result.run_id)
    cost = record.cost_usd if record is not None else 0
    print(f"run: {result.run_id}")
    print(f"status: {result.status}")
    print(f"items: {result.items}")
    if result.error_code:
        print(f"error: {result.error_code}")
    if result.problems:
        print(f"problems: {', '.join(result.problems)}")
    if result.degraded:
        print(f"degraded: {', '.join(result.degraded)}")
    if result.verdict == "escalate":
        print("held for review")
    print(f"cost: ${cost}")
    print(f"next run: {next_run_at(datetime.now(UTC), settings.briefing_tz, settings.briefing_at)}")
    return 0 if result.status == "succeeded" else 1


DELIVERY_KINDS: dict[str, Kind] = {"allow": "briefing", "escalate": "notice"}


async def deliver_run(settings: Settings, run_id: uuid.UUID, verdict: str | None) -> None:
    """Deliver after persist: the briefing (allow), a content-free notice (escalate), nothing
    (block). Never raises: the exit code and the briefing never depend on delivery."""
    kind = DELIVERY_KINDS.get(verdict or "")
    if kind is None or not settings.delivery_channels:
        return
    from backend.app.features.delivery import service as delivery_service
    from backend.app.features.delivery import store as delivery_store
    from backend.app.features.delivery.channels import channels_from_settings

    try:
        channels = channels_from_settings(settings)
        engine = make_engine(settings.database_url)
        try:
            maker = make_sessionmaker(engine)
            try:  # best effort: settle rows an earlier crashed sender left `pending`
                await delivery_store.reconcile_orphans(maker)
            except DB_CONNECTION_ERRORS:
                logging.getLogger(__name__).warning("delivery_reconcile_failed")
            results = await delivery_service.deliver_for_run(maker, run_id, channels, kind=kind)
        finally:
            await engine.dispose()
    except Exception:  # codes only: the message could name a host or an address (rule 2)
        logging.getLogger(__name__).warning("delivery_error")
        return
    for delivered in results:
        print(f"delivery: {delivered.channel} {delivered.kind} {delivered.status}")


def _migrate() -> None:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "backend/app/features/db/migrations"))
    command.upgrade(config, "head")


def _serve(settings: Settings, port: int, host: str = LOOPBACK) -> None:
    engine = make_engine(settings.database_url)
    try:
        uvicorn.run(create_app(settings, make_sessionmaker(engine)), host=host, port=port)
    finally:
        asyncio.run(engine.dispose())


async def _demo_seed(settings: Settings) -> int:
    """Replace the demo data with the invented seed (spec 019)."""
    from backend.app.features.demo.seed import seed

    today = datetime.now(ZoneInfo(settings.briefing_tz)).date()
    engine = make_engine(settings.database_url)
    try:
        await seed(
            make_sessionmaker(engine),
            today,
            memory_dir=settings.memory_path(),  # DEMO_MEMORY_DIR in demo mode
            tz=settings.briefing_tz,
        )
    finally:
        await engine.dispose()
    print(f"seeded: {today.isoformat()}")
    return 0


def migration_database_url(settings: Settings) -> str:
    """The URL `migrate` upgrades: the same choice as `db/migrations/env.py`
    (`TEST_DATABASE_URL` when set, else the settings' `database_url`)."""
    return os.environ.get("TEST_DATABASE_URL") or settings.database_url


async def _check_demo_database(settings: Settings, expected_db: str = DEMO_DATABASE_NAME) -> None:
    """The server, not the URL, must confirm the connection reached `expected_db`."""
    engine = make_engine(settings.database_url)
    try:
        async with make_sessionmaker(engine)() as session:
            await check_current_database(session, expected_db)
    finally:
        await engine.dispose()


async def _demo_run(
    settings: Settings, today: date, *, expected_db: str = DEMO_DATABASE_NAME
) -> int:
    """Today's run through the real graph and stores, with the recorded replies and the
    re-dated fixture: no model, no Google client, and delivery is never called. Before any
    write the server must confirm the connection reached `expected_db`."""
    from backend.app.features.briefing.service import run_briefing
    from backend.app.features.demo.replay import DEMO_RECORDING, role_llms
    from backend.app.features.demo.seed import demo_calendar

    await _check_demo_database(settings, expected_db)
    tz = settings.briefing_tz
    roles = role_llms(DEMO_RECORDING, today=today)
    async with build_deps(settings, roles=roles, calendar=demo_calendar(today, tz)) as ctx:
        result = await run_briefing(ctx.graph_deps, ctx.checkpointer, run_date=today, tz=tz)
    print(f"run: {result.run_id}")
    print(f"status: {result.status}")
    print(f"verdict: {result.verdict or 'none'}")
    print(f"items: {result.items}")
    if result.error_code:
        print(f"error: {result.error_code}")
    return 0 if result.status == "succeeded" and result.verdict == "allow" else 1


async def _eval(settings: Settings | None, live: bool, record: bool, report_path: Path) -> int:
    """Score the golden set. Offline replays recordings; live (human-only) calls the model."""
    from backend.app.features.evals.cases import load_cases
    from backend.app.features.evals.judge import judge_from_settings
    from backend.app.features.evals.runner import (
        OFFLINE_MODEL,
        RoleLlms,
        offline_llm_for,
        recording_llm_for,
        report_json,
        run_evals,
        write_recordings,
    )
    from backend.app.features.llm.client import client_from_settings

    cases = load_cases(EVALS_DIR / "golden")
    recordings = EVALS_DIR / "recordings"
    recorded: Recorded = {}
    llm_for: Callable[[EvalCase], RoleLlms | None]
    judge: Judge | None = None
    if live:
        if settings is None:
            raise ValueError("live evals need settings")
        if settings.openrouter_api_key is None:
            raise EvalRefusedError("OPENROUTER_API_KEY is not set")
        judge = judge_from_settings(settings)
        classifier, runtime_judge = _review_clients(settings)
        llms = RoleLlms(client_from_settings(settings), classifier, runtime_judge)

        def llm_for(_case: EvalCase) -> RoleLlms:
            return llms

        models, judge_model = settings.models_chain(), settings.llm_judge_model
    else:
        llm_for, models, judge_model = offline_llm_for(recordings), [OFFLINE_MODEL], None
    if record:
        llm_for = recording_llm_for(llm_for, recorded)
    report = await run_evals(
        cases,
        llm_for=llm_for,
        judge=judge,
        mode="live" if live else "offline",
        models=models,
        judge_model=judge_model,
    )
    report_path.write_text(report_json(report), encoding="utf-8")
    if record:
        write_recordings(recordings, recorded)
    scored = sum(1 for c in report.cases if c["status"] == "scored")
    print(f"mode: {report.mode}")
    print(f"cases: {scored} scored, {len(report.cases) - scored} skipped")
    print(f"aggregate: {report.aggregate:.3f}")
    print(f"all cited: {report.all_cited}")
    print(f"max case cost: ${report.max_case_cost_usd}")
    print(f"gate active: {report.gate_active}")
    print(f"passed: {report.passed}")
    print(f"report: {report_path}")
    return 1 if report.gate_active and not report.passed else 0


async def _feedback_export(settings: Settings, day: date, out_dir: Path) -> int:
    """Write the day's votes to `out_dir`; prints counts and paths only (rule 2)."""
    from backend.app.features.feedback.export import export

    event_starts: dict[str, datetime] = {}
    if settings.calendar_source != "google":  # the fixture needs no secret; Google would
        calendar = load_fixture(settings.calendar_fixture_path)
        events = await calendar.events_for_day(day, ZoneInfo(settings.briefing_tz))
        event_starts = {event.id: event.start for event in events}
    engine = make_engine(settings.database_url)
    try:
        text_path, shape_path = await export(
            make_sessionmaker(engine),
            day,
            out_dir,
            event_starts=event_starts,
            tz=settings.briefing_tz,
        )
    finally:
        await engine.dispose()
    print(f"text: {text_path}")
    print(f"shape: {shape_path}")
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="backend.app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="produce today's briefing once")
    run.add_argument("--date", type=date.fromisoformat, help="YYYY-MM-DD, default today")
    run.add_argument("--resume", type=uuid.UUID, metavar="RUN_ID")
    run.add_argument("--force", action="store_true", help="start a new run even if one succeeded")
    serve = sub.add_parser("serve", help="serve the web app on 127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument(
        "--host", default=LOOPBACK, help="default 127.0.0.1; any other host only in demo mode"
    )
    ev = sub.add_parser("eval", help="score the golden set (offline by default)")
    mode = ev.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true", help="call the model (human-only)")
    mode.add_argument("--offline", action="store_true", help="replay recordings (default)")
    ev.add_argument("--record", action="store_true", help="with --live: save raw replies")
    ev.add_argument("--report", type=Path, default=Path("eval-report.json"))
    feedback = sub.add_parser("feedback", help="item feedback tools")
    feedback_sub = feedback.add_subparsers(dest="feedback_command", required=True)
    export = feedback_sub.add_parser("export", help="write a day's votes to local JSONL files")
    export.add_argument("--date", type=date.fromisoformat, help="YYYY-MM-DD, default today")
    export.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_OUT_DIR,
        help="output directory, default ~/.daily-briefing/feedback",
    )
    sub.add_parser("migrate", help="alembic upgrade head")
    sub.add_parser("google-auth", help="one-off Google consent flow")
    demo = sub.add_parser("demo", help="offline demo with invented data (DEMO_MODE=true)")
    demo_sub = demo.add_subparsers(dest="demo_command", required=True)
    demo_sub.add_parser("seed", help="replace the demo data with the invented seed")
    demo_sub.add_parser("run", help="replay today's run from the recording, offline")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    disable_third_party_tracing()
    parser = _parser()
    args = parser.parse_args(argv)
    configure_logging()
    try:
        return _dispatch(parser, args)
    except DemoRefused as exc:  # a fixed code, never a value
        print(f"demo refused: {exc.code}", file=sys.stderr)
        return 2
    except CommandRefused as exc:
        print(str(exc), file=sys.stderr)
        return 2


def _demo(args: argparse.Namespace) -> int:
    settings = load_settings(resolve=demo_command_resolve)
    try:
        if args.demo_command == "seed":
            return asyncio.run(_demo_seed(settings))
        today = datetime.now(ZoneInfo(settings.briefing_tz)).date()
        return asyncio.run(_demo_run(settings, today))
    except DB_CONNECTION_ERRORS:
        print("error: database_unavailable", file=sys.stderr)
        return 1


def _dispatch(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    if args.command == "demo":
        return _demo(args)
    if args.command == "eval":
        if args.record and not args.live:
            parser.error("--record needs --live")
        live_settings = None
        if args.live:
            # Refuse a bad model set before any secret is resolved or client is built.
            unresolved = load_settings(resolve=())
            _refuse_if_demo("eval --live", unresolved)
            refusal = _refusal(unresolved)
            if refusal is not None:
                print(f"eval refused: {refusal}", file=sys.stderr)
                return 1
            live_settings = load_settings(resolve=LIVE_EVAL_SECRETS)
        try:
            return asyncio.run(_eval(live_settings, args.live, args.record, args.report))
        except EvalRefusedError as exc:
            print(f"eval refused: {exc}", file=sys.stderr)
            return 1
    if args.command == "migrate":
        # Only to run the demo guard; nothing is resolved.
        migrate_settings = load_settings(resolve=demo_guarded(()))
        if migrate_settings.demo_mode:  # the server confirms `briefing_demo` before any DDL
            target = migration_database_url(migrate_settings)  # the URL alembic will use
            asyncio.run(
                _check_demo_database(migrate_settings.model_copy(update={"database_url": target}))
            )
        _migrate()
        return 0
    if args.command == "feedback":
        feedback_settings = load_settings(
            resolve=refuse_in_demo("feedback export", FEEDBACK_SECRETS)
        )
        _refuse_if_demo("feedback export", feedback_settings)
        day = args.date or datetime.now(ZoneInfo(feedback_settings.briefing_tz)).date()
        try:
            return asyncio.run(_feedback_export(feedback_settings, day, args.out))
        except DB_CONNECTION_ERRORS:
            print("error: database_unavailable", file=sys.stderr)
            return 1
    if args.command == "google-auth":
        settings = load_settings(resolve=refuse_in_demo("google-auth", GOOGLE_AUTH_SECRETS))
    elif args.command == "serve":
        settings = load_settings(resolve=serve_resolve(args.host))
    else:
        settings = load_settings(resolve=refuse_in_demo("run", run_secrets))
    if args.command in ("run", "google-auth"):
        _refuse_if_demo(args.command, settings)
    if args.command == "run":
        try:
            return asyncio.run(_run(settings, args.date, args.resume, args.force))
        except DB_CONNECTION_ERRORS:
            # Code only: the driver message carries the host and user (rules 2 and 12).
            print("error: database_unavailable", file=sys.stderr)
            return 1
    if args.command == "serve":
        if args.host != LOOPBACK and not settings.demo_mode:
            print("serve refused: non_loopback_host", file=sys.stderr)
            return 2
        if not settings.demo_mode and uses_demo_token(settings):
            print("serve refused: demo_token_outside_demo", file=sys.stderr)
            return 2
        _serve(settings, args.port, args.host)
        return 0
    if settings.google_client_id is None or settings.google_client_secret is None:
        print("GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET are required")
        return 1
    from backend.app.features.calendar.auth_cli import run_google_auth

    run_google_auth(settings.google_client_id, settings.google_client_secret.get_secret_value())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

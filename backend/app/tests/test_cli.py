"""Acceptance checks for specs/011-cli-and-pages.md (CLI; the lock test needs Postgres)."""

import asyncio
import logging
import os
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
import uvicorn
from alembic import command
from pydantic import SecretStr

from backend.app import cli
from backend.app.features.briefing.graph import GraphDeps
from backend.app.features.briefing.service import RunResult
from backend.app.features.config.settings import Settings
from backend.app.features.db.session import libpq_url
from backend.app.features.evals.runner import EvalReport, RoleLlms
from backend.app.features.llm.fake import FakeLlm
from backend.app.features.memory.store import MemoryFile
from backend.app.features.runs.limits import RunLimits
from backend.app.features.runs.repo import RunView
from backend.app.features.web.testing import make_settings

DAY = date(2026, 12, 14)
RUN_ID = uuid.uuid4()
EXISTING_ID = uuid.uuid4()


def run_view(
    run_id: uuid.UUID,
    status: str = "succeeded",
    cost: str = "0.012345",
    last_confirmed_step: str | None = None,
) -> RunView:
    now = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
    return RunView(
        id=run_id,
        run_date=DAY,
        status=status,
        started_at=now,
        finished_at=now,
        models="m/one",
        prompt_version="briefing_v1",
        input_tokens=1,
        output_tokens=1,
        cost_usd=Decimal(cost),
        verdict=None,
        error_code=None,
        llm_calls=1,
        degraded=False,
        steps=[],
        last_confirmed_step=last_confirmed_step,
    )


class FakeRuns:
    def __init__(
        self,
        existing_status: str | None,
        succeeded: bool = False,
        existing_error: str | None = None,
        last_confirmed: str | None = None,
        unknown_ids: frozenset[uuid.UUID] = frozenset(),
    ) -> None:
        self.existing_status = existing_status
        self.succeeded = succeeded
        self.existing_error = existing_error
        self.last_confirmed = last_confirmed
        self.unknown_ids = unknown_ids

    async def has_succeeded_run(self, run_date: date) -> bool:
        return self.succeeded

    async def find_run_for_day(self, run_date: date) -> Any:
        if self.existing_status is None:
            return None
        return SimpleNamespace(
            id=EXISTING_ID, status=self.existing_status, error_code=self.existing_error
        )

    async def get_run(self, run_id: uuid.UUID) -> RunView | None:
        if run_id in self.unknown_ids:
            return None
        return run_view(run_id, last_confirmed_step=self.last_confirmed)


class Env:
    """What the patched seams recorded."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.closed = False
        self.result = RunResult(RUN_ID, "succeeded", 3, [])
        self.existing_status: str | None = None
        self.existing_error: str | None = None
        self.last_confirmed: str | None = None
        self.unknown_ids: set[uuid.UUID] = set()
        self.succeeded = False
        self.deps_built = 0


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Env:
    state = Env()

    @asynccontextmanager
    async def open_runs(settings: Settings) -> AsyncIterator[cli.RunLookup]:
        yield FakeRuns(
            state.existing_status,
            state.succeeded,
            state.existing_error,
            state.last_confirmed,
            frozenset(state.unknown_ids),
        )

    @asynccontextmanager
    async def build_deps(settings: Settings) -> AsyncIterator[cli.CliContext]:
        state.deps_built += 1
        try:
            yield cli.CliContext(
                graph_deps=SimpleNamespace(),  # type: ignore[arg-type]
                checkpointer=SimpleNamespace(),  # type: ignore[arg-type]
            )
        finally:
            state.closed = True

    @asynccontextmanager
    async def run_lock(settings: Settings) -> AsyncIterator[bool]:
        yield True

    async def run_briefing(deps: GraphDeps, checkpointer: Any, **kwargs: Any) -> RunResult:
        state.calls.append(kwargs)
        return state.result

    monkeypatch.setattr(cli, "open_runs", open_runs)
    monkeypatch.setattr(cli, "build_deps", build_deps)
    monkeypatch.setattr(cli, "run_lock", run_lock)
    monkeypatch.setattr("backend.app.features.briefing.service.run_briefing", run_briefing)
    monkeypatch.setattr(cli, "load_settings", lambda **_: make_settings())
    return state


def test_second_run_same_day_is_noop(env: Env, capsys: pytest.CaptureFixture[str]) -> None:
    env.existing_status = "succeeded"
    env.succeeded = True
    assert cli.main(["run", "--date", "2026-12-14"]) == 0
    assert env.calls == []
    assert "already done" in capsys.readouterr().out
    assert env.deps_built == 0  # a no-op day never builds the LLM client or calendar


def test_succeeded_then_failed_force_still_noop(env: Env) -> None:
    env.existing_status = "failed"  # a forced rerun failed after an earlier success
    env.succeeded = True
    assert cli.main(["run", "--date", "2026-12-14"]) == 0
    assert env.calls == []
    assert env.deps_built == 0


def test_in_progress_run_is_resumed(env: Env) -> None:
    env.existing_status = "in_progress"
    assert cli.main(["run", "--date", "2026-12-14"]) == 0
    assert [c["resume_run_id"] for c in env.calls] == [EXISTING_ID]


def test_run_timeout_run_is_auto_resumed(env: Env) -> None:
    env.existing_status = "failed"
    env.existing_error = "run_timeout"
    assert cli.main(["run", "--date", "2026-12-14"]) == 0
    assert [c["resume_run_id"] for c in env.calls] == [EXISTING_ID]


def test_budget_failed_run_is_not_resumed(env: Env) -> None:
    env.existing_status = "failed"
    env.existing_error = "budget_calls"
    assert cli.main(["run", "--date", "2026-12-14"]) == 0
    assert [c["resume_run_id"] for c in env.calls] == [None]


def test_force_starts_new_run(env: Env) -> None:
    env.existing_status = "succeeded"
    assert cli.main(["run", "--date", "2026-12-14", "--force"]) == 0
    assert len(env.calls) == 1
    assert env.calls[0]["resume_run_id"] is None
    assert env.calls[0]["run_date"] == DAY and env.calls[0]["tz"] == "Europe/London"


def test_explicit_resume_passes_the_id(env: Env) -> None:
    env.existing_status = "succeeded"
    assert cli.main(["run", "--resume", str(RUN_ID)]) == 0
    assert env.calls[0]["resume_run_id"] == RUN_ID


def test_run_prints_ids_counts_cost_and_next_run(
    env: Env, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["run", "--date", "2026-12-14"]) == 0
    out = capsys.readouterr().out
    assert str(RUN_ID) in out and "succeeded" in out and "items: 3" in out
    assert "0.012345" in out and "next run: " in out
    assert env.closed


def test_escalated_run_prints_held_for_review_and_exits_0(
    env: Env, capsys: pytest.CaptureFixture[str]
) -> None:
    env.result = RunResult(RUN_ID, "succeeded", 3, [], verdict="escalate")
    assert cli.main(["run", "--date", "2026-12-14"]) == 0
    assert "held for review" in capsys.readouterr().out


def test_allowed_run_does_not_print_held_for_review(
    env: Env, capsys: pytest.CaptureFixture[str]
) -> None:
    env.result = RunResult(RUN_ID, "succeeded", 3, [], verdict="allow")
    assert cli.main(["run", "--date", "2026-12-14"]) == 0
    assert "held for review" not in capsys.readouterr().out


def _refusal(
    env: Env,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *,
    classifier: str,
    judge: str,
) -> str:
    settings = make_settings()
    settings.llm_classifier_model = classifier
    settings.llm_judge_model = judge
    monkeypatch.setattr(cli, "load_settings", lambda **_: settings)
    assert cli.main(["run", "--date", "2026-12-14"]) == 1
    assert env.deps_built == 0 and env.calls == []
    captured = capsys.readouterr()
    assert captured.out == ""
    return captured.err.strip()


def test_run_refused_when_classifier_in_chain(
    env: Env, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    err = _refusal(env, monkeypatch, capsys, classifier="openai/gpt-4o-mini:free", judge="a/judge")
    assert err == "run refused: LLM_CLASSIFIER_MODEL must not be in the briefing model chain"


def test_run_refused_when_judge_in_chain(
    env: Env, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    err = _refusal(env, monkeypatch, capsys, classifier="a/classifier", judge="openai/gpt-oss-120b")
    assert err == "run refused: LLM_JUDGE_MODEL must not be in the briefing model chain"


def test_run_refused_when_classifier_equals_judge(
    env: Env, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    err = _refusal(env, monkeypatch, capsys, classifier="a/model:free", judge="a/model")
    assert err == "run refused: LLM_CLASSIFIER_MODEL must differ from LLM_JUDGE_MODEL"


async def test_build_deps_builds_classifier_and_judge_clients(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pydantic import SecretStr

    @asynccontextmanager
    async def checkpointer(settings: Settings) -> AsyncIterator[Any]:
        yield SimpleNamespace()

    built: list[tuple[list[str] | None, bool]] = []

    def fake_client(
        settings: Settings, *, models: list[str] | None = None, local_fallback: bool = True
    ) -> Any:
        built.append((models, local_fallback))
        return SimpleNamespace(models=models)

    monkeypatch.setattr("backend.app.features.briefing.service.postgres_checkpointer", checkpointer)
    monkeypatch.setattr("backend.app.features.llm.client.client_from_settings", fake_client)
    settings = make_settings()
    settings.openrouter_api_key = SecretStr("sk-or-test")
    async with cli.build_deps(settings) as ctx:
        assert ctx.graph_deps.classifier is not None and ctx.graph_deps.judge is not None
    assert (None, True) in built
    assert ([settings.llm_classifier_model], False) in built
    assert ([settings.llm_judge_model], False) in built


def test_failed_run_exits_1(env: Env, capsys: pytest.CaptureFixture[str]) -> None:
    env.result = RunResult(RUN_ID, "failed", 0, ["wrong_date"], "validation_failed")
    assert cli.main(["run", "--date", "2026-12-14"]) == 1
    out = capsys.readouterr().out
    assert "failed" in out and "validation_failed" in out


def test_cli_resume_prints_last_confirmed_step(
    env: Env, capsys: pytest.CaptureFixture[str]
) -> None:
    env.existing_status = "in_progress"
    env.last_confirmed = "screen"
    assert cli.main(["run", "--date", "2026-12-14"]) == 0
    assert "resuming after: screen" in capsys.readouterr().out

    env.last_confirmed = None  # crashed before any step was confirmed
    assert cli.main(["run", "--resume", str(RUN_ID)]) == 0
    assert "resuming after: start" in capsys.readouterr().out

    env.unknown_ids = {RUN_ID}  # no such run: no resume line, only the error
    assert cli.main(["run", "--resume", str(RUN_ID)]) == 0
    assert "resuming after" not in capsys.readouterr().out

    env.existing_status = None  # a new run is not a resume
    assert cli.main(["run", "--date", "2026-12-14"]) == 0
    assert "resuming after" not in capsys.readouterr().out


def test_run_prints_degraded(env: Env, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["run", "--date", "2026-12-14"]) == 0
    assert "degraded" not in capsys.readouterr().out
    env.result = RunResult(RUN_ID, "succeeded", 1, [], degraded=["calendar"])
    assert cli.main(["run", "--date", "2026-12-14"]) == 0
    assert "degraded: calendar" in capsys.readouterr().out


@pytest.mark.db
def test_concurrent_run_exits_when_lock_held(
    env: Env, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set")
    monkeypatch.undo()  # keep the real run_lock; re-patch the rest below
    settings = make_settings()
    settings.database_url = url
    monkeypatch.setattr(cli, "load_settings", lambda **_: settings)

    @asynccontextmanager
    async def open_runs(s: Settings) -> AsyncIterator[cli.RunLookup]:
        yield FakeRuns(None)

    @asynccontextmanager
    async def build_deps(s: Settings) -> AsyncIterator[cli.CliContext]:
        yield cli.CliContext(
            graph_deps=SimpleNamespace(),  # type: ignore[arg-type]
            checkpointer=SimpleNamespace(),  # type: ignore[arg-type]
        )

    async def run_briefing(deps: GraphDeps, checkpointer: Any, **kwargs: Any) -> RunResult:
        env.calls.append(kwargs)
        return env.result

    monkeypatch.setattr(cli, "open_runs", open_runs)
    monkeypatch.setattr(cli, "build_deps", build_deps)
    monkeypatch.setattr("backend.app.features.briefing.service.run_briefing", run_briefing)
    with psycopg.connect(libpq_url(url), autocommit=True) as other:
        other.execute("SELECT pg_advisory_lock(%s)", (cli.RUN_LOCK_KEY,))
        assert cli.main(["run", "--date", "2026-12-14"]) == 0
        assert env.calls == []
        assert "another run is in progress" in capsys.readouterr().out
        other.execute("SELECT pg_advisory_unlock(%s)", (cli.RUN_LOCK_KEY,))
    # The lock is free again, and a normal run releases it when it ends.
    assert cli.main(["run", "--date", "2026-12-14"]) == 0
    assert len(env.calls) == 1
    with psycopg.connect(libpq_url(url), autocommit=True) as other:
        row = other.execute("SELECT pg_try_advisory_lock(%s)", (cli.RUN_LOCK_KEY,)).fetchone()
        assert row == (True,)


class FakeConn:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    async def execution_options(self, **_: Any) -> "FakeConn":
        return self

    async def scalar(self, statement: Any, params: Any = None) -> bool:
        self.log.append(str(statement))
        return True

    async def __aenter__(self) -> "FakeConn":
        return self

    async def __aexit__(self, *_: object) -> None:
        self.log.append("close")


class FakeEngine:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    def connect(self) -> FakeConn:
        return FakeConn(self.log)

    async def dispose(self) -> None:
        self.log.append("dispose")


async def test_lock_released_when_run_is_cancelled(monkeypatch: pytest.MonkeyPatch) -> None:
    log: list[str] = []
    monkeypatch.setattr(cli, "create_async_engine", lambda *a, **k: FakeEngine(log))
    with pytest.raises(asyncio.CancelledError):
        async with cli.run_lock(make_settings()):
            raise asyncio.CancelledError
    assert [e for e in log if "unlock" in e] != []
    assert log[-2:] == ["close", "dispose"]


def test_serve_disposes_engine_on_shutdown(monkeypatch: pytest.MonkeyPatch) -> None:
    log: list[str] = []
    monkeypatch.setattr(cli, "load_settings", lambda **_: make_settings())
    monkeypatch.setattr(cli, "make_engine", lambda url: FakeEngine(log))
    monkeypatch.setattr(cli, "make_sessionmaker", lambda engine: None)
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: None)
    assert cli.main(["serve"]) == 0
    assert log == ["dispose"]


def test_serve_binds_localhost(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}
    monkeypatch.setattr(cli, "load_settings", lambda **_: make_settings())
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: seen.update(kw, app=app))
    assert cli.main(["serve", "--port", "8123"]) == 0
    assert seen["host"] == "127.0.0.1" and seen["port"] == 8123
    assert seen["app"] is not None


def test_migrate_upgrades_to_head(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    monkeypatch.setattr(cli, "load_settings", lambda **_: make_settings())
    monkeypatch.setattr(command, "upgrade", lambda config, revision: seen.append(revision))
    assert cli.main(["migrate"]) == 0
    assert seen == ["head"]


@pytest.fixture
def restore_logging() -> Iterator[None]:
    names = ("httpx", "httpcore")
    before = {n: logging.getLogger(n).level for n in names}
    yield
    for name, level in before.items():
        logging.getLogger(name).setLevel(level)


@pytest.mark.usefixtures("restore_logging")
def test_http_client_loggers_quiet_below_warning() -> None:
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.DEBUG)
    cli.configure_logging()
    for name in ("httpx", "httpcore"):
        assert logging.getLogger(name).getEffectiveLevel() == logging.WARNING
        assert not logging.getLogger(name).isEnabledFor(logging.INFO)


async def test_build_deps_passes_run_limits_from_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pydantic import SecretStr

    @asynccontextmanager
    async def checkpointer(settings: Settings) -> AsyncIterator[Any]:
        yield SimpleNamespace()  # no database: the engine below never connects

    monkeypatch.setattr("backend.app.features.briefing.service.postgres_checkpointer", checkpointer)
    settings = make_settings()
    settings.openrouter_api_key = SecretStr("sk-or-test")
    settings.run_max_llm_calls = 4
    settings.run_max_cost_usd = Decimal("0.02")
    settings.run_timeout_s = 9.0
    async with cli.build_deps(settings) as ctx:
        assert ctx.graph_deps.limits == RunLimits(4, Decimal("0.02"), 9.0)


async def test_build_deps_reads_memory_from_memory_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from pydantic import SecretStr

    @asynccontextmanager
    async def checkpointer(settings: Settings) -> AsyncIterator[Any]:
        yield SimpleNamespace()

    monkeypatch.setattr("backend.app.features.briefing.service.postgres_checkpointer", checkpointer)
    settings = make_settings()
    settings.openrouter_api_key = SecretStr("sk-or-test")
    settings.memory_dir = str(tmp_path)
    async with cli.build_deps(settings) as ctx:
        memory = ctx.graph_deps.memory
        assert isinstance(memory, MemoryFile)
        assert memory.path == tmp_path / "preferences.md"


async def test_default_calendar_is_the_fixture_source() -> None:
    from contextlib import AsyncExitStack

    from backend.app.features.calendar.fixture import FixtureCalendarSource

    async with AsyncExitStack() as stack:
        source = await cli._open_calendar(make_settings(), stack)
    assert isinstance(source, FixtureCalendarSource)


async def test_google_calendar_source_is_built_and_closed() -> None:
    from contextlib import AsyncExitStack

    from pydantic import SecretStr

    from backend.app.features.calendar.google import GoogleCalendarSource

    settings = make_settings()
    settings.calendar_source = "google"
    settings.google_client_id = "client-id"
    settings.google_client_secret = SecretStr("client-secret")
    settings.google_refresh_token = SecretStr("refresh-token")
    async with AsyncExitStack() as stack:
        source = await cli._open_calendar(settings, stack)
        assert isinstance(source, GoogleCalendarSource)
        http = source._http  # noqa: SLF001
    assert http.is_closed


async def test_google_calendar_needs_its_settings() -> None:
    from contextlib import AsyncExitStack

    settings = make_settings()
    settings.calendar_source = "google"
    with pytest.raises(RuntimeError, match="GOOGLE_CLIENT_ID"):
        async with AsyncExitStack() as stack:
            await cli._open_calendar(settings, stack)


def test_main_disables_langsmith_upload(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGCHAIN_API_KEY", "ls-secret")
    assert cli.main(["run", "--date", "2026-12-14"]) == 0
    assert os.environ["LANGSMITH_TRACING"] == "false"
    assert "LANGCHAIN_API_KEY" not in os.environ


def test_google_auth_resolves_only_google_client_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.app.features.config.keychain import DictResolver
    from backend.app.features.config.settings import load_settings as real_load

    calls: list[str] = []

    class Logging(DictResolver):
        def resolve(self, service: str) -> str:
            calls.append(service)
            return super().resolve(service)

    resolver = Logging({"svc-client-secret": "cs"})

    def fake_load(**kw: Any) -> Any:
        refs = {
            "google_client_secret": "keychain:svc-client-secret",
            "google_refresh_token": "keychain:not-yet-created",
            "openrouter_api_key": "keychain:svc-or",
        }
        return real_load(resolver, _env_file=None, google_client_id="cid", **refs, **kw)

    flow: list[tuple[str, str]] = []
    monkeypatch.setattr(cli, "load_settings", fake_load)
    monkeypatch.setattr(
        "backend.app.features.calendar.auth_cli.run_google_auth",
        lambda cid, cs: flow.append((cid, cs)),
    )
    assert cli.main(["google-auth"]) == 0
    assert flow == [("cid", "cs")]
    assert calls == ["svc-client-secret"]


def _logging_load(
    monkeypatch: pytest.MonkeyPatch, source: str
) -> tuple[list[str], Callable[..., Any]]:
    from backend.app.features.config.keychain import DictResolver
    from backend.app.features.config.settings import load_settings as real_load

    calls: list[str] = []
    values = {f"svc-{n}": "v" for n in ("db", "or", "gid", "gs", "gr", "app", "sess")}

    class Logging(DictResolver):
        def resolve(self, service: str) -> str:
            calls.append(service)
            return super().resolve(service)

    def fake_load(**kw: Any) -> Any:
        refs = {
            "database_url": "keychain:svc-db",
            "openrouter_api_key": "keychain:svc-or",
            "google_client_id": "keychain:svc-gid",
            "google_client_secret": "keychain:svc-gs",
            "google_refresh_token": "keychain:svc-gr",
            "app_access_token": "keychain:svc-app",
            "session_secret": "keychain:svc-sess",
        }
        return real_load(Logging(values), _env_file=None, calendar_source=source, **refs, **kw)

    monkeypatch.setattr(cli, "load_settings", fake_load)
    return calls, fake_load


def test_serve_resolves_only_web_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    calls, _ = _logging_load(monkeypatch, "google")
    monkeypatch.setattr(cli, "_serve", lambda settings, port, host: None)
    assert cli.main(["serve"]) == 0
    assert sorted(calls) == ["svc-app", "svc-db", "svc-sess"]


def test_serve_refuses_non_loopback_host_outside_demo(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls, _ = _logging_load(monkeypatch, "fixture")
    served: list[str] = []
    monkeypatch.setattr(cli, "_serve", lambda settings, port, host: served.append(host))
    assert cli.main(["serve", "--host", "0.0.0.0"]) == 2  # noqa: S104
    assert "serve refused: non_loopback_host" in capsys.readouterr().err
    assert served == [] and calls == []  # refused before any secret is resolved
    # A loader that ignores `resolve` is still refused after loading.
    monkeypatch.setattr(cli, "load_settings", lambda **_: make_settings())
    assert cli.main(["serve", "--host", "localhost"]) == 2
    assert served == []


def test_serve_binds_any_host_in_demo_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.app.features.demo.guard import DEMO_ACCESS_TOKEN

    seen: dict[str, Any] = {}
    demo = Settings(  # type: ignore[call-arg]
        _env_file=None,
        demo_mode=True,
        database_url="postgresql+psycopg://briefing:briefing@db:5432/briefing_demo",
        app_access_token=SecretStr(DEMO_ACCESS_TOKEN),
    )
    monkeypatch.setattr(cli, "load_settings", lambda **_: demo)
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: seen.update(kw))
    assert cli.main(["serve", "--host", "0.0.0.0", "--port", "8000"]) == 0  # noqa: S104
    assert seen["host"] == "0.0.0.0"  # noqa: S104


def test_run_with_fixture_source_resolves_no_google_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls, _ = _logging_load(monkeypatch, "fixture")

    async def fake_run(*args: Any) -> int:
        return 0

    monkeypatch.setattr(cli, "_run", fake_run)
    assert cli.main(["run"]) == 0
    assert sorted(calls) == ["svc-db", "svc-or"]


def test_run_with_google_source_resolves_google_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    calls, _ = _logging_load(monkeypatch, "google")

    async def fake_run(*args: Any) -> int:
        return 0

    monkeypatch.setattr(cli, "_run", fake_run)
    assert cli.main(["run"]) == 0
    assert sorted(calls) == ["svc-db", "svc-gid", "svc-gr", "svc-gs", "svc-or"]


def test_run_exits_1_when_database_unavailable(
    env: Env,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.undo()  # real run_lock against an unreachable URL
    settings = make_settings().model_copy(
        update={"database_url": "postgresql+psycopg://u:secretpw@127.0.0.1:1/x"}
    )
    built: list[int] = []

    @asynccontextmanager
    async def build_deps(settings: Settings) -> AsyncIterator[cli.CliContext]:
        built.append(1)
        yield cli.CliContext(SimpleNamespace(), SimpleNamespace())  # type: ignore[arg-type]

    monkeypatch.setattr(cli, "load_settings", lambda **_: settings)
    monkeypatch.setattr(cli, "build_deps", build_deps)
    assert cli.main(["run"]) == 1
    captured = capsys.readouterr()
    assert "error: database_unavailable" in captured.err
    assert "Traceback" not in captured.err + captured.out
    for leak in ("secretpw", "127.0.0.1"):
        assert leak not in captured.err + captured.out
    assert built == []


def test_missing_fixture_is_not_reported_as_database_unavailable(
    env: Env,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Any,
) -> None:
    monkeypatch.undo()
    settings = make_settings().model_copy(
        update={"calendar_fixture_path": tmp_path / "missing.json"}
    )

    @asynccontextmanager
    async def run_lock(settings: Settings) -> AsyncIterator[bool]:
        yield True

    @asynccontextmanager
    async def open_runs(settings: Settings) -> AsyncIterator[cli.RunLookup]:
        yield FakeRuns(None)

    @asynccontextmanager
    async def build_deps(settings: Settings) -> AsyncIterator[cli.CliContext]:
        await cli._open_calendar(settings, AsyncExitStack())
        yield cli.CliContext(SimpleNamespace(), SimpleNamespace())  # type: ignore[arg-type]

    monkeypatch.setattr(cli, "load_settings", lambda **_: settings)
    monkeypatch.setattr(cli, "run_lock", run_lock)
    monkeypatch.setattr(cli, "open_runs", open_runs)
    monkeypatch.setattr(cli, "build_deps", build_deps)
    with pytest.raises(FileNotFoundError):
        cli.main(["run"])
    assert "database_unavailable" not in capsys.readouterr().err


@pytest.mark.parametrize(
    ("classifier", "judge", "message"),
    [
        (
            "openai/gpt-4o-mini:free",
            "a/judge",
            "LLM_CLASSIFIER_MODEL must not be in the briefing model chain",
        ),
        (
            "a/classifier",
            "openai/gpt-oss-120b",
            "LLM_JUDGE_MODEL must not be in the briefing model chain",
        ),
        ("a/model:free", "a/model", "LLM_CLASSIFIER_MODEL must differ from LLM_JUDGE_MODEL"),
    ],
)
def test_live_eval_refused_when_classifier_in_chain_or_equals_judge(
    classifier: str,
    judge: str,
    message: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    settings = make_settings()
    settings.llm_classifier_model = classifier
    settings.llm_judge_model = judge
    loads: list[dict[str, Any]] = []

    def load(**kwargs: Any) -> Settings:
        loads.append(kwargs)
        return settings

    def no_client(*args: object, **kwargs: object) -> None:
        raise AssertionError("an LLM client was built")

    monkeypatch.setattr(cli, "load_settings", load)
    monkeypatch.setattr("backend.app.features.llm.client.client_from_settings", no_client)
    monkeypatch.setattr("backend.app.features.evals.judge.client_from_settings", no_client)
    report = tmp_path / "report.json"

    assert cli.main(["eval", "--live", "--report", str(report)]) == 1

    # Settings were built once with no secret to resolve (no keychain lookup happened).
    assert loads == [{"resolve": ()}]
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.strip() == f"eval refused: {message}"
    assert not report.exists()


def test_live_eval_builds_one_client_per_role(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    settings = make_settings()
    settings.openrouter_api_key = SecretStr("k")
    built: list[tuple[list[str] | None, bool]] = []
    seen: list[Any] = []

    def client(
        _settings: Settings, models: list[str] | None = None, local_fallback: bool = True
    ) -> FakeLlm:
        built.append((models, local_fallback))
        return FakeLlm([])

    async def fake_run_evals(cases: list[Any], **kwargs: Any) -> EvalReport:
        seen.append(kwargs["llm_for"](cases[0]))
        return EvalReport(
            mode="live",
            models=[],
            judge_model=None,
            prompt_version="p",
            aggregate=1.0,
            all_cited=True,
            max_case_cost_usd=Decimal("0"),
            gate_active=True,
            judge_complete=True,
            passed=True,
            cost_usd=Decimal("0"),
            judge_cost_usd=Decimal("0"),
            cases=[],
        )

    monkeypatch.setattr(cli, "load_settings", lambda **_: settings)
    monkeypatch.setattr("backend.app.features.llm.client.client_from_settings", client)
    monkeypatch.setattr("backend.app.features.evals.judge.judge_from_settings", lambda _s: None)
    monkeypatch.setattr("backend.app.features.evals.runner.run_evals", fake_run_evals)

    assert cli.main(["eval", "--live", "--report", str(tmp_path / "r.json")]) == 0

    assert sorted(built, key=repr) == sorted(
        [
            (None, True),
            ([settings.llm_classifier_model], False),
            ([settings.llm_judge_model], False),
        ],
        key=repr,
    )
    assert isinstance(seen[0], RoleLlms)
    assert len({id(seen[0].briefing), id(seen[0].classifier), id(seen[0].judge)}) == 3


def test_serve_command_import_graph_has_no_model_or_google_client() -> None:
    """`serve` builds the app without importing the model client or the Google client."""
    import subprocess
    import sys

    code = (
        "import sys\n"
        "import backend.app.cli\n"
        "from backend.app.features.web.app import create_app\n"
        "from backend.app.features.web.testing import make_settings\n"
        "create_app(make_settings(), None)\n"
        "for name in ('openai', 'backend.app.features.llm.client',"
        " 'backend.app.features.calendar.google'):\n"
        "    print(name, name in sys.modules)\n"
    )
    out = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
        cwd=Path(__file__).resolve().parents[3],
        env={"PYTHONPATH": str(Path(__file__).resolve().parents[3]), "PATH": os.environ["PATH"]},
    )
    assert out.stdout.split("\n")[:3] == [
        "openai False",
        "backend.app.features.llm.client False",
        "backend.app.features.calendar.google False",
    ]


def _delivery_settings() -> Settings:
    return make_settings().model_copy(
        update={
            "delivery_channels": ["slack"],
            "slack_webhook_url": SecretStr("https://hooks.slack.com/services/T0/B0/not-real"),
        }
    )


@pytest.mark.parametrize(
    ("verdict", "kind"), [("allow", "briefing"), ("escalate", "notice"), ("block", None)]
)
def test_cli_delivers_by_verdict_after_persist(
    env: Env,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    verdict: str,
    kind: str | None,
) -> None:
    from backend.app.features.delivery import service as delivery_service
    from backend.app.features.delivery import store as delivery_store
    from backend.app.features.delivery.service import DeliveryResult

    calls: list[Any] = []

    async def fake_reconcile(maker: Any) -> int:
        calls.append("reconcile")
        return 0

    async def fake_deliver(maker: Any, run_id: uuid.UUID, channels: Any, *, kind: str) -> Any:
        calls.append((run_id, [c.name for c in channels], kind))
        return [DeliveryResult("slack", kind, "sent", attempts=1)]

    monkeypatch.setattr(cli, "load_settings", lambda **_: _delivery_settings())
    monkeypatch.setattr(delivery_store, "reconcile_orphans", fake_reconcile)
    monkeypatch.setattr(delivery_service, "deliver_for_run", fake_deliver)
    env.result = RunResult(RUN_ID, "succeeded", 3, [], verdict=verdict)
    assert cli.main(["run", "--date", "2026-12-14"]) == 0
    out = capsys.readouterr().out
    if kind is None:
        assert calls == [] and "delivery:" not in out
    else:
        assert calls == ["reconcile", (RUN_ID, ["slack"], kind)]  # orphans settled first
        assert f"delivery: slack {kind} sent" in out


def test_cli_delivery_failure_never_changes_exit_code(
    env: Env,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    from sqlalchemy.exc import OperationalError

    from backend.app.features.delivery import service as delivery_service
    from backend.app.features.delivery import store as delivery_store

    async def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("SECRET-MARKER delivery bug")

    async def db_down(maker: Any) -> int:
        raise OperationalError("SELECT", None, ConnectionError("down"))

    monkeypatch.setattr(cli, "load_settings", lambda **_: _delivery_settings())
    monkeypatch.setattr(delivery_store, "reconcile_orphans", db_down)
    monkeypatch.setattr(delivery_service, "deliver_for_run", broken)
    env.result = RunResult(RUN_ID, "succeeded", 3, [], verdict="allow")
    with caplog.at_level(logging.WARNING):
        assert cli.main(["run", "--date", "2026-12-14"]) == 0
    out = capsys.readouterr()
    assert "status: succeeded" in out.out
    assert "SECRET-MARKER" not in out.out + out.err + caplog.text
    assert "delivery_error" in caplog.text
    assert "delivery_reconcile_failed" in caplog.text  # a failed reconcile is logged, then on
    # A failed run delivers nothing, and delivery off never touches the delivery code.
    env.result = RunResult(RUN_ID, "failed", 0, [], error_code="x", verdict="allow")
    assert cli.main(["run", "--date", "2026-12-14"]) == 1
    monkeypatch.setattr(cli, "load_settings", lambda **_: make_settings())
    env.result = RunResult(RUN_ID, "succeeded", 3, [], verdict="allow")
    assert cli.main(["run", "--date", "2026-12-14"]) == 0

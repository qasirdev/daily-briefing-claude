"""Spec 019: the demo guard refuses anything that could reach a real resource."""

from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr
from starlette.middleware.sessions import SessionMiddleware

from backend.app import cli
from backend.app.features.config import settings as settings_module
from backend.app.features.config.keychain import DictResolver
from backend.app.features.config.settings import Settings
from backend.app.features.config.settings import load_settings as real_load
from backend.app.features.demo.guard import (
    DEMO_ACCESS_TOKEN,
    DEMO_DATABASE_NAME,
    OUTSIDE_DEMO_REFUSAL,
    DemoRefused,
    check_demo_settings,
)
from backend.app.features.web.app import create_app

DEMO_URL = f"postgresql+psycopg://briefing:briefing@db:5432/{DEMO_DATABASE_NAME}"


def demo_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "demo_mode": True,
        "database_url": DEMO_URL,
        "app_access_token": SecretStr(DEMO_ACCESS_TOKEN),
        "allowed_hosts": ["testserver"],
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


CASES: list[tuple[dict[str, Any], str]] = [
    ({"database_url": "keychain:svc-db"}, "keychain_ref"),
    ({"calendar_id": "keychain:svc-cal"}, "keychain_ref"),
    ({"allowed_hosts": ["keychain:svc-host"]}, "keychain_ref"),
    ({"openrouter_api_key": SecretStr("keychain:svc-or")}, "keychain_ref"),
    ({"openrouter_api_key": SecretStr("or-plain-value")}, "real_secret"),
    ({"google_client_id": "cid"}, "real_secret"),
    ({"google_client_secret": SecretStr("gs")}, "real_secret"),
    ({"google_refresh_token": SecretStr("gr")}, "real_secret"),
    ({"smtp_password": SecretStr("pw")}, "real_secret"),
    (
        {"slack_webhook_url": SecretStr("https://hooks.slack.com/services/T0/B0/not-real")},
        "real_secret",
    ),
    ({"session_secret": SecretStr("s" * 32)}, "real_secret"),
    ({"app_access_token": SecretStr("another-token-0123456789")}, "real_secret"),
    ({"calendar_source": "google"}, "google_calendar"),
    (
        {
            "delivery_channels": ["email"],
            "smtp_host": "smtp.example.com",
            "delivery_email_from": "from@example.com",
            "delivery_email_to": "to@example.com",
        },
        "delivery_enabled",
    ),
    (
        {"database_url": "postgresql+psycopg://briefing:briefing@db:5432/briefing"},
        "not_demo_database",
    ),
    ({"database_url": "postgresql+psycopg://briefing:briefing@db:5432/"}, "not_demo_database"),
]


@pytest.mark.parametrize(("overrides", "code"), CASES)
def test_demo_refuses_real_secrets_google_delivery_or_non_demo_db(
    overrides: dict[str, Any], code: str
) -> None:
    check_demo_settings(demo_settings())  # the clean demo settings pass
    with pytest.raises(DemoRefused) as caught:
        check_demo_settings(demo_settings(**overrides))
    assert caught.value.code == code
    assert str(caught.value) == code  # a fixed code: the message never echoes a value


@pytest.mark.parametrize(
    "query",
    [
        "dbname=briefing",
        "DBNAME=briefing",
        "service=owner",
        "Service=owner",
        "servicefile=/tmp/pg_service.conf",
        "options=-csearch_path%3Dother",
        "connect_timeout=5&dbname=briefing",
    ],
)
def test_demo_guard_refuses_database_overrides_in_the_url_query(query: str) -> None:
    with pytest.raises(DemoRefused) as caught:
        check_demo_settings(demo_settings(database_url=f"{DEMO_URL}?{query}"))
    assert caught.value.code == "not_demo_database"
    assert str(caught.value) == "not_demo_database"


def test_demo_guard_accepts_a_plain_connect_timeout_query() -> None:
    check_demo_settings(demo_settings(database_url=f"{DEMO_URL}?connect_timeout=5"))


def test_demo_token_refused_outside_demo_mode(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    normal = demo_settings(demo_mode=False, session_secret=SecretStr("s" * 32))
    with pytest.raises(RuntimeError) as caught:
        create_app(normal, None)
    assert str(caught.value) == OUTSIDE_DEMO_REFUSAL
    assert DEMO_ACCESS_TOKEN not in str(caught.value)
    served: list[str] = []
    monkeypatch.setattr(cli, "load_settings", lambda **_: normal)
    monkeypatch.setattr(cli, "_serve", lambda settings, port, host: served.append(host))
    assert cli.main(["serve"]) == 2
    assert "serve refused: demo_token_outside_demo" in capsys.readouterr().err
    assert served == []


def test_demo_guard_checks_keychain_refs_before_anything_else() -> None:
    settings = demo_settings(
        openrouter_api_key=SecretStr("keychain:svc-or"), calendar_source="google"
    )
    with pytest.raises(DemoRefused) as caught:
        check_demo_settings(settings)
    assert caught.value.code == "keychain_ref"


def test_demo_guard_runs_in_create_app() -> None:
    with pytest.raises(DemoRefused) as caught:
        create_app(demo_settings(session_secret=SecretStr("s" * 32)), None)
    assert caught.value.code == "real_secret"
    with pytest.raises(DemoRefused) as caught:
        create_app(demo_settings(database_url=DEMO_URL.replace("briefing_demo", "x")), None)
    assert caught.value.code == "not_demo_database"


def test_demo_app_generates_its_own_session_secret() -> None:
    first = create_app(demo_settings(), None)
    second = create_app(demo_settings(), None)
    keys: list[str] = []
    for app in (first, second):
        session = next(m for m in app.user_middleware if m.cls == SessionMiddleware)  # type: ignore[comparison-overlap]
        keys.append(str(session.kwargs["secret_key"]))
    assert all(len(key) >= 32 for key in keys)
    assert keys[0] != keys[1]


def test_demo_ignores_memory_dir_setting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    configured = tmp_path / "owner-memory"
    assert demo_settings(memory_dir=str(configured)).memory_path() == Path(
        settings_module.DEMO_MEMORY_DIR
    )
    demo_dir = tmp_path / "demo-memory"
    monkeypatch.setattr(settings_module, "DEMO_MEMORY_DIR", str(demo_dir))
    app = create_app(demo_settings(memory_dir=str(configured)), None)
    assert app.state.memory.directory == demo_dir
    normal = demo_settings(demo_mode=False, memory_dir=str(configured))
    assert normal.memory_path() == configured


def _logging_loader(monkeypatch: pytest.MonkeyPatch, **refs: Any) -> list[str]:
    """Patch the CLI loader with the real one and a resolver that records every lookup."""
    calls: list[str] = []

    class Logging(DictResolver):
        def resolve(self, service: str) -> str:
            calls.append(service)
            return super().resolve(service)

    def fake_load(**kw: Any) -> Settings:
        values: dict[str, Any] = {
            "demo_mode": True,
            "database_url": DEMO_URL,
            "app_access_token": DEMO_ACCESS_TOKEN,
            **refs,
        }
        return real_load(Logging({"svc-any": "v"}), _env_file=None, **values, **kw)

    monkeypatch.setattr(cli, "load_settings", fake_load)
    return calls


@pytest.mark.parametrize("argv", [["demo", "seed"], ["demo", "run"], ["serve"], ["migrate"]])
def test_demo_commands_resolve_no_secrets(
    argv: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ran: list[str] = []

    async def fake_seed(settings: Settings) -> int:
        ran.append("seed")
        return 0

    async def fake_demo_run(settings: Settings, today: Any) -> int:
        ran.append("run")
        return 0

    monkeypatch.setattr(cli, "_demo_seed", fake_seed)
    monkeypatch.setattr(cli, "_demo_run", fake_demo_run)
    monkeypatch.setattr(cli, "_serve", lambda settings, port, host: ran.append("serve"))
    monkeypatch.setattr(cli, "_migrate", lambda: ran.append("migrate"))

    async def demo_database(settings: Settings, expected_db: str = DEMO_DATABASE_NAME) -> None:
        return None  # the server-side check has its own tests

    monkeypatch.setattr(cli, "_check_demo_database", demo_database)
    calls = _logging_loader(monkeypatch)
    assert cli.main(argv) == 0
    assert calls == []
    assert len(ran) == 1
    # A keychain reference anywhere refuses the command before any lookup or work.
    ran.clear()
    calls = _logging_loader(monkeypatch, session_secret="keychain:svc-any")  # noqa: S106
    assert cli.main(argv) == 2
    assert calls == [] and ran == []
    assert "demo refused: keychain_ref" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [["demo", "seed"], ["demo", "run"]])
def test_demo_commands_refuse_without_demo_mode(
    argv: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _logging_loader(monkeypatch, demo_mode=False)
    assert cli.main(argv) == 2
    assert "demo refused: demo_mode_off" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [["demo", "seed"], ["demo", "run"]])
def test_demo_mode_off_is_reported_before_the_guard(
    argv: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    # The owner's real env file holds keychain references; without DEMO_MODE the cause is
    # `demo_mode_off`, reported before the guard runs, and no reference is ever looked up.
    env_file = tmp_path / "owner.env"
    env_file.write_text(
        "OPENROUTER_API_KEY=keychain:fake-openrouter\nSESSION_SECRET=keychain:fake-session\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("DEMO_MODE", raising=False)

    class NeverCalled(DictResolver):
        def resolve(self, service: str) -> str:
            raise AssertionError("the resolver was called")

    def owner_load(**kw: Any) -> Settings:
        return real_load(NeverCalled({}), _env_file=env_file, **kw)

    monkeypatch.setattr(cli, "load_settings", owner_load)
    assert cli.main(argv) == 2
    err = capsys.readouterr().err
    assert "demo refused: demo_mode_off" in err
    assert "keychain_ref" not in err  # the guard would have refused on the references


class _NamedSession:
    """Answers `SELECT current_database()` with a fixed name; nothing else is reached."""

    def __init__(self, name: str) -> None:
        self.name = name

    async def __aenter__(self) -> "_NamedSession":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def scalar(self, statement: Any) -> str:
        assert "current_database()" in str(statement)
        return self.name


async def test_demo_app_refuses_to_start_unless_the_server_database_is_briefing_demo() -> None:
    app = create_app(demo_settings(), lambda: _NamedSession("briefing"))  # type: ignore[arg-type]
    with pytest.raises(DemoRefused) as caught:
        async with app.router.lifespan_context(app):
            raise AssertionError("the app started")
    assert caught.value.code == "not_demo_database"


def test_demo_migrate_checks_the_server_database_before_upgrading(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    order: list[str] = []

    async def wrong_database(settings: Settings, expected_db: str = DEMO_DATABASE_NAME) -> None:
        order.append(f"check:{expected_db}")
        raise DemoRefused("not_demo_database")

    monkeypatch.setattr(cli, "_check_demo_database", wrong_database)
    monkeypatch.setattr(cli, "_migrate", lambda: order.append("migrate"))
    _logging_loader(monkeypatch)
    assert cli.main(["migrate"]) == 2
    assert order == [f"check:{DEMO_DATABASE_NAME}"]  # refused before any upgrade
    assert "demo refused: not_demo_database" in capsys.readouterr().err

    async def right_database(settings: Settings, expected_db: str = DEMO_DATABASE_NAME) -> None:
        order.append("check")

    order.clear()
    monkeypatch.setattr(cli, "_check_demo_database", right_database)
    assert cli.main(["migrate"]) == 0
    assert order == ["check", "migrate"]
    order.clear()
    _logging_loader(monkeypatch, demo_mode=False)
    assert cli.main(["migrate"]) == 0
    assert order == ["migrate"]  # outside demo mode no demo check runs


NON_DEMO_COMMANDS = [
    (["run"], "run"),
    (["feedback", "export"], "feedback export"),
    (["google-auth"], "google-auth"),
    (["eval", "--live"], "eval --live"),
]


@pytest.mark.parametrize(("argv", "name"), NON_DEMO_COMMANDS)
def test_non_demo_commands_refused_in_demo_mode(
    argv: list[str],
    name: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    def no_work(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the command did work")

    for target in ("_run", "_feedback_export", "_eval"):
        monkeypatch.setattr(cli, target, no_work)
    monkeypatch.setattr("backend.app.features.calendar.auth_cli.run_google_auth", no_work)
    # A reference in every secret field: none may be looked up before the refusal.
    refs = ("openrouter_api_key", "google_client_id", "google_client_secret")
    calls = _logging_loader(monkeypatch, **dict.fromkeys(refs, "keychain:svc-any"))
    report = tmp_path / "r.json"
    full = [*argv, "--report", str(report)] if argv[0] == "eval" else argv
    assert cli.main(full) == 2
    assert capsys.readouterr().err.strip() == f"{name} refused: demo_mode"
    assert calls == []
    # A loader that ignores `resolve` is refused after loading, still before any work.
    monkeypatch.setattr(cli, "load_settings", lambda **_: demo_settings())
    assert cli.main(full) == 2
    assert capsys.readouterr().err.strip() == f"{name} refused: demo_mode"
    assert not report.exists()


def test_demo_migrate_checks_the_url_alembic_will_migrate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    checked: list[str] = []

    async def record(settings: Settings, expected_db: str = DEMO_DATABASE_NAME) -> None:
        checked.append(settings.database_url)

    monkeypatch.setattr(cli, "_check_demo_database", record)
    monkeypatch.setattr(cli, "_migrate", lambda: None)
    _logging_loader(monkeypatch)
    other = "postgresql+psycopg://u:p@elsewhere:5432/other_db"
    monkeypatch.setenv("TEST_DATABASE_URL", other)  # env.py would migrate this one
    assert cli.main(["migrate"]) == 0
    monkeypatch.delenv("TEST_DATABASE_URL")
    assert cli.main(["migrate"]) == 0
    assert checked == [other, DEMO_URL]

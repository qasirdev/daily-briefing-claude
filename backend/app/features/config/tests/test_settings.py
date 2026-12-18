from datetime import time
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from backend.app.features.config.keychain import DictResolver, SecretNotFoundError
from backend.app.features.config.settings import (
    Settings,
    load_database_url,
    load_settings,
    same_model,
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)


def test_defaults() -> None:
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.briefing_at == time(9, 0)
    assert s.briefing_tz == "Europe/London"
    assert s.models_chain() == ["openai/gpt-oss-120b", "openai/gpt-4o-mini"]


def test_run_limit_defaults() -> None:
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.run_max_llm_calls == 10
    assert s.run_max_cost_usd == Decimal("0.05")
    assert s.run_timeout_s == 300.0
    assert s.llm_max_output_tokens == 1500


def test_models_csv_parsed_and_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_OPENROUTER_MODELS", "a, b ,c")
    assert Settings(_env_file=None).models_chain() == ["a", "b", "c"]  # type: ignore[call-arg]
    monkeypatch.setenv("LLM_OPENROUTER_MODELS", "a,b,c,d")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)  # type: ignore[call-arg]


def test_allowed_hosts_csv_parsed(monkeypatch: pytest.MonkeyPatch) -> None:
    assert Settings(_env_file=None).allowed_hosts == ["127.0.0.1", "localhost"]  # type: ignore[call-arg]
    monkeypatch.setenv("ALLOWED_HOSTS", "a.test, b.test ,")
    assert Settings(_env_file=None).allowed_hosts == ["a.test", "b.test"]  # type: ignore[call-arg]


def test_empty_models_uses_primary(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_OPENROUTER_MODELS", "")
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.models_chain() == [s.llm_primary_model]


def test_keychain_refs_resolved(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "keychain:k1")
    s = load_settings(DictResolver({"k1": "sk-test"}), _env_file=None)
    assert s.openrouter_api_key is not None
    assert s.openrouter_api_key.get_secret_value() == "sk-test"


def test_plain_values_untouched(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-plain")
    monkeypatch.setenv("CALENDAR_ID", "me@example.com")
    s = load_settings(DictResolver({}), _env_file=None)
    assert s.openrouter_api_key is not None
    assert s.openrouter_api_key.get_secret_value() == "sk-plain"
    assert s.calendar_id == "me@example.com"


def test_repr_hides_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "keychain:k1")
    s = load_settings(DictResolver({"k1": "sk-test"}), _env_file=None)
    assert "sk-test" not in repr(s)


def test_missing_ref_names_the_field(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "keychain:absent")
    with pytest.raises(SecretNotFoundError) as err:
        load_settings(DictResolver({"other": "sk-test"}), _env_file=None)
    assert "openrouter_api_key" in str(err.value)
    assert "absent" in str(err.value)
    assert "sk-test" not in str(err.value)


def test_plain_str_field_resolved_via_ref(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "keychain:db")
    s = load_settings(DictResolver({"db": "postgresql://x"}), _env_file=None)
    assert s.database_url == "postgresql://x"


class LoggingResolver(DictResolver):
    def __init__(self, values: dict[str, str]) -> None:
        super().__init__(values)
        self.calls: list[str] = []

    def resolve(self, service: str) -> str:
        self.calls.append(service)
        return super().resolve(service)


def test_resolve_subset_looks_up_only_requested_services() -> None:
    resolver = LoggingResolver({"svc-secret": "s3cret"})
    refs = {
        "google_client_secret": "keychain:svc-secret",
        "google_refresh_token": "keychain:svc-refresh",
        "openrouter_api_key": "keychain:svc-or",
        "app_access_token": "keychain:svc-app",
    }
    s = load_settings(resolver, resolve=["google_client_secret"], _env_file=None, **refs)
    assert resolver.calls == ["svc-secret"]
    assert s.google_client_secret is not None
    assert s.google_client_secret.get_secret_value() == "s3cret"
    # Unrequested secret refs are never usable: the raw reference does not survive.
    assert s.google_refresh_token is None
    assert s.openrouter_api_key is None
    assert s.app_access_token is None


def test_resolve_none_resolves_everything() -> None:
    resolver = LoggingResolver({"a": "1", "b": "2"})
    refs = {"google_client_secret": "keychain:a", "google_refresh_token": "keychain:b"}
    s = load_settings(resolver, _env_file=None, **refs)
    assert sorted(resolver.calls) == ["a", "b"]
    assert s.google_refresh_token is not None


def test_unknown_resolve_name_is_refused() -> None:
    with pytest.raises(ValueError, match="google_client_secrt"):
        load_settings(LoggingResolver({}), resolve=["google_client_secrt"], _env_file=None)


def test_resolve_may_depend_on_the_built_settings() -> None:
    resolver = LoggingResolver({"a": "1"})
    refs = {"openrouter_api_key": "keychain:a", "google_client_secret": "keychain:b"}
    load_settings(
        resolver,
        resolve=lambda s: ["openrouter_api_key"] if s.calendar_source == "fixture" else [],
        _env_file=None,
        **refs,
    )
    assert resolver.calls == ["a"]


def test_load_database_url_resolves_only_the_database() -> None:
    resolver = LoggingResolver({"db": "postgresql+psycopg://u:p@h/d"})
    refs = {"database_url": "keychain:db", "openrouter_api_key": "keychain:or"}
    assert load_database_url(resolver, _env_file=None, **refs) == "postgresql+psycopg://u:p@h/d"
    assert resolver.calls == ["db"]


def test_classifier_default_and_model_checks() -> None:
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.llm_classifier_model == "google/gemini-2.5-flash-lite"
    assert not s.in_briefing_chain(s.llm_classifier_model)
    chained = Settings(  # type: ignore[call-arg]
        _env_file=None, llm_openrouter_models=["google/gemini-2.5-flash-lite:free"]
    )
    assert chained.in_briefing_chain("google/gemini-2.5-flash-lite")
    assert same_model("a/b:free", "a/b")
    assert not same_model("a/b", "a/c")


def test_default_memory_dir_outside_repo() -> None:
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.memory_dir == "~/.daily-briefing/memory"
    path = s.memory_path()
    assert path.is_absolute()
    assert path == Path.home() / ".daily-briefing" / "memory"
    assert Path(__file__).resolve().parents[5] not in path.parents

from datetime import time

import pytest
from pydantic import ValidationError

from backend.app.features.config.keychain import DictResolver, SecretNotFoundError
from backend.app.features.config.settings import Settings, load_settings


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)


def test_defaults() -> None:
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.briefing_at == time(9, 0)
    assert s.briefing_tz == "Europe/London"
    assert s.models_chain() == ["openai/gpt-oss-120b", "openai/gpt-4o-mini"]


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

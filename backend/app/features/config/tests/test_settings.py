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


HOOK = "https://hooks.slack.com/services/T000/B000/not-a-real-hook"
EMAIL_OK = {
    "smtp_host": "smtp.example.com",
    "delivery_email_from": "briefing@example.com",
    "delivery_email_to": "me@example.com",
}


def test_delivery_off_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.app.features.delivery.channels import delivery_secrets

    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.delivery_channels == []
    assert s.smtp_port == 465
    assert (s.smtp_host, s.smtp_password, s.slack_webhook_url, s.delivery_email_to) == (
        None,
        None,
        None,
        None,
    )
    assert delivery_secrets(s) == []
    monkeypatch.setenv("DELIVERY_CHANNELS", "")
    assert Settings(_env_file=None).delivery_channels == []  # type: ignore[call-arg]
    monkeypatch.setenv("DELIVERY_CHANNELS", "slack, email ,slack")
    monkeypatch.setenv("SLACK_WEBHOOK_URL", "keychain:daily-briefing-slack-webhook")
    for name, value in EMAIL_OK.items():
        monkeypatch.setenv(name.upper(), value)
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.delivery_channels == ["slack", "email"]  # trimmed, de-duplicated, in order
    assert delivery_secrets(s) == ["smtp_password", "slack_webhook_url"]
    monkeypatch.setenv("DELIVERY_CHANNELS", "fax")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)  # type: ignore[call-arg]
    monkeypatch.setenv("DELIVERY_CHANNELS", "email")
    monkeypatch.setenv("SMTP_PORT", "25")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)  # type: ignore[call-arg]


def test_delivery_email_requires_single_recipient() -> None:
    ok = Settings(_env_file=None, delivery_channels=["email"], **EMAIL_OK)  # type: ignore[call-arg,arg-type]
    assert ok.delivery_email_to == "me@example.com"
    for bad in (
        "me@example.com,you@example.com",
        "me@example.com;you@example.com",
        "me@example.com you@example.com",
        "me@exa\tmple.com",
        "me@example.com\nBcc: x@example.com",
        "not-an-address",
        "a@b@example.com",
    ):
        with pytest.raises(ValidationError, match="exactly one address") as caught:
            Settings(_env_file=None, **{**EMAIL_OK, "delivery_email_to": bad})  # type: ignore[call-arg,arg-type]
        assert "example.com" not in str(caught.value)  # the input never appears in errors
    with pytest.raises(ValidationError, match="SMTP_HOST, DELIVERY_EMAIL_TO"):
        Settings(  # type: ignore[call-arg]
            _env_file=None, delivery_channels=["email"], delivery_email_from="b@example.com"
        )
    with pytest.raises(ValidationError, match="SMTP_PASSWORD"):
        Settings(  # type: ignore[call-arg]
            _env_file=None,
            delivery_channels=["email"],
            smtp_username="owner",
            **EMAIL_OK,  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError, match="SLACK_WEBHOOK_URL"):
        Settings(_env_file=None, delivery_channels=["slack"])  # type: ignore[call-arg]
    with pytest.raises(ValidationError, match="https://hooks.slack.com/") as caught:
        Settings(_env_file=None, slack_webhook_url="https://evil.example/x")  # type: ignore[call-arg,arg-type]
    assert "evil" not in str(caught.value)
    for hook in (HOOK, "keychain:daily-briefing-slack-webhook"):
        s = Settings(_env_file=None, delivery_channels=["slack"], slack_webhook_url=hook)  # type: ignore[call-arg,arg-type]
        assert s.slack_webhook_url is not None
    # Settings still load when a channel's fields are missing but the channel is off.
    assert Settings(_env_file=None, smtp_username="owner").delivery_channels == []  # type: ignore[call-arg]


def test_delivery_secrets_are_keychain_refs_in_example() -> None:
    example = Path(__file__).resolve().parents[5] / ".env.example"
    values: dict[str, str] = {}
    for line in example.read_text(encoding="utf-8").splitlines():
        entry = line.removeprefix("# ").strip()
        if "=" in entry and entry.split("=", 1)[0].isupper():
            name, value = entry.split("=", 1)
            values.setdefault(name, value)
    assert values["SMTP_PASSWORD"] == "keychain:daily-briefing-smtp"  # noqa: S105 - a reference
    assert values["SLACK_WEBHOOK_URL"] == "keychain:daily-briefing-slack-webhook"
    assert values["DELIVERY_CHANNELS"] == ""  # off by default
    for name in ("SMTP_HOST", "SMTP_PORT", "SMTP_USERNAME", "DELIVERY_EMAIL_FROM"):
        assert name in values
    assert "DELIVERY_EMAIL_TO" in values
    text = example.read_text(encoding="utf-8")
    assert "hooks.slack.com/services/" not in text  # never a real webhook


DELIVERY_STRINGS = (
    "SMTP_HOST",
    "SMTP_USERNAME",
    "SMTP_PASSWORD",
    "DELIVERY_EMAIL_FROM",
    "DELIVERY_EMAIL_TO",
    "SLACK_WEBHOOK_URL",
)


def test_empty_delivery_values_count_as_unset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from backend.app.features.delivery.channels import delivery_secrets

    # The `.env.example` delivery block uncommented as is: empty values plus the two references.
    example = Path(__file__).resolve().parents[5] / ".env.example"
    block = example.read_text(encoding="utf-8").split("# Delivery of the published briefing", 1)[1]
    lines = [
        line.removeprefix("# ")
        for line in block.splitlines()
        if line.removeprefix("# ").split("=", 1)[0] in {*DELIVERY_STRINGS, "DELIVERY_CHANNELS"}
    ]
    assert "SMTP_HOST=" in lines and "DELIVERY_EMAIL_FROM=" in lines
    env_file = tmp_path / "uncommented.env"
    env_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    s = Settings(_env_file=env_file)  # type: ignore[call-arg]
    assert s.delivery_channels == []
    for name in ("SMTP_HOST", "SMTP_USERNAME", "DELIVERY_EMAIL_FROM", "DELIVERY_EMAIL_TO"):
        assert getattr(s, name.lower()) is None, name
    assert delivery_secrets(s) == []
    # Every optional delivery string, empty, is unset: it neither fails to load nor counts as set.
    for name in DELIVERY_STRINGS:
        monkeypatch.setenv(name, "")
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert [getattr(s, name.lower()) for name in DELIVERY_STRINGS] == [None] * 6
    monkeypatch.setenv("DELIVERY_CHANNELS", "email,slack")
    with pytest.raises(ValidationError, match="SMTP_HOST, DELIVERY_EMAIL_FROM, DELIVERY_EMAIL_TO"):
        Settings(_env_file=None)  # type: ignore[call-arg]
    for name, value in EMAIL_OK.items():
        monkeypatch.setenv(name.upper(), value)
    monkeypatch.setenv("SMTP_USERNAME", "owner")
    with pytest.raises(ValidationError, match="SMTP_USERNAME is set, so set SMTP_PASSWORD"):
        Settings(_env_file=None)  # type: ignore[call-arg]
    monkeypatch.setenv("SMTP_USERNAME", "")
    with pytest.raises(ValidationError, match="slack, so set SLACK_WEBHOOK_URL"):
        Settings(_env_file=None)  # type: ignore[call-arg]

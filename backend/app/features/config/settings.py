"""Typed app settings. Secrets arrive as `keychain:<service>` references (rule 12)."""

from collections.abc import Callable, Collection
from datetime import time
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal, get_args

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from backend.app.features.config.keychain import (
    REF_PREFIX,
    KeychainResolver,
    SecretNotFoundError,
    SecretResolver,
    is_ref,
)

MAX_CHAIN_MODELS = 3
SLACK_WEBHOOK_PREFIX = "https://hooks.slack.com/"
DeliveryChannel = Literal["email", "slack"]
# Demo mode's preferences directory: a constant, never `MEMORY_DIR` (spec 019).
DEMO_MEMORY_DIR = "/var/lib/briefing-demo/memory"


def same_model(a: str, b: str) -> bool:
    """Compare two model ids, ignoring a `:free` suffix on either side."""
    return a.removesuffix(":free") == b.removesuffix(":free")


class Settings(BaseSettings):
    # Errors never echo an input value: a misconfigured secret must not reach a log (rule 12).
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    database_url: str = "postgresql+psycopg://briefing:briefing@localhost:54329/briefing"

    openrouter_api_key: SecretStr | None = None
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    llm_openrouter_models: Annotated[list[str], NoDecode] = [
        "openai/gpt-oss-120b",
        "openai/gpt-4o-mini",
    ]
    llm_openrouter_route: str = "fallback"
    llm_primary_model: str = "openai/gpt-oss-120b"
    local_llm_enabled: bool = False
    local_llm_base_url: str = "http://localhost:8080/v1"
    llm_fallback_model: str = "local/llama-3-8b"
    llm_judge_model: str = "anthropic/claude-haiku-5.5"
    llm_classifier_model: str = "google/gemini-2.5-flash-lite"
    llm_timeout_s: float = 60.0
    llm_max_output_tokens: int = Field(default=1500, ge=1)
    openrouter_data_collection: Literal["allow", "deny"] = "deny"

    # Per-run limits: a run that hits one stops (spec 009).
    run_max_llm_calls: int = Field(default=10, ge=1)
    run_max_cost_usd: Decimal = Field(default=Decimal("0.05"), gt=0)
    run_timeout_s: float = Field(default=300.0, gt=0)

    google_client_id: str | None = None
    google_client_secret: SecretStr | None = None
    google_refresh_token: SecretStr | None = None
    calendar_id: str = "primary"
    calendar_source: Literal["google", "fixture"] = "fixture"
    calendar_fixture_path: str = "backend/app/features/calendar/fixtures/demo.yaml"

    # Outside the repo and never committed (spec 015).
    memory_dir: str = "~/.daily-briefing/memory"

    briefing_tz: str = "Europe/London"
    briefing_at: time = time(9, 0)

    app_access_token: SecretStr | None = None
    session_secret: SecretStr | None = None
    allowed_hosts: Annotated[list[str], NoDecode] = ["127.0.0.1", "localhost"]

    # Delivery of the published briefing (spec 017). Off unless channels are listed.
    delivery_channels: Annotated[list[DeliveryChannel], NoDecode] = []
    smtp_host: str | None = None
    smtp_port: Literal[465, 587] = 465
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    delivery_email_from: str | None = None
    delivery_email_to: str | None = None
    slack_webhook_url: SecretStr | None = None

    # Offline demo with invented data (spec 019); `demo.guard` refuses real resources.
    demo_mode: bool = False

    @field_validator("llm_openrouter_models", "allowed_hosts", "delivery_channels", mode="before")
    @classmethod
    def _split_csv(cls, value: Any) -> Any:
        if isinstance(value, str):
            value = [part.strip() for part in value.split(",") if part.strip()]
        return value

    @field_validator("llm_openrouter_models")
    @classmethod
    def _cap_models(cls, value: list[str]) -> list[str]:
        if len(value) > MAX_CHAIN_MODELS:
            raise ValueError(f"at most {MAX_CHAIN_MODELS} models allowed")
        return value

    @field_validator("delivery_channels")
    @classmethod
    def _unique_channels(cls, value: list[DeliveryChannel]) -> list[DeliveryChannel]:
        return list(dict.fromkeys(value))

    @field_validator(
        "smtp_host",
        "smtp_username",
        "smtp_password",
        "delivery_email_from",
        "delivery_email_to",
        "slack_webhook_url",
        mode="before",
    )
    @classmethod
    def _empty_is_unset(cls, value: Any) -> Any:
        """An empty value (an uncommented `.env.example` line) is unset, never "configured"."""
        if value == "":
            return None
        return value

    @field_validator("delivery_email_from", "delivery_email_to")
    @classmethod
    def _single_address(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if (
            value.count("@") != 1
            or any(c in value for c in ",;")
            or any(c.isspace() for c in value)
        ):
            raise ValueError("must be exactly one address")
        return value

    @field_validator("slack_webhook_url")
    @classmethod
    def _slack_webhook(cls, value: SecretStr | None) -> SecretStr | None:
        raw = value.get_secret_value() if value is not None else None
        if raw is not None and not is_ref(raw) and not raw.startswith(SLACK_WEBHOOK_PREFIX):
            raise ValueError(f"SLACK_WEBHOOK_URL must start with {SLACK_WEBHOOK_PREFIX}")
        return value

    @model_validator(mode="after")
    def _enabled_channels_configured(self) -> "Settings":
        """Only enabled channels are checked, so settings load with delivery off."""
        if "email" in self.delivery_channels:
            fields = ("smtp_host", "delivery_email_from", "delivery_email_to")
            missing = [name.upper() for name in fields if getattr(self, name) is None]
            if missing:
                raise ValueError(f"DELIVERY_CHANNELS has email, so set {', '.join(missing)}")
        if self.smtp_username is not None and "email" in self.delivery_channels:
            if self.smtp_password is None:
                raise ValueError("SMTP_USERNAME is set, so set SMTP_PASSWORD")
        if "slack" in self.delivery_channels and self.slack_webhook_url is None:
            raise ValueError("DELIVERY_CHANNELS has slack, so set SLACK_WEBHOOK_URL")
        return self

    def memory_path(self) -> Path:
        """`MEMORY_DIR`, or `DEMO_MEMORY_DIR` in demo mode, so a demo never touches real files."""
        if self.demo_mode:
            return Path(DEMO_MEMORY_DIR)
        return Path(self.memory_dir).expanduser()

    def models_chain(self) -> list[str]:
        return list(self.llm_openrouter_models) or [self.llm_primary_model]

    def in_briefing_chain(self, model: str) -> bool:
        return any(same_model(model, m) for m in self.models_chain())


def _nullable(name: str) -> bool:
    return type(None) in get_args(Settings.model_fields[name].annotation)


def load_settings(
    resolver: SecretResolver | None = None,
    resolve: Collection[str] | Callable[[Settings], Collection[str]] | None = None,
    **overrides: Any,
) -> Settings:
    """Build Settings, then replace `keychain:` references with their secrets.

    With `resolve` (field names), only those references are looked up (least privilege,
    rule 12). Any other reference is dropped to None when the field allows it, so it
    cannot be used by mistake; a non-nullable field keeps its raw reference string, so the
    command must not use it. `resolve` may be a function of the built (unresolved) settings.
    An unknown field name raises ValueError.
    """
    active = resolver if resolver is not None else KeychainResolver()
    settings = Settings(**overrides)
    wanted = resolve(settings) if callable(resolve) else resolve
    if wanted is not None:
        unknown = sorted(set(wanted) - set(Settings.model_fields))
        if unknown:
            raise ValueError(f"unknown settings in resolve: {', '.join(unknown)}")
    for name in Settings.model_fields:
        value = getattr(settings, name)
        is_secret = isinstance(value, SecretStr)
        raw = value.get_secret_value() if isinstance(value, SecretStr) else value
        if not (isinstance(raw, str) and is_ref(raw)):
            continue
        if wanted is not None and name not in wanted:
            if _nullable(name):
                setattr(settings, name, None)
            continue
        service = raw[len(REF_PREFIX) :]
        try:
            resolved = active.resolve(service)
        except (ValueError, SecretNotFoundError) as exc:
            raise SecretNotFoundError(
                f"cannot resolve setting {name} from keychain service {service!r}"
            ) from exc
        setattr(settings, name, SecretStr(resolved) if is_secret else resolved)
    return settings


def load_database_url(resolver: SecretResolver | None = None, **overrides: Any) -> str:
    """Only the database URL, for migrations (no other secret is looked up)."""
    return load_settings(resolver, resolve=["database_url"], **overrides).database_url

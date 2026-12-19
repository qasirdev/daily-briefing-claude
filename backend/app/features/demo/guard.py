"""Demo mode refuses to start near anything real (spec 019).

`check_demo_settings` runs first in every demo command, in `serve`/`migrate` with
`DEMO_MODE=true`, and in `create_app` when `demo_mode` is set. It imports only settings, so
the web process stays free of model and Google clients.
"""

from typing import Literal

from pydantic import SecretStr
from sqlalchemy.engine import make_url

from backend.app.features.config.keychain import is_ref
from backend.app.features.config.settings import Settings

# Code constants, never settings: an environment variable cannot widen the demo.
DEMO_DATABASE_NAME = "briefing_demo"
# Documented and public: it opens only invented data on a 127.0.0.1-bound demo database.
DEMO_ACCESS_TOKEN = "demo-access-token-not-a-secret"  # noqa: S105
REAL_SECRET_FIELDS = (
    "openrouter_api_key",
    "google_client_id",
    "google_client_secret",
    "google_refresh_token",
    "smtp_password",
    "slack_webhook_url",
    "session_secret",
)

RefusalCode = Literal[
    "keychain_ref", "real_secret", "google_calendar", "delivery_enabled", "not_demo_database"
]


class DemoRefused(Exception):
    """Demo mode would touch a real resource. The message is the fixed code, never a value."""

    def __init__(self, code: RefusalCode) -> None:
        super().__init__(code)
        self.code: RefusalCode = code


def _raw(value: object) -> object:
    return value.get_secret_value() if isinstance(value, SecretStr) else value


def _has_ref(value: object) -> bool:
    raw = _raw(value)
    if isinstance(raw, str):
        return is_ref(raw)
    if isinstance(raw, list | tuple):
        return any(_has_ref(v) for v in raw)
    return False


def _database_name(url: str) -> str | None:
    try:
        return make_url(url).database
    except Exception:  # an unparsable URL is simply not the demo database
        return None


def check_demo_settings(settings: Settings) -> None:
    """Raise `DemoRefused(code)` on the first check that fails, in the spec's order."""
    if any(_has_ref(getattr(settings, name)) for name in Settings.model_fields):
        raise DemoRefused("keychain_ref")
    if any(getattr(settings, name) is not None for name in REAL_SECRET_FIELDS):
        raise DemoRefused("real_secret")
    token = settings.app_access_token
    if token is not None and token.get_secret_value() != DEMO_ACCESS_TOKEN:
        raise DemoRefused("real_secret")
    if settings.calendar_source == "google":
        raise DemoRefused("google_calendar")
    if settings.delivery_channels:
        raise DemoRefused("delivery_enabled")
    if _database_name(settings.database_url) != DEMO_DATABASE_NAME:
        raise DemoRefused("not_demo_database")

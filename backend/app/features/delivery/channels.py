"""Delivery channels: SMTP email and a Slack incoming webhook (spec 017).

Each send has a 10 s timeout. A failure raises `DeliveryError` with a fixed code and says
whether the message was already handed to the server (`handed_over`): only a failure before
the handover may be retried. Codes and messages never carry server text, an address or the
webhook URL (standing rules 2 and 12), and the original exception is not chained.
"""

import asyncio
import smtplib
import ssl
from email.message import EmailMessage
from typing import Any, Protocol

import httpx
from pydantic import SecretStr

from backend.app.features.config.settings import SLACK_WEBHOOK_PREFIX, Settings

SEND_TIMEOUT_S = 10.0
MAX_RETRY_AFTER_S = 10.0


class DeliveryError(Exception):
    """A send that failed. `retriable` is False for a refusal that would fail again."""

    def __init__(
        self,
        code: str,
        *,
        handed_over: bool,
        retriable: bool = True,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.handed_over = handed_over
        self.retriable = retriable and not handed_over
        self.retry_after = retry_after


class Channel(Protocol):
    name: str

    async def send(self, payload: Any) -> None: ...


def delivery_secrets(settings: Settings) -> list[str]:
    """The secret fields delivery needs: only those of the enabled channels (rule 12)."""
    wanted = {"email": "smtp_password", "slack": "slack_webhook_url"}
    return [wanted[name] for name in ("email", "slack") if name in settings.delivery_channels]


def _close_quietly(client: smtplib.SMTP) -> None:
    """QUIT after the message was accepted: its reply changes nothing."""
    try:
        client.quit()
    except (smtplib.SMTPException, OSError):
        client.close()


class SmtpChannel:
    """Implicit TLS on 465, STARTTLS on 587; always a verified TLS context."""

    name = "email"

    def __init__(
        self,
        *,
        host: str,
        port: int,
        username: str | None,
        password: SecretStr | None,
        sender: str,
        recipient: str,
    ) -> None:
        self._host = host
        self._port = port
        self._username = username
        self._password = password
        self._sender = sender
        self._recipient = recipient

    async def send(self, payload: EmailMessage) -> None:
        await asyncio.to_thread(self._send_sync, payload)

    def _send_sync(self, msg: EmailMessage) -> None:
        for header, value in (("From", self._sender), ("To", self._recipient)):
            del msg[header]
            msg[header] = value
        handed_over = False
        client: smtplib.SMTP | None = None
        try:
            context = ssl.create_default_context()
            if self._port == 465:
                client = smtplib.SMTP_SSL(self._host, 465, timeout=SEND_TIMEOUT_S, context=context)
            else:
                client = smtplib.SMTP(self._host, 587, timeout=SEND_TIMEOUT_S)
                client.starttls(context=context)
            if self._username:
                password = self._password.get_secret_value() if self._password else ""
                client.login(self._username, password)
            handed_over = True  # from here on the server may have accepted the message
            client.send_message(msg, from_addr=self._sender, to_addrs=[self._recipient])
        except smtplib.SMTPRecipientsRefused:
            raise DeliveryError(
                "smtp_recipient_refused", handed_over=False, retriable=False
            ) from None
        except smtplib.SMTPSenderRefused:
            raise DeliveryError("smtp_sender_refused", handed_over=False, retriable=False) from None
        except (smtplib.SMTPException, OSError) as exc:
            raise _smtp_error(exc, handed_over) from None
        finally:
            if client is not None:
                _close_quietly(client)


def _smtp_error(exc: BaseException, handed_over: bool) -> DeliveryError:
    if handed_over:
        return DeliveryError("smtp_after_handover", handed_over=True)
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return DeliveryError("smtp_auth_failed", handed_over=False, retriable=False)
    if isinstance(exc, ssl.SSLError | smtplib.SMTPNotSupportedError):
        return DeliveryError("smtp_tls", handed_over=False)
    if isinstance(exc, smtplib.SMTPException):
        return DeliveryError("smtp_error", handed_over=False)
    return DeliveryError("smtp_connect", handed_over=False)


def _retry_after(response: httpx.Response) -> float | None:
    try:
        seconds = float(response.headers.get("Retry-After", ""))
    except ValueError:
        return None
    return min(max(seconds, 0.0), MAX_RETRY_AFTER_S)


class SlackChannel:
    """Posts the payload to an incoming webhook."""

    name = "slack"

    def __init__(self, url: str, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        if not url.startswith(SLACK_WEBHOOK_PREFIX):
            raise ValueError(f"SLACK_WEBHOOK_URL must start with {SLACK_WEBHOOK_PREFIX}")
        self._url = url
        self._transport = transport

    async def send(self, payload: dict[str, Any]) -> None:
        try:
            async with httpx.AsyncClient(
                timeout=SEND_TIMEOUT_S, transport=self._transport
            ) as client:
                response = await client.post(self._url, json=payload)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            raise DeliveryError("slack_connect", handed_over=False) from None
        except httpx.HTTPError:
            # Read timeouts and broken responses: the request may have been processed.
            raise DeliveryError("slack_after_handover", handed_over=True) from None
        status = response.status_code
        if 200 <= status < 300:
            return
        code = f"slack_http_{status}"
        if status == 429:
            raise DeliveryError(code, handed_over=False, retry_after=_retry_after(response))
        if status >= 500:
            raise DeliveryError(code, handed_over=False)
        raise DeliveryError(code, handed_over=False, retriable=False)


def channels_from_settings(settings: Settings) -> list[Channel]:
    """The enabled channels, in `DELIVERY_CHANNELS` order. Raises ValueError (fixed text)
    when an enabled channel lacks a setting it needs."""
    built: list[Channel] = []
    for name in settings.delivery_channels:
        if name == "email":
            if (
                settings.smtp_host is None
                or settings.delivery_email_from is None
                or settings.delivery_email_to is None
            ):
                raise ValueError("SMTP_HOST, DELIVERY_EMAIL_FROM and DELIVERY_EMAIL_TO needed")
            if settings.smtp_username and settings.smtp_password is None:
                raise ValueError("SMTP_PASSWORD is needed when SMTP_USERNAME is set")
            built.append(
                SmtpChannel(
                    host=settings.smtp_host,
                    port=settings.smtp_port,
                    username=settings.smtp_username,
                    password=settings.smtp_password,
                    sender=settings.delivery_email_from,
                    recipient=settings.delivery_email_to,
                )
            )
        else:
            if settings.slack_webhook_url is None:
                raise ValueError("SLACK_WEBHOOK_URL is needed for slack delivery")
            built.append(SlackChannel(settings.slack_webhook_url.get_secret_value()))
    return built

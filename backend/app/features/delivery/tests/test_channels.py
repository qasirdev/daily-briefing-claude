"""Channel behaviour with an in-process fake SMTP and `httpx.MockTransport` (spec 017).

Nothing here opens a socket: a real email or Slack message is never sent.
"""

import json
import logging
import smtplib
import ssl
from email.message import EmailMessage
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from backend.app.features.delivery.channels import (
    DeliveryError,
    SlackChannel,
    SmtpChannel,
    channels_from_settings,
    quiet_http_loggers,
)
from backend.app.features.web.testing import make_settings

HOOK = "https://hooks.slack.com/services/T000/B000/not-a-real-hook"
PASSWORD = "pw-not-a-secret"  # noqa: S105


class FakeSmtp:
    """Records the conversation; `fail` maps a step name to the exception it raises."""

    log: list[tuple[Any, ...]] = []
    fail: dict[str, BaseException] = {}

    def __init__(self, host: str, port: int, **kwargs: Any) -> None:
        self.log.append(("connect", host, port, kwargs.get("timeout"), kwargs.get("context")))
        self._maybe_fail("connect")

    def _maybe_fail(self, step: str) -> None:
        if step in self.fail:
            raise self.fail[step]

    def starttls(self, context: ssl.SSLContext | None = None) -> None:
        self.log.append(("starttls", context))
        self._maybe_fail("starttls")

    def login(self, user: str, password: str) -> None:
        self.log.append(("login", user, password))
        self._maybe_fail("login")

    def send_message(self, msg: EmailMessage, from_addr: str, to_addrs: list[str]) -> None:
        self.log.append(("send", msg["From"], msg["To"], from_addr, to_addrs))
        self._maybe_fail("send")

    def quit(self) -> None:
        self.log.append(("quit",))
        self._maybe_fail("quit")

    def close(self) -> None:
        self.log.append(("close",))


@pytest.fixture
def smtp(monkeypatch: pytest.MonkeyPatch) -> type[FakeSmtp]:
    class Fake(FakeSmtp):
        log: list[tuple[Any, ...]] = []
        fail: dict[str, BaseException] = {}

    monkeypatch.setattr(smtplib, "SMTP", Fake)  # the module `channels` calls through
    monkeypatch.setattr(smtplib, "SMTP_SSL", Fake)
    return Fake


def email_channel(port: int = 465, username: str | None = "owner") -> SmtpChannel:
    return SmtpChannel(
        host="smtp.example.com",
        port=port,
        username=username,
        password=SecretStr(PASSWORD),
        sender="briefing@example.com",
        recipient="me@example.com",
    )


def message() -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = "Daily briefing 2026-12-14"
    msg.set_content("body")
    return msg


async def test_smtp_465_uses_implicit_tls_login_and_send(smtp: type[FakeSmtp]) -> None:
    await email_channel().send(message())
    connect, login, send, quit_ = smtp.log
    assert connect[1:4] == ("smtp.example.com", 465, 10)
    assert isinstance(connect[4], ssl.SSLContext)
    assert login == ("login", "owner", PASSWORD)
    assert send == (
        "send",
        "briefing@example.com",
        "me@example.com",
        "briefing@example.com",
        ["me@example.com"],
    )
    assert quit_ == ("quit",)


async def test_smtp_587_uses_starttls_and_skips_login_without_username(
    smtp: type[FakeSmtp],
) -> None:
    await email_channel(587, username=None).send(message())
    steps = [entry[0] for entry in smtp.log]
    assert steps == ["connect", "starttls", "send", "quit"]
    assert smtp.log[0][1:4] == ("smtp.example.com", 587, 10)
    assert isinstance(smtp.log[1][1], ssl.SSLContext)


@pytest.mark.parametrize(
    ("step", "error", "code", "retriable"),
    [
        ("connect", ConnectionRefusedError(), "smtp_connect", True),
        ("connect", TimeoutError(), "smtp_connect", True),
        ("starttls", ssl.SSLError(), "smtp_tls", True),
        ("login", smtplib.SMTPAuthenticationError(535, b"bad"), "smtp_auth_failed", False),
        ("login", smtplib.SMTPServerDisconnected(), "smtp_error", True),
        ("login", smtplib.SMTPNotSupportedError(), "smtp_auth_unsupported", False),
    ],
)
async def test_smtp_errors_before_send_are_not_handed_over(
    smtp: type[FakeSmtp], step: str, error: BaseException, code: str, retriable: bool
) -> None:
    smtp.fail[step] = error
    with pytest.raises(DeliveryError) as caught:
        await email_channel(587).send(message())
    assert (caught.value.code, caught.value.handed_over) == (code, False)
    assert caught.value.retriable is retriable
    assert not any(entry[0] == "send" for entry in smtp.log)
    if step != "connect":  # after an error the socket is closed without a QUIT
        assert smtp.log[-1] == ("close",)
        assert ("quit",) not in smtp.log


@pytest.mark.parametrize(
    "error", [TimeoutError(), smtplib.SMTPServerDisconnected(), smtplib.SMTPDataError(451, b"x")]
)
async def test_smtp_error_after_send_is_handed_over(
    smtp: type[FakeSmtp], error: BaseException
) -> None:
    smtp.fail["send"] = error
    with pytest.raises(DeliveryError) as caught:
        await email_channel().send(message())
    assert (caught.value.code, caught.value.handed_over) == ("smtp_after_handover", True)
    assert smtp.log[-1] == ("close",) and ("quit",) not in smtp.log


async def test_smtp_refusals_are_terminal_failures(smtp: type[FakeSmtp]) -> None:
    smtp.fail["send"] = smtplib.SMTPRecipientsRefused({"me@example.com": (550, b"no")})
    with pytest.raises(DeliveryError) as caught:
        await email_channel().send(message())
    assert (caught.value.code, caught.value.handed_over) == ("smtp_recipient_refused", False)
    assert caught.value.retriable is False
    assert "me@example.com" not in str(caught.value)
    smtp.fail["send"] = smtplib.SMTPSenderRefused(553, b"no", "briefing@example.com")
    with pytest.raises(DeliveryError) as caught:
        await email_channel().send(message())
    assert (caught.value.code, caught.value.retriable) == ("smtp_sender_refused", False)
    assert str(caught.value) == "smtp_sender_refused"


async def test_smtp_quit_failure_after_send_is_still_sent(smtp: type[FakeSmtp]) -> None:
    smtp.fail["quit"] = smtplib.SMTPServerDisconnected()
    await email_channel().send(message())  # accepted: the QUIT reply does not matter
    assert smtp.log[-1] == ("close",)


def slack(handler: Any) -> SlackChannel:
    return SlackChannel(HOOK, transport=httpx.MockTransport(handler))


async def test_slack_posts_json_with_a_ten_second_timeout() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, text="ok")

    await slack(handler).send({"text": "hi"})
    assert str(seen[0].url) == HOOK
    assert seen[0].method == "POST"
    assert json.loads(seen[0].content) == {"text": "hi"}
    assert seen[0].extensions["timeout"] == {"connect": 10, "read": 10, "write": 10, "pool": 10}


@pytest.mark.parametrize(
    ("error", "handed_over"),
    [
        (httpx.ConnectError("x"), False),
        (httpx.ConnectTimeout("x"), False),
        (httpx.ReadTimeout("x"), True),
        (httpx.RemoteProtocolError("x"), True),
    ],
)
async def test_slack_transport_errors(error: Exception, handed_over: bool) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise error

    with pytest.raises(DeliveryError) as caught:
        await slack(handler).send({"text": "hi"})
    assert caught.value.handed_over is handed_over
    assert caught.value.retriable is not handed_over
    assert HOOK not in str(caught.value) and "hooks.slack.com" not in repr(caught.value)
    assert caught.value.__cause__ is None and caught.value.__suppress_context__


@pytest.mark.parametrize(
    ("status", "headers", "retriable", "retry_after"),
    [
        (503, {}, True, None),
        (500, {}, True, None),
        (429, {"Retry-After": "2"}, True, 2.0),
        (429, {"Retry-After": "120"}, True, 10.0),
        (429, {"Retry-After": "soon"}, True, None),
        (400, {}, False, None),
        (404, {}, False, None),
    ],
)
async def test_slack_http_statuses(
    status: int, headers: dict[str, str], retriable: bool, retry_after: float | None
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, headers=headers, text="server text must not leak")

    with pytest.raises(DeliveryError) as caught:
        await slack(handler).send({"text": "hi"})
    err = caught.value
    assert (err.code, err.handed_over, err.retriable) == (f"slack_http_{status}", False, retriable)
    assert err.retry_after == retry_after
    assert "server text" not in str(err)


def test_slack_channel_refuses_a_non_slack_url() -> None:
    with pytest.raises(ValueError, match="hooks.slack.com") as caught:
        SlackChannel("https://evil.example/hook")
    assert "evil" not in str(caught.value)


def test_channels_from_settings_follows_delivery_channels() -> None:
    assert channels_from_settings(make_settings()) == []
    settings = make_settings().model_copy(
        update={
            "delivery_channels": ["email", "slack"],
            "smtp_host": "smtp.example.com",
            "smtp_port": 587,
            "delivery_email_from": "briefing@example.com",
            "delivery_email_to": "me@example.com",
            "slack_webhook_url": SecretStr(HOOK),
        }
    )
    built = channels_from_settings(settings)
    assert [c.name for c in built] == ["email", "slack"]
    assert isinstance(built[0], SmtpChannel) and isinstance(built[1], SlackChannel)
    missing_hook = settings.model_copy(update={"slack_webhook_url": None})
    with pytest.raises(ValueError, match="SLACK_WEBHOOK_URL"):
        channels_from_settings(missing_hook)
    no_password = settings.model_copy(update={"smtp_username": "owner", "smtp_password": None})
    with pytest.raises(ValueError, match="SMTP_PASSWORD"):
        channels_from_settings(no_password)


async def test_slack_send_never_logs_the_webhook_url(caplog: pytest.LogCaptureFixture) -> None:
    """httpx logs request URLs at INFO; the channel module raises its loggers to WARNING
    itself, whatever the entry point (no reliance on `cli.configure_logging`)."""
    httpx_logger = logging.getLogger("httpx")
    before = httpx_logger.level

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="ok")

    try:
        httpx_logger.setLevel(logging.NOTSET)  # as a fresh process would have it
        with caplog.at_level(logging.INFO):
            await slack(handler).send({"text": "hi"})
        assert "hooks.slack.com" in caplog.text  # the leak this guards against is real
        caplog.clear()
        quiet_http_loggers()  # what importing `channels` does
        with caplog.at_level(logging.INFO):
            await slack(handler).send({"text": "hi"})
        assert "hooks.slack.com" not in caplog.text
        assert logging.getLogger("httpx").level >= logging.WARNING
        assert logging.getLogger("httpcore").level >= logging.WARNING
        httpx_logger.setLevel(logging.ERROR)
        quiet_http_loggers()  # never lowers a stricter level
        assert httpx_logger.level == logging.ERROR
    finally:
        httpx_logger.setLevel(before)

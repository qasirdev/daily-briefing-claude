"""Acceptance checks for delivery rendering (spec 017): escaped, screened, plain text only."""

import uuid
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime

from backend.app.features.briefing.schema import Source
from backend.app.features.briefing.store import BriefingItemView, BriefingView
from backend.app.features.delivery.render import (
    SLACK_FLAGS,
    escape_slack,
    render_email,
    render_slack,
)

DAY = date(2026, 12, 14)
HOSTILE = (
    "<!channel>",
    "<!here>",
    "<@U123>",
    "<https://evil.example|click>",
    "<script>",
    "@here",
    "*bold*",
    "a‮b",
    "c​d",
)
INVISIBLE = ("‮", "​", "⁦", "⁩", "﻿", "‎")


def view(*texts: str, status: str = "published") -> BriefingView:
    items = [
        BriefingItemView(n, text, "observed", 1, [Source(kind="task", id="t1")])
        for n, text in enumerate(texts)
    ]
    return BriefingView(
        uuid.uuid4(), uuid.uuid4(), DAY, datetime(2026, 12, 14, 9, tzinfo=UTC), items, False, status
    )


def test_slack_text_escapes_markup_and_mentions() -> None:
    assert escape_slack("a & <b> > c") == "a &amp; &lt;b&gt; &gt; c"
    assert escape_slack("&lt;") == "&amp;lt;"  # `&` first, so nothing is escaped twice
    text = render_slack(view(*HOSTILE), "briefing")["text"]
    for raw in ("<!channel>", "<!here>", "<@U123>", "<https://evil.example|click>", "<script>"):
        assert raw not in text
    assert "<" not in text and ">" not in text
    assert "&lt;!channel&gt;" in text
    assert "&lt;@U123&gt;" in text
    assert "&lt;https://evil.example|click&gt;" in text
    assert "@here" in text  # plain text: link_names is off, so it never notifies


def test_slack_payload_disables_link_names_parse_and_unfurl() -> None:
    payload = render_slack(view("Plan the week"), "briefing")
    assert payload["link_names"] is False
    assert payload["parse"] == "none"
    assert payload["unfurl_links"] is False
    assert payload["unfurl_media"] is False
    assert payload["mrkdwn"] is False  # `*bold*` stays literal text
    assert set(payload) == {"text", *SLACK_FLAGS}
    assert payload["text"].startswith("Daily briefing 2026-12-14\n")
    assert "Plan the week" in payload["text"]


def test_render_screens_item_text() -> None:
    briefing = view(*HOSTILE, "x⁦y⁩z﻿‎")
    slack = render_slack(briefing, "briefing")["text"]
    body = render_email(briefing, "briefing").get_content()
    for out in (slack, body):
        for char in INVISIBLE:
            assert char not in out
        assert "ab" in out and "cd" in out and "xyz" in out
    long_item = view("y" * 900)
    assert "y" * 500 not in render_slack(long_item, "briefing")["text"]  # capped by screening


def test_email_is_plain_text_only() -> None:
    msg = render_email(view("<b>Report</b> & <script>x</script>"), "briefing")
    assert msg.get_content_type() == "text/plain"
    assert msg.is_multipart() is False
    assert msg["Subject"] == "Daily briefing 2026-12-14"
    assert msg["Message-ID"].endswith("@daily-briefing.local>")
    # RFC 5322 requires Date. `-0000` is UTC with no local zone, so the host time zone never leaks.
    assert msg["Date"].endswith(" -0000")
    sent_at = parsedate_to_datetime(msg["Date"]).replace(tzinfo=UTC)
    assert abs((datetime.now(UTC) - sent_at).total_seconds()) < 60
    body = msg.get_content()
    assert "1. [observed] <b>Report</b> & <script>x</script>" in body  # plain text: no HTML
    held = render_email(view("x", status="needs_review"), "notice")
    assert held["Subject"] == "Briefing held for review 2026-12-14"
    assert held.get_content_type() == "text/plain"


def test_notice_has_no_item_text() -> None:
    marker = "SECRET-ITEM-7f3a"
    briefing = view(marker, f"{marker} two", status="needs_review")
    body = render_email(briefing, "notice").get_content()
    slack = render_slack(briefing, "notice")["text"]
    expected = "1 briefing held for review on 2026-12-14. Open the app to review it."
    assert body.strip() == expected
    assert slack == expected
    for out in (body, slack):
        assert marker not in out
        assert "task" not in out and "t1" not in out  # no source either

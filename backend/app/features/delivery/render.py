"""Render a briefing for email (plain text) and Slack (escaped text) (spec 017).

Every string taken from the briefing goes through `screening.screen_text` first (it strips
bidi and zero-width controls and caps the length), then the channel's escaping. A `notice`
is fixed text with the date and a count only: no item text and no source.
"""

from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Any, Literal

from backend.app.features.briefing.store import BriefingView
from backend.app.features.screening.screen import screen_text

Kind = Literal["notice", "briefing"]
ITEM_MAX = 500  # briefing_items.text is VARCHAR(500)
LABEL_MAX = 20
MESSAGE_ID_DOMAIN = "daily-briefing.local"
# Slack: no mention or channel parsing, no markup, no link or media previews.
SLACK_FLAGS: dict[str, Any] = {
    "link_names": False,
    "parse": "none",
    "unfurl_links": False,
    "unfurl_media": False,
    "mrkdwn": False,
}


def escape_slack(text: str) -> str:
    """Slack's three control characters; `&` first so nothing is escaped twice."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _subject(view: BriefingView, kind: Kind) -> str:
    day = view.briefing_date.isoformat()
    return f"Briefing held for review {day}" if kind == "notice" else f"Daily briefing {day}"


def _notice_text(view: BriefingView) -> str:
    day = view.briefing_date.isoformat()
    return f"1 briefing held for review on {day}. Open the app to review it."


def _body(view: BriefingView, kind: Kind) -> str:
    if kind == "notice":
        return _notice_text(view)
    lines = [_subject(view, kind), ""]
    for number, item in enumerate(view.items, start=1):
        label = screen_text(item.label, max_len=LABEL_MAX).text
        text = screen_text(item.text, max_len=ITEM_MAX).text
        lines.append(f"{number}. [{label}] {text}")
    return "\n".join(lines)


def render_email(view: BriefingView, kind: Kind) -> EmailMessage:
    """`text/plain` only, never HTML. The SMTP channel sets `From` and `To`."""
    msg = EmailMessage()
    msg["Subject"] = _subject(view, kind)
    msg["Message-ID"] = make_msgid(domain=MESSAGE_ID_DOMAIN)
    msg["Date"] = formatdate(localtime=False)  # RFC 5322 requires it; not every server adds one
    msg.set_content(_body(view, kind))
    return msg


def render_slack(view: BriefingView, kind: Kind) -> dict[str, Any]:
    return {"text": escape_slack(_body(view, kind)), **SLACK_FLAGS}

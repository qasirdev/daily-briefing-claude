#!/usr/bin/env python3
"""Drive the running demo over HTTP like a stranger would (CI `stranger` job, spec 019).

Signs in with the documented demo token, then checks: the briefing and a confirm card on
`/`; Approve then Undo each answer 303 and change the card's state; `/runs` lists
yesterday's held run, whose page loads; `/memory` loads. Standard library only. Exits 1 with
a short reason on the first failed check.

Usage: `python3 scripts/stranger_check.py [BASE_URL]` (default http://127.0.0.1:8000).
"""

from __future__ import annotations

import http.cookiejar
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from http.client import HTTPResponse

DEMO_TOKEN = "demo-access-token-not-a-secret"  # noqa: S105 - public, documented in README.md
TIMEOUT_S = 10
LOGIN_ATTEMPTS = 10
UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
# A `/runs` row: date link, then status and verdict cells.
HELD_RUN = rf'<a href="/runs/({UUID})">[0-9-]+</a></th>\s*<td>succeeded</td>\s*<td>escalate</td>'


class CheckFailed(Exception):
    """One stranger check failed; the message says which."""


class _NoRaise(urllib.request.HTTPErrorProcessor):
    """Hand back every response as is: redirects are checked, never followed."""

    def http_response(
        self, request: urllib.request.Request, response: HTTPResponse
    ) -> HTTPResponse:
        return response

    https_response = http_response


class Browser:
    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")
        self.origin = self.base
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()), _NoRaise()
        )

    def request(self, path: str, data: dict[str, str] | None = None) -> tuple[int, str, str]:
        """(status, Location header, body) for a GET, or a same-origin form POST."""
        body = None if data is None else urllib.parse.urlencode(data).encode()
        headers = {} if data is None else {"Origin": self.origin}
        req = urllib.request.Request(self.base + path, data=body, headers=headers)  # noqa: S310
        with self._opener.open(req, timeout=TIMEOUT_S) as response:
            text = response.read().decode("utf-8", errors="replace")
            return response.status, response.headers.get("Location", ""), text

    def get(self, path: str) -> str:
        status, _, text = self.request(path)
        expect(status == 200, f"GET {path} returned {status}, expected 200")
        return text

    def post_redirect(self, path: str, data: dict[str, str] | None = None) -> str:
        status, location, _ = self.request(path, data or {})
        expect(status == 303, f"POST {path} returned {status}, expected 303")
        return location


def expect(condition: bool, message: str) -> None:
    if not condition:
        raise CheckFailed(message)


def find(pattern: str, text: str, message: str) -> re.Match[str]:
    match = re.search(pattern, text)
    if match is None:
        raise CheckFailed(message)
    return match


def card_state(page: str, proposal_id: str) -> str:
    pattern = (
        rf'id="proposal-{proposal_id}">\s*<p><strong>[^<]*</strong>\s*'
        r'<span class="badge">([a-z_]+)</span>'
    )
    return find(pattern, page, f"card {proposal_id} is missing from /").group(1)


def log_in(browser: Browser) -> None:
    for attempt in range(LOGIN_ATTEMPTS):
        try:
            location = browser.post_redirect("/login", {"token": DEMO_TOKEN})
        except (urllib.error.URLError, ConnectionError, CheckFailed):
            if attempt == LOGIN_ATTEMPTS - 1:
                raise
            time.sleep(2)
            continue
        expect(location.endswith("/"), f"login redirected to {location!r}, expected /")
        return


def run_checks(base: str) -> None:
    browser = Browser(base)
    log_in(browser)
    print("ok: signed in with the documented demo token")

    page = browser.get("/")
    expect('<ol class="items">' in page and 'id="item-0"' in page, "/ shows no briefing items")
    expect("Held for review" not in page, "today's briefing is held, expected published")
    approve = rf'action="/proposals/({UUID})/approve"'
    proposal = find(approve, page, "/ shows no confirm card with Approve").group(1)
    expect(card_state(page, proposal) == "proposed", "the card is not `proposed` before Approve")
    print("ok: / shows the briefing and a confirm card")

    browser.post_redirect(f"/proposals/{proposal}/approve")
    page = browser.get("/")
    expect(card_state(page, proposal) == "executed", "the card is not `executed` after Approve")
    expect(f'action="/proposals/{proposal}/undo"' in page, "no Undo after Approve")
    print("ok: Approve answered 303 and the card is executed")

    browser.post_redirect(f"/proposals/{proposal}/undo")
    page = browser.get("/")
    expect(card_state(page, proposal) == "undone", "the card is not `undone` after Undo")
    print("ok: Undo answered 303 and the card is undone")

    runs = browser.get("/runs")
    held = find(HELD_RUN, runs, "/runs does not list the held run").group(1)
    expect("<dd>escalate</dd>" in browser.get(f"/runs/{held}"), "the held run page")
    print("ok: /runs lists the held run and its page loads")

    browser.get("/memory")
    print("ok: /memory loads")


def main(argv: list[str]) -> int:
    base = argv[1] if len(argv) > 1 else "http://127.0.0.1:8000"
    try:
        run_checks(base)
    except (CheckFailed, urllib.error.URLError, ConnectionError) as error:
        print(f"stranger check failed: {error}", file=sys.stderr)
        return 1
    print("stranger check passed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

"""Acceptance checks for the vote route and the feedback counts (specs 011 and 018)."""

import re
import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from fastapi.testclient import TestClient

from backend.app.features.briefing.schema import Source
from backend.app.features.briefing.store import BriefingItemView, BriefingView
from backend.app.features.runs.repo import RunSummary, RunView
from backend.app.features.web.app import create_app
from backend.app.features.web.testing import SAME_ORIGIN, login, make_settings

RUN_ID = uuid.uuid4()
NOW = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
ITEM_TEXT = "item-text-marker-5b8"


def _view(run_id: uuid.UUID = RUN_ID, status: str = "published") -> BriefingView:
    items = [
        BriefingItemView(position, ITEM_TEXT, "observed", 1, [Source(kind="task", id="t1")])
        for position in (0, 1)
    ]
    return BriefingView(uuid.uuid4(), run_id, NOW.date(), NOW, items, False, status)


class FakeBriefings:
    def __init__(self, view: BriefingView | None) -> None:
        self.view = view

    async def latest_for(self, day: date) -> BriefingView | None:
        return self.view

    async def latest(self) -> BriefingView | None:
        return self.view


class FakeRuns:
    def __init__(self, known: set[uuid.UUID]) -> None:
        self.known = known

    async def get_run(self, run_id: uuid.UUID) -> RunView | None:
        if run_id not in self.known:
            return None
        return RunView(
            run_id, NOW.date(), "succeeded", NOW, NOW, "m", "briefing_v1", 1, 2, Decimal("0.01"),
            "allow", None, 1, False, [], None,
        )  # fmt: skip

    async def list_runs(
        self, before: datetime | None, *, before_id: uuid.UUID | None = None, limit: int = 20
    ) -> list[RunSummary]:
        return [
            RunSummary(run_id, NOW.date(), "succeeded", "allow", Decimal("0.01"), 1, NOW, NOW)
            for run_id in sorted(self.known)
        ]


class FakeFeedback:
    def __init__(self) -> None:
        self.votes: dict[tuple[uuid.UUID, int], str] = {}

    async def set_vote(self, run_id: uuid.UUID, position: int, value: str) -> None:
        if value == "clear":
            self.votes.pop((run_id, position), None)
        else:
            self.votes[(run_id, position)] = value

    async def votes_for_run(self, run_id: uuid.UUID) -> dict[int, str]:
        return {p: v for (r, p), v in self.votes.items() if r == run_id}

    async def counts_for_runs(
        self, run_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, tuple[int, int]]:
        found = {}
        for run_id in run_ids:
            values = list((await self.votes_for_run(run_id)).values())
            found[run_id] = (values.count("up"), values.count("down"))
        return found


def _client(
    view: BriefingView | None = None,
    *,
    known: set[uuid.UUID] | None = None,
    logged_in: bool = True,
) -> tuple[TestClient, FakeFeedback]:
    app = create_app(make_settings(), None)
    app.state.briefing_store = FakeBriefings(view if view is not None else _view())
    app.state.run_store = FakeRuns(known if known is not None else {RUN_ID})
    feedback = FakeFeedback()
    app.state.feedback = feedback
    client = TestClient(app, follow_redirects=False)
    if logged_in:
        login(client)
    return client, feedback


def _post(client: TestClient, run_id: Any, position: Any, value: str = "up") -> Any:
    return client.post(
        f"/runs/{run_id}/items/{position}/feedback", data={"value": value}, headers=SAME_ORIGIN
    )


def _buttons(page: str, position: int) -> list[dict[str, str]]:
    item = re.search(rf'<li id="item-{position}">(.*?)</li>', page, re.S)
    assert item is not None
    return [
        dict(re.findall(r'([\w-]+)="([^"]*)"', tag))
        for tag in re.findall(r"<button[^>]*>", item.group(1))
    ]


def test_vote_route_redirects_and_marks_pressed() -> None:
    client, feedback = _client()
    before = _buttons(client.get("/").text, 1)
    assert [b["aria-pressed"] for b in before] == ["false", "false"]
    assert [b["value"] for b in before] == ["up", "down"]
    response = _post(client, RUN_ID, 1, "up")
    assert response.status_code == 303 and response.headers["location"] == "/#item-1"
    assert feedback.votes == {(RUN_ID, 1): "up"}
    page = client.get("/").text
    pressed = _buttons(page, 1)
    assert [b["aria-pressed"] for b in pressed] == ["true", "false"]
    assert [b["value"] for b in pressed] == ["clear", "down"]  # pressing again clears
    assert [b["aria-pressed"] for b in _buttons(page, 0)] == ["false", "false"]
    assert _post(client, RUN_ID, 1, "down").status_code == 303
    assert feedback.votes == {(RUN_ID, 1): "down"}
    assert _post(client, RUN_ID, 1, "clear").status_code == 303
    assert feedback.votes == {}


def test_vote_on_replaced_run_is_409() -> None:
    old = uuid.uuid4()
    client, feedback = _client(known={RUN_ID, old})
    response = _post(client, old, 0)
    assert response.status_code == 409
    assert "This briefing changed; reload the page." in response.text
    assert "<h1>Vote not applied</h1>" in response.text
    held, held_feedback = _client(_view(status="needs_review"))
    assert _post(held, RUN_ID, 0).status_code == 409
    assert feedback.votes == {} and held_feedback.votes == {}


def test_vote_validation_order_and_unchanged_state() -> None:
    client, feedback = _client()
    assert _post(client, RUN_ID, 0, "sideways").status_code == 400
    assert _post(client, RUN_ID, 0, "").status_code == 400
    assert _post(client, uuid.uuid4(), 0, "sideways").status_code == 400  # value comes first
    assert _post(client, uuid.uuid4(), 0).status_code == 404
    assert _post(client, "nope", 0).status_code == 404
    assert _post(client, RUN_ID, 7).status_code == 404
    assert _post(client, RUN_ID, -1).status_code == 404
    for bad in ("abc", "1.5", "99999999999999999999", "%C2%B2"):  # never a 422
        response = _post(client, RUN_ID, bad)
        assert response.status_code == 404, bad
        assert response.headers["content-type"].startswith("text/html")
    assert feedback.votes == {}
    other, _ = _client(known={RUN_ID})
    other.app.state.briefing_store = FakeBriefings(_view(uuid.uuid4()))  # type: ignore[attr-defined]
    assert _post(other, RUN_ID, 99).status_code == 409  # not current beats a bad position
    assert ITEM_TEXT not in _post(client, RUN_ID, 7).text


def test_vote_on_an_overlong_position_is_404() -> None:
    client, feedback = _client()
    response = _post(client, RUN_ID, "9" * 5000)  # past int()'s digit limit: never a 500
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("text/html")
    assert feedback.votes == {}


def test_vote_requires_login_and_same_origin() -> None:
    anon, feedback = _client(logged_in=False)
    response = _post(anon, RUN_ID, 0)
    assert response.status_code == 303 and response.headers["location"] == "/login"
    client, feedback = _client()
    url = f"/runs/{RUN_ID}/items/0/feedback"
    assert client.post(url, data={"value": "up"}).status_code == 403
    foreign = client.post(url, data={"value": "up"}, headers={"Origin": "http://evil.example"})
    assert foreign.status_code == 403
    assert feedback.votes == {}


def test_controls_hidden_unless_current_published_briefing() -> None:
    held, _ = _client(_view(status="needs_review"))
    assert 'class="feedback"' not in held.get("/").text
    published, _ = _client()
    assert published.get("/").text.count('class="feedback"') == 2


def test_run_pages_show_feedback_counts() -> None:
    client, feedback = _client()
    for position, value in ((0, "up"), (1, "down")):
        feedback.votes[(RUN_ID, position)] = value
    listing = client.get("/runs").text
    assert "1 useful" in listing and "1 not useful" in listing and "Feedback" in listing
    run = client.get(f"/runs/{RUN_ID}").text
    assert "1 useful" in run and "1 not useful" in run
    assert "Item 1: useful" in run and "Item 2: not useful" in run
    assert ITEM_TEXT not in run  # the run page shows positions only

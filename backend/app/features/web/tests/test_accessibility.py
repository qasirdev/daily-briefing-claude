"""Acceptance checks for the accessibility rules in specs/004-web.md and 011 (WCAG 2.2 AA)."""

import re
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from backend.app.features.briefing.schema import Source
from backend.app.features.briefing.store import BriefingItemView, BriefingView, ReviewOutcome
from backend.app.features.delivery.store import DeliveryView
from backend.app.features.memory.store import MemoryFile
from backend.app.features.runs.repo import RunSummary, RunView, StepView
from backend.app.features.tasks.schemas import TaskOut
from backend.app.features.web import pages
from backend.app.features.web.app import create_app
from backend.app.features.web.testing import SAME_ORIGIN, login, make_settings

RUN_ID = uuid.uuid4()
NOW = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
TODAY = NOW.date()


class Page(HTMLParser):
    """Collects what the accessibility checks need from one document."""

    def __init__(self) -> None:
        super().__init__()
        self.lang: str | None = None
        self.tags: list[tuple[str, dict[str, str | None]]] = []
        self._labels: list[list[Any]] = []  # open labels: [text, controls inside]
        self._label_fors: set[str] = set()
        self._controls: list[dict[str, Any]] = []
        self._button: list[str] | None = None
        self.buttons_named: list[bool] = []
        self.label_in_name: list[bool] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        self.tags.append((tag, values))
        if tag == "html":
            self.lang = values.get("lang")
        if tag == "label":
            self._labels.append(["", []])
            if values.get("for"):
                self._label_fors.add(values["for"] or "")
        if tag in ("input", "select", "textarea") and (values.get("type") or "").lower() not in (
            "hidden",
            "submit",
        ):
            control: dict[str, Any] = {**values, "_labelled": False}
            self._controls.append(control)
            if self._labels:
                self._labels[-1][1].append(control)
        if tag == "button":
            self._button = [values.get("aria-label") or "", ""]

    def handle_endtag(self, tag: str) -> None:
        if tag == "label" and self._labels:
            text, controls = self._labels.pop()
            if text.strip():
                for control in controls:
                    control["_labelled"] = True
        if tag == "button" and self._button is not None:
            label, text = self._button[0].strip(), self._button[1].strip()
            self.buttons_named.append(bool(label or text))
            if label and text:
                self.label_in_name.append(label.lower().startswith(text.lower()))
            self._button = None

    def handle_data(self, data: str) -> None:
        if self._labels:
            self._labels[-1][0] += data
        if self._button is not None:
            self._button[1] += data

    def count(self, tag: str) -> int:
        return sum(1 for name, _ in self.tags if name == tag)

    def attrs_of(self, tag: str) -> list[dict[str, str | None]]:
        return [values for name, values in self.tags if name == tag]

    def unlabelled(self) -> list[dict[str, Any]]:
        return [
            c
            for c in self._controls
            if not (
                c["_labelled"]
                or c.get("aria-label")
                or c.get("aria-labelledby")
                or (c.get("id") and c["id"] in self._label_fors)
            )
        ]


def parse(html: str) -> Page:
    page = Page()
    page.feed(html)
    return page


def _run_view(status: str = "succeeded") -> RunView:
    step = StepView(1, "screen", "ok", NOW, NOW, {"count": 2})
    return RunView(
        id=RUN_ID,
        run_date=TODAY,
        status=status,
        started_at=NOW,
        finished_at=NOW,
        models="m",
        prompt_version="briefing_v1",
        input_tokens=1,
        output_tokens=2,
        cost_usd=Decimal("0.01"),
        verdict="allow",
        error_code=None,
        llm_calls=1,
        degraded=False,
        steps=[step],
        last_confirmed_step="screen",
    )


def _briefing(status: str = "published") -> BriefingView:
    items = [
        BriefingItemView(0, "Finish the report", "observed", 1, [Source(kind="task", id="t1")]),
        BriefingItemView(1, "Prepare", "suggested", 2, [Source(kind="event", id="evt-0123456789")]),
    ]
    return BriefingView(uuid.uuid4(), RUN_ID, TODAY, NOW, items, False, status)


class FakeBriefings:
    def __init__(self, view: BriefingView | None, outcome: ReviewOutcome = "replaced") -> None:
        self.view = view
        self.outcome = outcome

    async def latest_for(self, day: date) -> BriefingView | None:
        return self.view

    async def latest(self) -> BriefingView | None:
        return self.view

    async def review(self, *args: Any) -> ReviewOutcome:
        return self.outcome


class DownBriefings(FakeBriefings):
    """A briefing reader whose database is unreachable."""

    async def latest_for(self, day: date) -> BriefingView | None:
        raise OperationalError("SELECT", None, ConnectionError("down"))


class FakeFeedback:
    async def votes_for_run(self, run_id: uuid.UUID) -> dict[int, str]:
        return {0: "up"}

    async def counts_for_runs(self, run_ids: Any) -> dict[uuid.UUID, tuple[int, int]]:
        return {run_id: (1, 0) for run_id in run_ids}


class FakeDeliveries:
    """A failed and an unknown delivery, so the run page renders Retry and its warning."""

    enabled = True

    async def reconcile_orphans(self) -> int:
        return 0

    async def for_run(self, run_id: uuid.UUID) -> list[DeliveryView]:
        return [
            DeliveryView(uuid.uuid4(), run_id, "email", "briefing", status, 1, code, NOW, NOW, NOW)
            for status, code in (("failed", "smtp_connect"), ("unknown", "smtp_after_handover"))
        ]

    async def summaries(self, run_ids: Any) -> dict[uuid.UUID, str]:
        return {run_id: "email briefing sent" for run_id in run_ids}

    async def deliver(self, run_id: uuid.UUID, kind: str) -> list[Any]:
        return []


class FakeRuns:
    async def get_run(self, run_id: uuid.UUID) -> RunView | None:
        return _run_view() if run_id == RUN_ID else None

    async def list_runs(
        self, before: datetime | None, *, before_id: uuid.UUID | None = None, limit: int = 20
    ) -> list[RunSummary]:
        return [RunSummary(RUN_ID, TODAY, "succeeded", "allow", Decimal("0.01"), 1, NOW, NOW)]


def _card() -> dict[str, Any]:
    return {
        "id": uuid.uuid4(),
        "kind": "Create task",
        "status": "pending",
        "args": "title=x",
        "reason": "why",
        "sources": [{"kind": "task", "id": "t1"}],
        "message": None,
        "can_decide": True,
        "can_retry": True,
        "can_undo": True,
    }


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    async def fake_cards(*args: Any) -> list[dict[str, Any]]:
        return [_card()]

    async def fake_tasks(session: Any) -> list[TaskOut]:
        return [
            TaskOut(id=uuid.uuid4(), title="Open", notes="n", priority=1, status="open"),
            TaskOut(id=uuid.uuid4(), title="Done", priority=3, status="done"),
        ]

    class NoSession:
        async def __aenter__(self) -> None:
            return None

        async def __aexit__(self, *exc: object) -> None:
            return None

    async def fake_audit(*args: Any) -> list[Any]:
        return []

    monkeypatch.setattr(pages, "build_cards", fake_cards)
    monkeypatch.setattr(pages, "audit_for_run", fake_audit)
    monkeypatch.setattr("backend.app.features.tasks.routes.repo.list_tasks", fake_tasks)
    app = create_app(make_settings(), None)
    app.state.sessionmaker = lambda: NoSession()
    app.state.briefing_store = FakeBriefings(_briefing())
    app.state.run_store = FakeRuns()
    app.state.feedback = FakeFeedback()
    app.state.deliveries = FakeDeliveries()
    memory = MemoryFile(tmp_path)
    memory.append_line("Prefer mornings", "0123456789ab")
    app.state.memory = memory
    http = TestClient(app, follow_redirects=False)
    login(http)
    yield http


def _store(client: TestClient) -> FastAPI:
    app = client.app
    assert isinstance(app, FastAPI)
    return app


def all_pages(client: TestClient) -> dict[str, str]:
    app = _store(client)
    html: dict[str, str] = {}
    anon = TestClient(app, follow_redirects=False)
    html["login"] = anon.get("/login").text
    for name, view in (
        ("briefing_published", _briefing()),
        ("briefing_held", _briefing("needs_review")),
        ("briefing_discarded", _briefing("discarded")),
        ("briefing_none", None),
    ):
        app.state.briefing_store = FakeBriefings(view)
        html[name] = client.get("/").text
    app.state.briefing_store = FakeBriefings(_briefing("needs_review"), "replaced")
    review = client.post(
        f"/briefings/{uuid.uuid4()}/review",
        data={"run_id": str(RUN_ID), "action": "publish"},
        headers=SAME_ORIGIN,
    )
    assert review.status_code == 409
    html["conflict"] = review.text
    html["runs"] = client.get("/runs").text
    html["run"] = client.get(f"/runs/{RUN_ID}").text
    bad_cursor = client.get("/runs", params={"before": "nope"})
    assert bad_cursor.status_code == 400
    html["bad_request"] = bad_cursor.text
    app.state.briefing_store = DownBriefings(None)
    down = client.get("/")
    assert down.status_code == 503
    html["unavailable"] = down.text
    app.state.briefing_store = FakeBriefings(_briefing())
    wrong_token = anon.post("/login", data={"token": "wrong"}, headers=SAME_ORIGIN)
    assert wrong_token.status_code == 401
    html["login_error"] = wrong_token.text
    task_error = client.post("/tasks", data={"title": ""}, headers=SAME_ORIGIN)
    assert task_error.status_code == 422
    html["tasks_error"] = task_error.text
    html["run_not_found"] = client.get(f"/runs/{uuid.uuid4()}").text
    html["tasks"] = client.get("/tasks").text
    html["memory"] = client.get("/memory").text
    assert all(html.values())
    return html


def test_pages_have_lang_landmarks_and_one_h1(client: TestClient) -> None:
    for name, html in all_pages(client).items():
        page = parse(html)
        assert page.lang == "en", name
        assert page.count("h1") == 1, name
        assert page.count("main") == 1, name
        assert any(v.get("id") == "main" for t, v in page.tags if t == "main"), name
        if not name.startswith("login"):
            assert page.count("header") == 1, name
            assert page.count("nav") == 1, name


def test_nav_links_and_current_page(client: TestClient) -> None:
    html = all_pages(client)
    page = parse(html["runs"])
    nav = [
        v for t, v in page.tags if t == "a" and v.get("href") in ("/", "/runs", "/tasks", "/memory")
    ]
    assert [v["href"] for v in nav] == ["/", "/runs", "/tasks", "/memory"]
    current = [v["href"] for v in nav if v.get("aria-current") == "page"]
    assert current == ["/runs"]
    assert "Log out" in html["runs"]
    for path, expected in (("/", "/"), ("/tasks", "/tasks"), (f"/runs/{RUN_ID}", "/runs")):
        found = client.get(path).text
        assert [
            v["href"] for t, v in parse(found).tags if t == "a" and v.get("aria-current") == "page"
        ] == [expected], path
    memory_current = [
        v["href"]
        for t, v in parse(html["memory"]).tags
        if t == "a" and v.get("aria-current") == "page"
    ]
    assert memory_current == ["/memory"]


def test_every_input_has_a_label(client: TestClient) -> None:
    for name, html in all_pages(client).items():
        assert parse(html).unlabelled() == [], name


def test_every_button_has_an_accessible_name(client: TestClient) -> None:
    for name, html in all_pages(client).items():
        page = parse(html)
        assert all(page.buttons_named), name
    assert parse(all_pages(client)["login"]).buttons_named == [True]
    # WCAG 2.5.3 Label in Name: an aria-label starts with the visible text.
    checked = 0
    for name, html in all_pages(client).items():
        page = parse(html)
        assert all(page.label_in_name), name
        checked += len(page.label_in_name)
    assert checked > 0


def test_no_positive_tabindex_and_skip_link_present(client: TestClient) -> None:
    for name, html in all_pages(client).items():
        page = parse(html)
        for _, values in page.tags:
            tabindex = values.get("tabindex")
            assert tabindex is None or int(tabindex) <= 0, name
        if not name.startswith("login"):
            first_link = next(v for t, v in page.tags if t == "a")
            assert first_link.get("href") == "#main", name
            assert "skip-link" in (first_link.get("class") or ""), name


def test_no_javascript_on_any_page(client: TestClient) -> None:
    for name, html in all_pages(client).items():
        assert "<script" not in html.lower(), name
        assert not re.search(r"\son[a-z]+\s*=", html, re.IGNORECASE), name

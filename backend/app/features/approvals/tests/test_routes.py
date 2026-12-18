"""Acceptance checks for the confirm cards, routes and audit trail (specs 011 and 014).

Tests marked `db` need Postgres (CI); the rest run anywhere.
"""

import re
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.features.approvals.cards import STATUS_MESSAGES
from backend.app.features.approvals.executor import REFUSAL_CODES, ActionResult
from backend.app.features.approvals.routes import REFUSAL_MESSAGES
from backend.app.features.db.models import ActionExecution, ActionProposal, Task
from backend.app.features.db.models import Briefing as BriefingRow
from backend.app.features.runs.repo import RunStore
from backend.app.features.web.app import create_app
from backend.app.features.web.testing import (
    SAME_ORIGIN,
    TOKEN,
    EmptyBriefingStore,
    EmptyRunStore,
    login,
    make_settings,
)

Sessions = async_sessionmaker[AsyncSession]
REASON_MARKER = "reason-marker-7c1"
TITLE_MARKER = "title-marker-9d2"
NOTES_MARKER = "notes-marker-3e4"


def today() -> date:
    return datetime.now(ZoneInfo("Europe/London")).date()


def far() -> datetime:
    return datetime.now(UTC) + timedelta(days=2)


@pytest.fixture
def app(db_sessionmaker: Sessions) -> FastAPI:
    return create_app(make_settings(), db_sessionmaker)


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
        response = await c.post("/login", data={"token": TOKEN}, headers=SAME_ORIGIN)
        assert response.status_code == 303
        yield c


async def seed_run(maker: Sessions, briefing_status: str = "published") -> uuid.UUID:
    run_id = await RunStore(maker).create_run(today(), "briefing_v1")
    async with maker() as session:
        session.add(BriefingRow(run_id=run_id, briefing_date=today(), status=briefing_status))
        await session.commit()
    return run_id


async def seed_proposal(
    maker: Sessions,
    run_id: uuid.UUID,
    position: int,
    *,
    kind: str = "create_task",
    args: dict[str, Any] | None = None,
    status: str = "proposed",
    error_code: str | None = None,
    reason: str = "Because",
    expires_at: datetime | None = None,
) -> uuid.UUID:
    proposal_id = uuid.uuid4()
    async with maker() as session:
        session.add(
            ActionProposal(
                id=proposal_id,
                run_id=run_id,
                briefing_date=today(),
                position=position,
                kind=kind,
                args=args if args is not None else {"title": "Book the room"},
                reason=reason,
                sources=["task:t1"],
                status=status,
                error_code=error_code,
                expires_at=expires_at or far(),
            )
        )
        await session.commit()
    return proposal_id


async def seed_apply(
    maker: Sessions, proposal_id: uuid.UUID, *, finished_ago: timedelta, status: str = "executed"
) -> None:
    async with maker() as session:
        session.add(
            ActionExecution(
                proposal_id=proposal_id,
                action="apply",
                idempotency_key=uuid.uuid4().hex + uuid.uuid4().hex,
                status=status,
                target_id=str(uuid.uuid4()),
                inverse={"op": "noop"},
                finished_at=datetime.now(UTC) - finished_ago,
            )
        )
        await session.commit()


def card(html: str, proposal_id: uuid.UUID) -> str:
    match = re.search(rf'id="proposal-{proposal_id}".*?</div>', html, re.DOTALL)
    assert match is not None, f"no card for {proposal_id}"
    return match.group(0)


def buttons(html: str) -> set[str]:
    return set(re.findall(r"<button[^>]*>(.*?)</button>", html))


async def page(client: httpx.AsyncClient) -> str:
    response = await client.get("/")
    assert response.status_code == 200
    return response.text


async def post(client: httpx.AsyncClient, proposal_id: uuid.UUID | str, action: str) -> Any:
    return await client.post(f"/proposals/{proposal_id}/{action}", headers=SAME_ORIGIN)


@pytest.mark.db
async def test_cards_shown_with_buttons_by_state(
    client: httpx.AsyncClient, db_sessionmaker: Sessions
) -> None:
    run = await seed_run(db_sessionmaker)
    proposed = await seed_proposal(db_sessionmaker, run, 0)
    approved = await seed_proposal(db_sessionmaker, run, 1, status="approved")
    unknown = await seed_proposal(
        db_sessionmaker, run, 2, status="unknown", error_code="commit_unknown"
    )
    transient = await seed_proposal(
        db_sessionmaker, run, 3, status="failed", error_code="db_unavailable"
    )
    terminal = await seed_proposal(
        db_sessionmaker, run, 4, status="failed", error_code="task_not_found"
    )
    html = await page(client)
    assert buttons(card(html, proposed)) == {"Approve", "Reject"}
    for retryable in (approved, unknown, transient):
        assert buttons(card(html, retryable)) == {"Retry"}
    assert buttons(card(html, terminal)) == set()
    assert STATUS_MESSAGES["task_not_found"] in card(html, terminal)
    assert STATUS_MESSAGES["commit_unknown"] in card(html, unknown)


@pytest.mark.db
async def test_undo_button_only_inside_the_window(
    client: httpx.AsyncClient, db_sessionmaker: Sessions
) -> None:
    run = await seed_run(db_sessionmaker)
    fresh = await seed_apply_card(db_sessionmaker, run, 0, timedelta(hours=1))
    stale = await seed_apply_card(db_sessionmaker, run, 1, timedelta(hours=25))
    undone = await seed_apply_card(db_sessionmaker, run, 2, timedelta(hours=1), "undone")
    rejected = await seed_proposal(db_sessionmaker, run, 3, status="rejected")
    html = await page(client)
    assert buttons(card(html, fresh)) == {"Undo"}
    assert buttons(card(html, stale)) == set()
    assert buttons(card(html, undone)) == set()
    assert "undone" in card(html, undone)
    assert buttons(card(html, rejected)) == set()


async def seed_apply_card(
    maker: Sessions, run: uuid.UUID, position: int, ago: timedelta, apply_status: str = "executed"
) -> uuid.UUID:
    proposal_id = await seed_proposal(maker, run, position, status="executed")
    await seed_apply(maker, proposal_id, finished_ago=ago, status=apply_status)
    return proposal_id


@pytest.mark.db
async def test_expired_proposal_shows_no_buttons(
    client: httpx.AsyncClient, db_sessionmaker: Sessions
) -> None:
    run = await seed_run(db_sessionmaker)
    past = await seed_proposal(
        db_sessionmaker, run, 0, expires_at=datetime.now(UTC) - timedelta(minutes=1)
    )
    html = await page(client)
    assert "expired" in card(html, past)
    assert buttons(card(html, past)) == set()


@pytest.mark.db
async def test_card_reason_and_args_escaped(
    client: httpx.AsyncClient, db_sessionmaker: Sessions
) -> None:
    run = await seed_run(db_sessionmaker)
    pid = await seed_proposal(
        db_sessionmaker,
        run,
        0,
        args={"title": "<script>alert(1)</script>"},
        reason="<img src=x onerror=alert(2)> & more",
    )
    html = card(await page(client), pid)
    assert "<script>" not in html
    assert "<img" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "&lt;img src=x onerror=alert(2)&gt; &amp; more" in html


@pytest.mark.db
async def test_cards_hidden_for_held_briefing(
    client: httpx.AsyncClient, db_sessionmaker: Sessions
) -> None:
    run = await seed_run(db_sessionmaker, briefing_status="needs_review")
    await seed_proposal(db_sessionmaker, run, 0)
    html = await page(client)
    assert "Held for review" in html
    assert "proposal-" not in html
    assert "Approve" not in html


@pytest.mark.db
async def test_approve_route_executes_and_redirects(
    client: httpx.AsyncClient, db_sessionmaker: Sessions
) -> None:
    run = await seed_run(db_sessionmaker)
    pid = await seed_proposal(db_sessionmaker, run, 0, args={"title": "Book the room"})
    response = await post(client, pid, "approve")
    assert response.status_code == 303
    assert response.headers["location"] == f"/#proposal-{pid}"
    html = card(await page(client), pid)
    assert "executed" in html
    assert buttons(html) == {"Undo"}
    async with db_sessionmaker() as session:
        assert await session.scalar(select(func.count()).select_from(Task)) == 1


@pytest.mark.db
async def test_reject_and_undo_routes(client: httpx.AsyncClient, db_sessionmaker: Sessions) -> None:
    run = await seed_run(db_sessionmaker)
    first = await seed_proposal(db_sessionmaker, run, 0)
    second = await seed_proposal(db_sessionmaker, run, 1)
    assert (await post(client, first, "reject")).status_code == 303
    assert "rejected" in card(await page(client), first)
    assert (await post(client, second, "approve")).status_code == 303
    assert (await post(client, second, "undo")).status_code == 303
    html = card(await page(client), second)
    assert "undone" in html
    assert buttons(html) == set()
    async with db_sessionmaker() as session:
        assert await session.scalar(select(func.count()).select_from(Task)) == 0


@pytest.mark.db
async def test_approve_twice_returns_409(
    client: httpx.AsyncClient, db_sessionmaker: Sessions
) -> None:
    run = await seed_run(db_sessionmaker)
    pid = await seed_proposal(db_sessionmaker, run, 0)
    assert (await post(client, pid, "approve")).status_code == 303
    response = await post(client, pid, "approve")
    assert response.status_code == 409
    assert REFUSAL_MESSAGES["not_proposed"] in response.text


@pytest.mark.db
async def test_route_responses_by_result(
    app: FastAPI, client: httpx.AsyncClient, db_sessionmaker: Sessions
) -> None:
    run = await seed_run(db_sessionmaker)
    # task_not_found: a terminal failure shown on the card.
    missing = await seed_proposal(
        db_sessionmaker,
        run,
        0,
        kind="update_task",
        args={"task_id": str(uuid.uuid4()), "title": "x"},
    )
    response = await post(client, missing, "approve")
    assert response.status_code == 303
    assert STATUS_MESSAGES["task_not_found"] in card(await page(client), missing)
    # commit_unknown: the executor leaves `unknown` in the database; the card offers Retry.
    unknown = await seed_proposal(db_sessionmaker, run, 1, status="approved")
    real = app.state.executor
    app.state.executor = MarkingExecutor(db_sessionmaker)
    response = await post(client, unknown, "retry")
    assert response.status_code == 303
    assert buttons(card(await page(client), unknown)) == {"Retry"}
    assert STATUS_MESSAGES["commit_unknown"] in card(await page(client), unknown)
    app.state.executor = real
    # undo_expired: 409.
    old = await seed_apply_card(db_sessionmaker, run, 2, timedelta(hours=25))
    response = await post(client, old, "undo")
    assert response.status_code == 409
    assert REFUSAL_MESSAGES["undo_expired"] in response.text
    # expired: a page left open past expiry is refused on Approve and Retry.
    stale = await seed_proposal(
        db_sessionmaker, run, 3, expires_at=datetime.now(UTC) - timedelta(minutes=1)
    )
    response = await post(client, stale, "approve")
    assert response.status_code == 409
    assert REFUSAL_MESSAGES["expired"] in response.text
    stale_approved = await seed_proposal(
        db_sessionmaker,
        run,
        4,
        status="approved",
        expires_at=datetime.now(UTC) - timedelta(minutes=1),
    )
    response = await post(client, stale_approved, "retry")
    assert response.status_code == 409
    assert REFUSAL_MESSAGES["expired"] in response.text


@pytest.mark.db
async def test_unknown_and_malformed_ids_are_404(client: httpx.AsyncClient) -> None:
    for action in ("approve", "reject", "retry", "undo"):
        assert (await post(client, uuid.uuid4(), action)).status_code == 404
        assert (await post(client, "not-a-uuid", action)).status_code == 404


class MarkingExecutor:
    """Leaves a proposal `unknown`/`commit_unknown` in the database, as a lost commit does."""

    def __init__(self, maker: Sessions) -> None:
        self._maker = maker

    async def execute(self, proposal_id: uuid.UUID) -> ActionResult:
        async with self._maker() as session:
            await session.execute(
                update(ActionProposal)
                .where(ActionProposal.id == proposal_id)
                .values(status="unknown", error_code="commit_unknown")
            )
            await session.commit()
        return ActionResult("unknown", "commit_unknown")


class StubExecutor:
    def __init__(self, result: ActionResult | None = None, error: Exception | None = None) -> None:
        self.result = result or ActionResult("executed")
        self.error = error

    async def _do(self, proposal_id: uuid.UUID) -> ActionResult:
        if self.error is not None:
            raise self.error
        return self.result

    approve = reject = execute = undo = _do

    async def reconcile_pending(self) -> int:
        return 0


@pytest.fixture
def sync_client() -> Iterator[TestClient]:
    app = create_app(make_settings(), None)
    app.state.briefing_store = EmptyBriefingStore()
    app.state.run_store = EmptyRunStore()
    app.state.executor = StubExecutor()
    with TestClient(app, follow_redirects=False) as c:
        yield c


ACTIONS = ("approve", "reject", "retry", "undo")


def test_routes_require_login_and_same_origin(sync_client: TestClient) -> None:
    pid = uuid.uuid4()
    for action in ACTIONS:
        anonymous = sync_client.post(f"/proposals/{pid}/{action}", headers=SAME_ORIGIN)
        assert anonymous.status_code == 303
        assert anonymous.headers["location"] == "/login"
    login(sync_client)
    for action in ACTIONS:
        url = f"/proposals/{pid}/{action}"
        assert sync_client.post(url).status_code == 403
        assert sync_client.post(url, headers={"Origin": "http://evil.example"}).status_code == 403
        assert sync_client.post(url, headers=SAME_ORIGIN).status_code == 303


def test_refusal_messages_cover_every_code() -> None:
    assert set(REFUSAL_MESSAGES) == REFUSAL_CODES


def test_refused_result_is_409_with_fixed_message(sync_client: TestClient) -> None:
    login(sync_client)
    pid = uuid.uuid4()
    for code in sorted(REFUSAL_CODES - {"not_found"}):
        sync_client.app.state.executor = StubExecutor(ActionResult("refused", code))  # type: ignore[attr-defined]
        response = sync_client.post(f"/proposals/{pid}/approve", headers=SAME_ORIGIN)
        assert response.status_code == 409
        assert REFUSAL_MESSAGES[code] in response.text
    sync_client.app.state.executor = StubExecutor(ActionResult("refused", "not_found"))  # type: ignore[attr-defined]
    assert sync_client.post(f"/proposals/{pid}/approve", headers=SAME_ORIGIN).status_code == 404


def test_approve_during_db_outage_is_503(sync_client: TestClient) -> None:
    login(sync_client)
    sync_client.app.state.executor = StubExecutor(  # type: ignore[attr-defined]
        error=OperationalError(f"UPDATE {REASON_MARKER}", None, ConnectionError("down"))
    )
    for action in ("approve", "reject"):
        response = sync_client.post(f"/proposals/{uuid.uuid4()}/{action}", headers=SAME_ORIGIN)
        assert response.status_code == 503
        assert response.headers["retry-after"] == "30"
        assert REASON_MARKER not in response.text


@pytest.mark.db
async def test_run_page_shows_steps_codes_and_audit(
    client: httpx.AsyncClient, db_sessionmaker: Sessions
) -> None:
    run = await seed_run(db_sessionmaker)
    now = datetime.now(UTC)
    await RunStore(db_sessionmaker).record_step(
        run, "generate", "ok", now, now, {"call": "draft", "attempts": 2, "fallback": "none"}
    )
    pid = await seed_proposal(
        db_sessionmaker,
        run,
        0,
        kind="update_task",
        args={"title": TITLE_MARKER, "notes": NOTES_MARKER, "task_id": str(uuid.uuid4())},
        reason=REASON_MARKER,
        status="failed",
        error_code="task_not_found",
    )
    done = await seed_proposal(
        db_sessionmaker, run, 1, args={"title": TITLE_MARKER}, reason=REASON_MARKER
    )
    assert (await post(client, done, "approve")).status_code == 303
    assert (await post(client, done, "undo")).status_code == 303
    response = await client.get(f"/runs/{run}")
    html = response.text
    assert "attempts=2" in html and "fallback=none" in html
    assert str(pid) in html and str(done) in html
    assert "task_not_found" in html
    assert "apply executed" not in html  # the apply row is `undone` after the undo
    assert "apply undone" in html and "undo executed" in html
    assert re.search(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", html)
    for marker in (REASON_MARKER, TITLE_MARKER, NOTES_MARKER):
        assert marker not in html


@pytest.mark.db
async def test_failed_undo_shows_notice_on_that_card_only(
    app: FastAPI, client: httpx.AsyncClient, db_sessionmaker: Sessions
) -> None:
    run = await seed_run(db_sessionmaker)
    target = await seed_apply_card(db_sessionmaker, run, 0, timedelta(hours=1))
    other = await seed_apply_card(db_sessionmaker, run, 1, timedelta(hours=1))
    app.state.executor = StubExecutor(ActionResult("failed", "db_unavailable"))
    response = await post(client, target, "undo")
    assert response.status_code == 303
    location = response.headers["location"]
    assert location == f"/?notice=db_unavailable&proposal={target}#proposal-{target}"
    html = (await client.get(location.split("#")[0])).text
    assert STATUS_MESSAGES["db_unavailable"] in card(html, target)
    assert STATUS_MESSAGES["db_unavailable"] not in card(html, other)
    assert STATUS_MESSAGES["db_unavailable"] not in (await page(client))


@pytest.mark.db
async def test_forged_notice_shows_nothing(
    client: httpx.AsyncClient, db_sessionmaker: Sessions
) -> None:
    run = await seed_run(db_sessionmaker)
    pid = await seed_apply_card(db_sessionmaker, run, 0, timedelta(hours=1))
    for query in (
        f"notice=<script>alert(1)</script>&proposal={pid}",
        f"notice=not_a_code&proposal={pid}",
        "notice=db_unavailable&proposal=<script>",
        f"notice=db_unavailable&proposal={uuid.uuid4()}",
        "notice=db_unavailable",
    ):
        response = await client.get(f"/?{query}")
        assert response.status_code == 200
        assert not any(message in response.text for message in STATUS_MESSAGES.values())
        assert "<script>alert" not in response.text
        assert "not_a_code" not in response.text


@pytest.mark.db
async def test_stale_undo_notice_on_undone_card_shows_nothing(
    client: httpx.AsyncClient, db_sessionmaker: Sessions
) -> None:
    run = await seed_run(db_sessionmaker)
    pid = await seed_apply_card(db_sessionmaker, run, 0, timedelta(hours=1), "undone")
    response = await client.get(f"/?notice=db_unavailable&proposal={pid}")
    assert response.status_code == 200
    assert not any(message in card(response.text, pid) for message in STATUS_MESSAGES.values())


@pytest.mark.db
async def test_commit_unknown_notice_hidden_on_executed_undo_card(
    client: httpx.AsyncClient, db_sessionmaker: Sessions
) -> None:
    run = await seed_run(db_sessionmaker)
    pid = await seed_apply_card(db_sessionmaker, run, 0, timedelta(hours=1))
    response = await client.get(f"/?notice=commit_unknown&proposal={pid}")
    assert response.status_code == 200
    assert "Undo" in card(response.text, pid)
    assert STATUS_MESSAGES["commit_unknown"] not in card(response.text, pid)

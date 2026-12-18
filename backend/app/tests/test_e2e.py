"""Spec 016 (I8): escalation and approval end to end, through the real stores and web app.

Role fakes stand in for the models; the run store, briefing store, executor and web app are
the real ones. Both tests need Postgres (CI).
"""

import json
import re
from collections.abc import AsyncIterator
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.features.approvals.executor import Executor
from backend.app.features.briefing.graph import GraphDeps
from backend.app.features.briefing.service import RunResult, run_briefing
from backend.app.features.briefing.store import SqlBriefingStore
from backend.app.features.briefing.tests.fakes import (
    TZ,
    TaskLoader,
    classifier_reply,
    judge_reply,
)
from backend.app.features.calendar.fixture import FixtureCalendarSource
from backend.app.features.db.models import ActionProposal
from backend.app.features.llm.fake import FakeLlm
from backend.app.features.runs.limits import RunLimits
from backend.app.features.runs.repo import RunStore
from backend.app.features.web.app import create_app
from backend.app.features.web.testing import SAME_ORIGIN, TOKEN, make_settings

Sessions = async_sessionmaker[AsyncSession]
ITEM_TEXTS = ("Finish the report", "Review the notes")
NEW_TASK = "Book the review room"


def today() -> date:
    return datetime.now(ZoneInfo(TZ)).date()


def draft(day: date, proposals: list[dict[str, Any]] | None = None) -> str:
    """A draft for today: two items citing task t1."""
    body: dict[str, Any] = {
        "date": day.isoformat(),
        "items": [
            {
                "text": text,
                "label": "observed",
                "sources": [{"kind": "task", "id": "t1"}],
                "priority": 2,
            }
            for text in ITEM_TEXTS
        ],
    }
    if proposals is not None:
        body["proposals"] = proposals
    return json.dumps(body)


def create_task_proposal() -> dict[str, Any]:
    return {
        "kind": "create_task",
        "args": {"title": NEW_TASK},
        "reason": "The report needs a review",
        "sources": [{"kind": "task", "id": "t1"}],
    }


async def run_with(
    maker: Sessions,
    day: date,
    *,
    llm: FakeLlm,
    classifier: FakeLlm,
    judge: FakeLlm | None = None,
) -> RunResult:
    deps = GraphDeps(
        load_tasks=TaskLoader(),
        calendar=FixtureCalendarSource([]),
        llm=llm,
        store=SqlBriefingStore(maker),
        runs=RunStore(maker),
        limits=RunLimits(),
        classifier=classifier,
        judge=judge,
    )
    return await run_briefing(deps, InMemorySaver(), run_date=day, tz=TZ)


@pytest.fixture
async def client(db_sessionmaker: Sessions) -> AsyncIterator[httpx.AsyncClient]:
    app: FastAPI = create_app(make_settings(), db_sessionmaker)
    app.state.executor = Executor(db_sessionmaker, memory=None)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
        response = await c.post("/login", data={"token": TOKEN}, headers=SAME_ORIGIN)
        assert response.status_code == 303
        yield c


@pytest.mark.db
async def test_e2e_escalated_run_published_from_web(
    client: httpx.AsyncClient, db_sessionmaker: Sessions
) -> None:
    day = today()
    result = await run_with(
        db_sessionmaker,
        day,
        llm=FakeLlm([draft(day)]),
        classifier=FakeLlm([classifier_reply("ok", "unsure")]),
        judge=FakeLlm([judge_reply({"item:1": "unsure"})]),
    )
    assert (result.status, result.verdict) == ("succeeded", "escalate")
    held = (await client.get("/")).text
    assert "Held for review" in held and ">Publish</button>" in held
    run_id = re.search(r'name="run_id" value="([0-9a-f-]{36})"', held)
    action = re.search(r'action="(/briefings/[0-9a-f-]{36}/review)"', held)
    assert run_id is not None and action is not None
    assert run_id.group(1) == str(result.run_id)
    published = await client.post(
        action.group(1),
        data={"run_id": run_id.group(1), "action": "publish"},
        headers=SAME_ORIGIN,
    )
    assert published.status_code == 303
    page = (await client.get("/")).text
    assert "Held for review" not in page
    assert all(text in page for text in ITEM_TEXTS)
    run_page = (await client.get(f"/runs/{result.run_id}")).text
    assert "<dd>escalate</dd>" in run_page


@pytest.mark.db
async def test_e2e_proposal_approved_executed_and_undone(
    client: httpx.AsyncClient, db_sessionmaker: Sessions
) -> None:
    day = today()
    result = await run_with(
        db_sessionmaker,
        day,
        llm=FakeLlm([draft(day, [create_task_proposal()])]),
        classifier=FakeLlm([classifier_reply("ok", "ok", proposals=["ok"])]),
    )
    assert (result.status, result.verdict) == ("succeeded", "allow")
    async with db_sessionmaker() as session:
        proposal_id = await session.scalar(
            select(ActionProposal.id).where(ActionProposal.run_id == result.run_id)
        )
    assert proposal_id is not None
    page = (await client.get("/")).text
    assert f'id="proposal-{proposal_id}"' in page and ">Approve</button>" in page
    assert NEW_TASK not in (await client.get("/tasks")).text
    approve = await client.post(f"/proposals/{proposal_id}/approve", headers=SAME_ORIGIN)
    assert approve.status_code == 303
    assert NEW_TASK in (await client.get("/tasks")).text
    assert ">Undo</button>" in (await client.get("/")).text
    undo = await client.post(f"/proposals/{proposal_id}/undo", headers=SAME_ORIGIN)
    assert undo.status_code == 303
    assert NEW_TASK not in (await client.get("/tasks")).text
    run_page = (await client.get(f"/runs/{result.run_id}")).text
    assert str(proposal_id) in run_page
    assert "apply undone" in run_page and "undo executed" in run_page
    audit_row = re.search(
        rf"{proposal_id}</td><td>create_task</td><td>executed</td>"
        r"\s*<td>[^<]*</td><td>[^<]+</td>\s*<td>(\d{4}-\d{2}-\d{2}T[^<]+)</td>",
        run_page,
    )
    assert audit_row is not None, "the Decided cell of the proposal row is empty"
    async with db_sessionmaker() as session:
        decided_at = await session.scalar(
            select(ActionProposal.decided_at).where(ActionProposal.id == proposal_id)
        )
    assert decided_at is not None

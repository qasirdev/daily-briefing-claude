"""Spec 016 (I6): a runaway run stops at its limits while the web app keeps serving."""

import asyncio
import time
from decimal import Decimal
from typing import Any

import httpx
from langgraph.checkpoint.memory import InMemorySaver

from backend.app.features.briefing.service import run_briefing
from backend.app.features.briefing.tests.fakes import RUN_DATE, TZ, FakeRuns, make_deps
from backend.app.features.llm.client import LlmReply, LlmUsage
from backend.app.features.runs.limits import RunLimits
from backend.app.features.web.app import create_app
from backend.app.features.web.testing import (
    SAME_ORIGIN,
    TOKEN,
    EmptyBriefingStore,
    EmptyRunStore,
    make_settings,
)

STEP_TIMEOUT_S = 2.0
GET_BOUND_S = 0.5
GETS = 5


class GatedInvalidLlm:
    """The first call waits on `release` (a call in flight); every call returns a non-briefing."""

    def __init__(self) -> None:
        self.calls = 0
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def complete(
        self, *, system: str, user: str, json_schema: dict[str, Any] | None = None
    ) -> LlmReply:
        self.calls += 1
        if self.calls == 1:
            self.started.set()
            await self.release.wait()
        return LlmReply("not json", "fake/model", LlmUsage(0, 0, Decimal("0.001")))


async def test_runaway_run_stops_at_limits_while_web_serves() -> None:
    llm = GatedInvalidLlm()
    runs = FakeRuns()
    deps = make_deps(llm, runs=runs, limits=RunLimits(max_llm_calls=2, timeout_s=5.0))
    app = create_app(make_settings(), None)
    app.state.briefing_store = EmptyBriefingStore()
    app.state.run_store = EmptyRunStore()
    run = asyncio.create_task(run_briefing(deps, InMemorySaver(), run_date=RUN_DATE, tz=TZ))
    durations: list[float] = []
    statuses: list[int] = []

    async def serve_pages(client: httpx.AsyncClient) -> None:
        for _ in range(GETS):
            started = time.monotonic()
            response = await client.get("/")
            durations.append(time.monotonic() - started)
            statuses.append(response.status_code)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        login = await client.post("/login", data={"token": TOKEN}, headers=SAME_ORIGIN)
        assert login.status_code == 303
        await asyncio.wait_for(llm.started.wait(), STEP_TIMEOUT_S)
        await asyncio.wait_for(serve_pages(client), STEP_TIMEOUT_S)
        # Every page was served while the run sat inside its first model call.
        assert llm.calls == 1 and not run.done()
        llm.release.set()
    result = await asyncio.wait_for(run, STEP_TIMEOUT_S)
    assert statuses == [200] * GETS
    assert all(d < GET_BOUND_S for d in durations), durations
    assert (result.status, result.error_code) == ("failed", "budget_calls")
    assert llm.calls == 2
    assert runs.finished[result.run_id] == ("failed", None, "budget_calls")

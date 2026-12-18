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

CALL_DELAY_S = 0.1
GET_BOUND_S = 0.5
GETS = 5


class SlowInvalidLlm:
    """Every call takes `CALL_DELAY_S` and returns text that is not a briefing."""

    def __init__(self) -> None:
        self.calls = 0

    async def complete(
        self, *, system: str, user: str, json_schema: dict[str, Any] | None = None
    ) -> LlmReply:
        self.calls += 1
        await asyncio.sleep(CALL_DELAY_S)
        return LlmReply("not json", "fake/model", LlmUsage(0, 0, Decimal("0.001")))


async def test_runaway_run_stops_at_limits_while_web_serves() -> None:
    llm = SlowInvalidLlm()
    runs = FakeRuns()
    deps = make_deps(llm, runs=runs, limits=RunLimits(max_llm_calls=2, timeout_s=5.0))
    app = create_app(make_settings(), None)
    app.state.briefing_store = EmptyBriefingStore()
    app.state.run_store = EmptyRunStore()
    run = asyncio.create_task(run_briefing(deps, InMemorySaver(), run_date=RUN_DATE, tz=TZ))
    durations: list[float] = []
    statuses: list[int] = []
    run_live: list[bool] = []
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        login = await client.post("/login", data={"token": TOKEN}, headers=SAME_ORIGIN)
        assert login.status_code == 303
        for _ in range(GETS):
            started = time.monotonic()
            response = await client.get("/")
            durations.append(time.monotonic() - started)
            statuses.append(response.status_code)
            run_live.append(not run.done())
            await asyncio.sleep(0.02)
    result = await run
    assert statuses == [200] * GETS
    assert run_live[0], "the run ended before the first page was served"
    assert all(d < GET_BOUND_S for d in durations), durations
    assert (result.status, result.error_code) == ("failed", "budget_calls")
    assert llm.calls == 2
    assert runs.finished[result.run_id] == ("failed", None, "budget_calls")

"""Spec 019: the committed recording replays to a published briefing with proposals."""

import json
import re
from datetime import date

import pytest
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver

from backend.app.features.briefing.graph import BriefingState, GraphDeps, build_graph
from backend.app.features.briefing.schema import TaskInput
from backend.app.features.briefing.store import MemoryBriefingStore
from backend.app.features.demo.replay import DEMO_RECORDING, role_llms
from backend.app.features.demo.seed import DEMO_TASKS, FIXTURE_DATE, demo_calendar
from backend.app.features.evals.runner import parse_recording
from backend.app.features.llm.fake import FakeLlm

TZ = "Europe/London"


async def _replay(today: date) -> tuple[BriefingState, int]:
    roles = role_llms(DEMO_RECORDING, today=today)

    async def load_tasks() -> list[TaskInput]:
        return [
            TaskInput(id=str(i), title=t, notes=n or "", due_date=None, priority=p)
            for i, t, n, _due, p in DEMO_TASKS
        ]

    deps = GraphDeps(
        load_tasks=load_tasks,
        calendar=demo_calendar(today, TZ),
        llm=roles.briefing,
        classifier=roles.classifier,
        judge=roles.judge,
        store=MemoryBriefingStore(),
        runs=None,
    )
    start: BriefingState = {
        "run_id": "00000000-0000-4000-8000-000000000001",
        "run_date": today.isoformat(),
        "tz": TZ,
        "attempts": 0,
        "problems": [],
    }
    config: RunnableConfig = {"configurable": {"thread_id": "demo"}}
    graph = build_graph(deps).compile(checkpointer=InMemorySaver())
    state: BriefingState = await graph.ainvoke(start, config)  # type: ignore[assignment]
    assert isinstance(roles.judge, FakeLlm)
    return state, len(roles.judge.calls)


@pytest.mark.parametrize("today", [date(2027, 1, 11), date(2027, 7, 12), date(2026, 12, 19)])
async def test_recording_replays_to_allow_with_proposals(today: date) -> None:
    state, judge_calls = await _replay(today)
    assert state["outcome"] == "persist" and state["verdict"] == "allow"
    assert state["problems"] == []
    draft = state["draft"]
    assert draft is not None and draft["date"] == today.isoformat()
    assert len(draft["items"]) == 7 and len(draft["proposals"]) == 2
    assert judge_calls == 1  # the flagged vendor call goes to the judge, which passes it


def test_recording_cites_only_seeded_tasks_and_fixture_events() -> None:
    entries = parse_recording(json.loads(DEMO_RECORDING.read_text(encoding="utf-8")))
    assert [role for role, _ in entries] == ["briefing", "classifier", "judge"]
    briefing = json.loads(entries[0][1])
    assert briefing["date"] == FIXTURE_DATE.isoformat()
    task_ids = {str(task_id) for task_id, *_ in DEMO_TASKS}
    event_ids = {e.id for e in demo_calendar(FIXTURE_DATE, TZ).events}
    for entry in [*briefing["items"], *briefing["proposals"]]:
        for source in entry["sources"]:
            assert source["id"] in (task_ids if source["kind"] == "task" else event_ids)


def test_demo_recordings_contain_only_invented_data() -> None:
    raw = DEMO_RECORDING.read_text(encoding="utf-8")
    for match in re.finditer(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)", raw):
        assert match.group(1) == "example.com", match.group(0)
    for match in re.finditer(r"https?://([^/\s\"\\]+)", raw):
        assert match.group(1) == "example.com", match.group(0)

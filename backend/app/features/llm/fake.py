"""Scripted LLM for tests: replays canned replies and records calls."""

from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from backend.app.features.llm.client import LlmReply, LlmUsage


class FakeLlm:
    def __init__(
        self,
        replies: Sequence[str | LlmReply | Exception],
        model: str = "fake/model",
        cost: Decimal = Decimal("0.001"),
    ) -> None:
        self._replies = list(replies)
        self._model = model
        self._cost = cost
        self.calls: list[tuple[str, str]] = []

    async def complete(
        self, *, system: str, user: str, json_schema: dict[str, Any] | None = None
    ) -> LlmReply:
        self.calls.append((system, user))
        if not self._replies:
            raise AssertionError("FakeLlm has no more replies")
        reply = self._replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, LlmReply):
            return reply
        return LlmReply(reply, self._model, LlmUsage(0, 0, self._cost))

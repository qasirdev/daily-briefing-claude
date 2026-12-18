"""Per-run limits on model calls, cost and wall-clock time (spec 009).

A model call is one logical call: the client's own retries and local fallback happen
inside one reservation. A call that raises keeps its reservation, so failed calls count.
"""

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from backend.app.features.config.settings import Settings
    from backend.app.features.llm.client import LlmReply, LlmUsage

BudgetCode = Literal["budget_calls", "budget_cost"]
ReserveResult = Literal["ok", "budget_calls", "budget_cost"]

# A run that failed with one of these is final: it is never resumed.
TERMINAL_ERROR_CODES = frozenset({"budget_calls", "budget_cost"})


@dataclass(frozen=True)
class RunLimits:
    max_llm_calls: int = 10
    max_cost_usd: Decimal = Decimal("0.05")
    timeout_s: float = 300.0

    @classmethod
    def from_settings(cls, settings: "Settings") -> "RunLimits":
        return cls(settings.run_max_llm_calls, settings.run_max_cost_usd, settings.run_timeout_s)


class BudgetExceededError(Exception):
    """The run spent its call or cost budget; the message is the code only."""

    def __init__(self, code: BudgetCode) -> None:
        super().__init__(code)
        self.code: BudgetCode = code


class LimitRecorder(Protocol):
    async def reserve_llm_call(
        self, run_id: uuid.UUID, max_calls: int, max_cost: Decimal
    ) -> ReserveResult: ...

    async def add_usage(self, run_id: uuid.UUID, usage: "LlmUsage", model: str) -> Decimal: ...


class MemoryLimitRecorder:
    """Counters in memory, for graphs that run without a run store (tests, evals)."""

    def __init__(self) -> None:
        self.calls = 0
        self.cost = Decimal("0")

    async def reserve_llm_call(
        self, run_id: uuid.UUID, max_calls: int, max_cost: Decimal
    ) -> ReserveResult:
        if self.calls >= max_calls:
            return "budget_calls"
        if self.cost >= max_cost:
            return "budget_cost"
        self.calls += 1
        return "ok"

    async def add_usage(self, run_id: uuid.UUID, usage: "LlmUsage", model: str) -> Decimal:
        self.cost += usage.cost_usd
        return self.cost


async def limited_call(
    recorder: LimitRecorder,
    run_id: uuid.UUID,
    limits: RunLimits,
    call: Callable[[], Awaitable["LlmReply"]],
) -> "LlmReply":
    """Reserve a call, make it, record its usage; raise when a budget is spent.

    A refused reservation raises before `call` is awaited. A reply that takes the run's
    cost over the cap is recorded, then the run fails with `budget_cost`.
    """
    reserved = await recorder.reserve_llm_call(run_id, limits.max_llm_calls, limits.max_cost_usd)
    if reserved != "ok":
        raise BudgetExceededError(reserved)
    reply = await call()
    total = await recorder.add_usage(run_id, reply.usage, reply.model)
    if total > limits.max_cost_usd:
        raise BudgetExceededError("budget_cost")
    return reply

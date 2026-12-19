"""Run records: one row per briefing run plus its steps (spec 009)."""

import uuid
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal

from sqlalchemy import ARRAY, String, any_, case, false, func, literal, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.features.db.models import Run, RunStep
from backend.app.features.runs.limits import TERMINAL_ERROR_CODES, ReserveResult
from backend.app.features.runs.tracing import StepStatus

if TYPE_CHECKING:
    from backend.app.features.llm.client import LlmUsage


@dataclass(frozen=True)
class StepView:
    id: int
    name: str
    status: str
    started_at: datetime
    finished_at: datetime
    detail: dict[str, Any]


@dataclass(frozen=True)
class RunView:
    id: uuid.UUID
    run_date: date
    status: str
    started_at: datetime
    finished_at: datetime | None
    models: str | None
    prompt_version: str | None
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal
    verdict: str | None
    error_code: str | None
    llm_calls: int
    degraded: bool
    steps: list[StepView]
    # The latest step recorded `ok`: where a resume picks up after (None: from the start).
    last_confirmed_step: str | None


@dataclass(frozen=True)
class RunSummary:
    """One row of the run history page: no steps, no model text."""

    id: uuid.UUID
    run_date: date
    status: str
    verdict: str | None
    cost_usd: Decimal
    llm_calls: int
    started_at: datetime
    finished_at: datetime | None


@dataclass(frozen=True)
class RunState:
    status: str
    error_code: str | None


# Steps recorded after the graph finished (spec 017 delivery). They are listed with the run
# but never count as its last confirmed step, which names where a resume picks up (I3).
POST_RUN_STEPS = frozenset({"deliver"})


def _view(run: Run, steps: list[RunStep]) -> RunView:
    confirmed = [s.name for s in steps if s.status == "ok" and s.name not in POST_RUN_STEPS]
    return RunView(
        id=run.id,
        run_date=run.run_date,
        status=run.status,
        started_at=run.started_at,
        finished_at=run.finished_at,
        models=run.models,
        prompt_version=run.prompt_version,
        input_tokens=run.input_tokens,
        output_tokens=run.output_tokens,
        cost_usd=run.cost_usd,
        verdict=run.verdict,
        error_code=run.error_code,
        llm_calls=run.llm_calls,
        degraded=run.degraded,
        steps=[
            StepView(s.id, s.name, s.status, s.started_at, s.finished_at, dict(s.detail))
            for s in steps
        ],
        last_confirmed_step=confirmed[-1] if confirmed else None,
    )


def _require_row(result: Any, run_id: uuid.UUID) -> None:
    if result.rowcount == 0:
        raise LookupError(f"unknown run {run_id}")


class RunStore:
    """Wraps a sessionmaker; every method uses one short session and commits."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessionmaker = sessionmaker

    async def create_run(self, run_date: date, prompt_version: str) -> uuid.UUID:
        async with self._sessionmaker() as session:
            run = Run(run_date=run_date, status="in_progress", prompt_version=prompt_version)
            session.add(run)
            await session.commit()
            return run.id

    async def record_step(
        self,
        run_id: uuid.UUID,
        name: str,
        status: StepStatus,
        started_at: datetime,
        finished_at: datetime,
        detail: dict[str, int | str | float],
    ) -> None:
        async with self._sessionmaker() as session:
            session.add(
                RunStep(
                    run_id=run_id,
                    name=name,
                    status=status,
                    started_at=started_at,
                    finished_at=finished_at,
                    detail=dict(detail),
                )
            )
            await session.commit()

    async def reserve_llm_call(
        self, run_id: uuid.UUID, max_calls: int, max_cost: Decimal
    ) -> ReserveResult:
        """Count one model call if the run has budget left, in one conditional UPDATE.

        Concurrent reservations serialise on the row lock, so the cap is never exceeded.
        With no budget left, the code names the spent budget (calls checked first).
        """
        async with self._sessionmaker() as session:
            reserved = await session.scalar(
                update(Run)
                .where(Run.id == run_id, Run.llm_calls < max_calls, Run.cost_usd < max_cost)
                .values(llm_calls=Run.llm_calls + 1)
                .returning(Run.llm_calls)
            )
            await session.commit()
            if reserved is not None:
                return "ok"
            row = (
                await session.execute(select(Run.llm_calls).where(Run.id == run_id))
            ).one_or_none()
        if row is None:
            raise LookupError(f"unknown run {run_id}")
        return "budget_calls" if row.llm_calls >= max_calls else "budget_cost"

    async def add_usage(self, run_id: uuid.UUID, usage: "LlmUsage", model: str) -> Decimal:
        """Add one call's tokens and cost; return the run's cumulative cost.

        One UPDATE does the arithmetic and the models list in SQL, so concurrent calls
        serialise on the row lock and never lose an update.
        """
        known = literal(model, String).op("=")(
            any_(func.string_to_array(Run.models, ",", type_=ARRAY(String)))
        )
        models = case(
            (Run.models.is_(None), model),
            (known, Run.models),
            else_=Run.models + "," + model,
        )
        async with self._sessionmaker() as session:
            total = await session.scalar(
                update(Run)
                .where(Run.id == run_id)
                .values(
                    input_tokens=Run.input_tokens + usage.input_tokens,
                    output_tokens=Run.output_tokens + usage.output_tokens,
                    cost_usd=Run.cost_usd + usage.cost_usd,
                    models=models,
                )
                .returning(Run.cost_usd)
            )
            await session.commit()
        if total is None:
            raise LookupError(f"unknown run {run_id}")
        return Decimal(total)

    async def finish_run(
        self,
        run_id: uuid.UUID,
        status: Literal["succeeded", "failed"],
        verdict: Literal["allow", "escalate", "block"] | None,
        error_code: str | None,
    ) -> None:
        async with self._sessionmaker() as session:
            result = await session.execute(
                update(Run)
                .where(Run.id == run_id)
                .values(
                    status=status,
                    verdict=verdict,
                    error_code=error_code,
                    finished_at=func.now(),
                )
            )
            _require_row(result, run_id)
            await session.commit()

    async def mark_degraded(self, run_id: uuid.UUID, degraded: bool = True) -> None:
        """Set whether the run was built from incomplete inputs (reasons live in step detail).

        `False` clears a flag left by an earlier attempt that a clean re-run replaced.
        """
        async with self._sessionmaker() as session:
            result = await session.execute(
                update(Run).where(Run.id == run_id).values(degraded=degraded)
            )
            _require_row(result, run_id)
            await session.commit()

    async def reopen_run(self, run_id: uuid.UUID) -> bool:
        """Set a failed, resumable run back to `in_progress` before it is resumed.

        One conditional UPDATE: only a `failed` run whose error code is not terminal (a
        budget code) is reopened; its `error_code`, `finished_at` and `verdict` are cleared. Returns
        whether a row changed. A crash during the resumed invocation then leaves the run
        `in_progress`, so the next resume records the interrupted step as `unknown`.
        """
        async with self._sessionmaker() as session:
            reopened = await session.scalar(
                update(Run)
                .where(
                    Run.id == run_id,
                    Run.status == "failed",
                    Run.error_code.is_not(None),
                    Run.error_code.not_in(sorted(TERMINAL_ERROR_CODES)),
                )
                .values(status="in_progress", error_code=None, finished_at=None, verdict=None)
                .returning(Run.id)
            )
            await session.commit()
        return reopened is not None

    async def find_run_for_day(self, run_date: date) -> Run | None:
        async with self._sessionmaker() as session:
            result = await session.execute(
                select(Run)
                .where(Run.run_date == run_date)
                .order_by(Run.started_at.desc(), Run.id.desc())
                .limit(1)
            )
            return result.scalar_one_or_none()

    async def has_succeeded_run(self, run_date: date) -> bool:
        """True if any full (not degraded) run for the date succeeded, whatever ran after it.

        A degraded run does not count, so a later run can produce the full briefing.
        """
        async with self._sessionmaker() as session:
            found = await session.scalar(
                select(Run.id)
                .where(
                    Run.run_date == run_date,
                    Run.status == "succeeded",
                    Run.degraded == false(),
                )
                .limit(1)
            )
            return found is not None

    async def run_ids_before(self, cutoff: date) -> list[uuid.UUID]:
        """Ids of every run whose `run_date` is before `cutoff` (for checkpoint pruning)."""
        async with self._sessionmaker() as session:
            result = await session.execute(select(Run.id).where(Run.run_date < cutoff))
            return list(result.scalars())

    async def run_exists(self, run_id: uuid.UUID) -> bool:
        async with self._sessionmaker() as session:
            found = await session.scalar(select(Run.id).where(Run.id == run_id))
            return found is not None

    async def run_state(self, run_id: uuid.UUID) -> RunState | None:
        async with self._sessionmaker() as session:
            row = (
                await session.execute(select(Run.status, Run.error_code).where(Run.id == run_id))
            ).one_or_none()
        return None if row is None else RunState(row.status, row.error_code)

    async def get_run(self, run_id: uuid.UUID) -> RunView | None:
        async with self._sessionmaker() as session:
            # One snapshot for the run and its steps.
            await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            run = await session.get(Run, run_id)
            if run is None:
                return None
            result = await session.execute(
                select(RunStep)
                .where(RunStep.run_id == run_id)
                .order_by(RunStep.started_at, RunStep.id)
            )
            return _view(run, list(result.scalars()))

    async def list_runs(
        self, before: datetime | None, *, before_id: uuid.UUID | None = None, limit: int = 20
    ) -> list[RunSummary]:
        """Runs newest first (`started_at`, then `id`).

        `before` keeps only earlier starts; with `before_id` the cursor is the composite
        `(started_at, id) < (before, before_id)`, so runs sharing a start time are not skipped.
        """
        query = select(Run).order_by(Run.started_at.desc(), Run.id.desc()).limit(limit)
        if before is not None and before_id is not None:
            query = query.where(tuple_(Run.started_at, Run.id) < tuple_(before, before_id))
        elif before is not None:
            query = query.where(Run.started_at < before)
        async with self._sessionmaker() as session:
            result = await session.execute(query)
            return [
                RunSummary(
                    r.id,
                    r.run_date,
                    r.status,
                    r.verdict,
                    r.cost_usd,
                    r.llm_calls,
                    r.started_at,
                    r.finished_at,
                )
                for r in result.scalars()
            ]

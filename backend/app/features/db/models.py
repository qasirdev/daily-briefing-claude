"""SQLAlchemy models for tasks, runs, briefings, proposals, executions, feedback and deliveries
(spec 003)."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = (
        CheckConstraint("priority BETWEEN 1 AND 3", name="ck_tasks_priority"),
        CheckConstraint("status IN ('open', 'done')", name="ck_tasks_status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    title: Mapped[str] = mapped_column(String(200))
    notes: Mapped[str | None] = mapped_column(String(2000))
    due_date: Mapped[date | None] = mapped_column(Date)
    priority: Mapped[int] = mapped_column(Integer, default=2, server_default=sql_text("2"))
    status: Mapped[str] = mapped_column(String(10), default="open", server_default="open")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Run(Base):
    __tablename__ = "runs"
    __table_args__ = (
        CheckConstraint("status IN ('in_progress', 'succeeded', 'failed')", name="ck_runs_status"),
        CheckConstraint("verdict IN ('allow', 'escalate', 'block')", name="ck_runs_verdict"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    run_date: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(20))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    models: Mapped[str | None] = mapped_column(String)
    prompt_version: Mapped[str | None] = mapped_column(String)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default=sql_text("0"))
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default=sql_text("0"))
    cost_usd: Mapped[Decimal] = mapped_column(
        Numeric(10, 6), default=Decimal(0), server_default=sql_text("0")
    )
    verdict: Mapped[str | None] = mapped_column(String(10))
    error_code: Mapped[str | None] = mapped_column(String)
    llm_calls: Mapped[int] = mapped_column(Integer, default=0, server_default=sql_text("0"))
    degraded: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sql_text("false"))


class RunStep(Base):
    __tablename__ = "run_steps"
    __table_args__ = (
        CheckConstraint(
            "status IN ('ok', 'error', 'timeout', 'unknown')", name="ck_run_steps_status"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("runs.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String)
    status: Mapped[str] = mapped_column(String(10))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    detail: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default=sql_text("'{}'::jsonb")
    )


class Briefing(Base):
    __tablename__ = "briefings"
    __table_args__ = (
        UniqueConstraint("run_id", name="uq_briefings_run_id"),
        UniqueConstraint("briefing_date", name="uq_briefings_briefing_date"),
        CheckConstraint(
            "status IN ('published', 'needs_review', 'discarded')", name="ck_briefings_status"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("runs.id"))
    briefing_date: Mapped[date] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    status: Mapped[str] = mapped_column(
        String(20), default="published", server_default=sql_text("'published'")
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    items: Mapped[list["BriefingItem"]] = relationship(
        back_populates="briefing",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="BriefingItem.position",
        lazy="selectin",
    )


class BriefingItem(Base):
    __tablename__ = "briefing_items"
    __table_args__ = (
        CheckConstraint("label IN ('observed', 'suggested')", name="ck_briefing_items_label"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    briefing_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("briefings.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(String(500))
    label: Mapped[str] = mapped_column(String(10))
    priority: Mapped[int] = mapped_column(Integer)
    sources: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default=sql_text("'[]'::jsonb")
    )

    briefing: Mapped[Briefing] = relationship(back_populates="items")


class ActionProposal(Base):
    __tablename__ = "action_proposals"
    __table_args__ = (
        UniqueConstraint("run_id", "position", name="uq_action_proposals_run_position"),
        CheckConstraint(
            "kind IN ('create_task', 'update_task', 'complete_task', 'remember')",
            name="ck_action_proposals_kind",
        ),
        CheckConstraint(
            "status IN ('proposed', 'approved', 'executed', 'failed', 'unknown', "
            "'rejected', 'expired')",
            name="ck_action_proposals_status",
        ),
        CheckConstraint("position BETWEEN 0 AND 4", name="ck_action_proposals_position"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("runs.id", ondelete="CASCADE"), index=True
    )
    briefing_date: Mapped[date] = mapped_column(Date)
    position: Mapped[int] = mapped_column(Integer)  # original index in the model's reply
    kind: Mapped[str] = mapped_column(String(20))
    args: Mapped[dict[str, Any]] = mapped_column(JSONB)
    reason: Mapped[str] = mapped_column(String(200))
    sources: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default=sql_text("'[]'::jsonb")
    )
    status: Mapped[str] = mapped_column(
        String(20), default="proposed", server_default=sql_text("'proposed'")
    )
    error_code: Mapped[str | None] = mapped_column(String)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ActionExecution(Base):
    """One apply or undo of a proposal. The unique key makes a repeat a no-op."""

    __tablename__ = "action_executions"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_action_executions_idempotency_key"),
        CheckConstraint("action IN ('apply', 'undo')", name="ck_action_executions_action"),
        CheckConstraint(
            "status IN ('pending', 'executed', 'failed', 'unknown', 'undone')",
            name="ck_action_executions_status",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    proposal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("action_proposals.id", ondelete="CASCADE"), index=True
    )
    action: Mapped[str] = mapped_column(String(10))
    idempotency_key: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(20))
    target_id: Mapped[str | None] = mapped_column(String(256))
    before: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    after: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    inverse: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    error_code: Mapped[str | None] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ItemFeedback(Base):
    """A thumbs up or down on one item of one run's briefing (spec 018); clearing deletes it."""

    __tablename__ = "item_feedback"
    __table_args__ = (
        CheckConstraint("value IN ('up', 'down')", name="ck_item_feedback_value"),
        CheckConstraint("position BETWEEN 0 AND 14", name="ck_item_feedback_position"),
    )

    run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("runs.id", ondelete="CASCADE"), primary_key=True
    )
    position: Mapped[int] = mapped_column(Integer, primary_key=True)
    value: Mapped[str] = mapped_column(String(4))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Delivery(Base):
    """One message to one owner-configured channel for one run (spec 017). The unique key
    makes delivery idempotent: a `sent` or `unknown` row is never sent again by itself."""

    __tablename__ = "deliveries"
    __table_args__ = (
        UniqueConstraint("run_id", "channel", "kind", name="uq_deliveries_run_channel_kind"),
        CheckConstraint("channel IN ('email', 'slack')", name="ck_deliveries_channel"),
        CheckConstraint("kind IN ('notice', 'briefing')", name="ck_deliveries_kind"),
        CheckConstraint(
            "status IN ('pending', 'sent', 'failed', 'unknown')", name="ck_deliveries_status"
        ),
        CheckConstraint("attempts >= 0", name="ck_deliveries_attempts"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("runs.id", ondelete="CASCADE")
    )
    channel: Mapped[str] = mapped_column(String(10))
    kind: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(10))
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default=sql_text("0"))
    error_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


def include_app_object(
    obj: Any, name: str | None, type_: str, reflected: bool, compare_to: Any
) -> bool:
    """Alembic `include_object` hook: compare only tables in `Base.metadata`.

    LangGraph's checkpoint tables live in the same database but are not ours.
    """
    if type_ == "table":
        return name in Base.metadata.tables
    table = getattr(obj, "table", None)
    return table is None or table.name in Base.metadata.tables

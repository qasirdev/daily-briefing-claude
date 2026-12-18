"""approvals: action_executions table

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-18

Additive. The downgrade drops the table, so the execution and undo history (and the idempotency
keys) is lost; proposals and tasks are untouched, but an approved proposal could be applied again.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str | Sequence[str] | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "action_executions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "proposal_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("action_proposals.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("action", sa.String(10), nullable=False),
        sa.Column("idempotency_key", sa.String(64), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("target_id", sa.String(256)),
        sa.Column("before", postgresql.JSONB()),
        sa.Column("after", postgresql.JSONB()),
        sa.Column("inverse", postgresql.JSONB()),
        sa.Column("error_code", sa.String()),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("idempotency_key", name="uq_action_executions_idempotency_key"),
        sa.CheckConstraint("action IN ('apply', 'undo')", name="ck_action_executions_action"),
        sa.CheckConstraint(
            "status IN ('pending', 'executed', 'failed', 'unknown', 'undone')",
            name="ck_action_executions_status",
        ),
    )
    op.create_index("ix_action_executions_proposal_id", "action_executions", ["proposal_id"])


def downgrade() -> None:
    op.drop_index("ix_action_executions_proposal_id", table_name="action_executions")
    op.drop_table("action_executions")

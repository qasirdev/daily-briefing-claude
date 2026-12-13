"""proposals: action_proposals table

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-13

Additive. The downgrade drops the table, so stored proposals (and their states) are lost;
nothing else references it yet.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NOW = sa.text("now()")


def upgrade() -> None:
    op.create_table(
        "action_proposals",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("briefing_date", sa.Date(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("args", postgresql.JSONB(), nullable=False),
        sa.Column("reason", sa.String(200), nullable=False),
        sa.Column(
            "sources",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("status", sa.String(20), nullable=False, server_default=sa.text("'proposed'")),
        sa.Column("error_code", sa.String()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.UniqueConstraint("run_id", "position", name="uq_action_proposals_run_position"),
        sa.CheckConstraint(
            "kind IN ('create_task', 'update_task', 'complete_task', 'remember')",
            name="ck_action_proposals_kind",
        ),
        sa.CheckConstraint(
            "status IN ('proposed', 'approved', 'executed', 'failed', 'unknown', "
            "'rejected', 'expired')",
            name="ck_action_proposals_status",
        ),
        sa.CheckConstraint("position BETWEEN 0 AND 4", name="ck_action_proposals_position"),
    )
    op.create_index("ix_action_proposals_run_id", "action_proposals", ["run_id"])


def downgrade() -> None:
    op.drop_index("ix_action_proposals_run_id", table_name="action_proposals")
    op.drop_table("action_proposals")

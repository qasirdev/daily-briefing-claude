"""deliveries: one row per (run, channel, kind) sent by email or Slack

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-19

Additive. The downgrade drops the table, so the delivery history is lost: a run delivered
before the downgrade could be delivered again after an upgrade.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007"
down_revision: str | Sequence[str] | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "deliveries",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("channel", sa.String(10), nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("error_code", sa.String(64)),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("run_id", "channel", "kind", name="uq_deliveries_run_channel_kind"),
        sa.CheckConstraint("channel IN ('email', 'slack')", name="ck_deliveries_channel"),
        sa.CheckConstraint("kind IN ('notice', 'briefing')", name="ck_deliveries_kind"),
        sa.CheckConstraint(
            "status IN ('pending', 'sent', 'failed', 'unknown')", name="ck_deliveries_status"
        ),
        sa.CheckConstraint("attempts >= 0", name="ck_deliveries_attempts"),
    )


def downgrade() -> None:
    op.drop_table("deliveries")

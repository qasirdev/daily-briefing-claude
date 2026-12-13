"""reliability: run counters, degraded flag, timeout and unknown step statuses

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-13

Downgrade keeps every row: `timeout` and `unknown` steps become `error`, and the
`llm_calls` and `degraded` columns are dropped.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "runs",
        sa.Column("llm_calls", sa.Integer(), nullable=False, server_default=sa.text("0")),
    )
    op.add_column(
        "runs",
        sa.Column("degraded", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.drop_constraint("ck_run_steps_status", "run_steps", type_="check")
    op.create_check_constraint(
        "ck_run_steps_status", "run_steps", "status IN ('ok', 'error', 'timeout', 'unknown')"
    )


def downgrade() -> None:
    op.execute("UPDATE run_steps SET status = 'error' WHERE status IN ('timeout', 'unknown')")
    op.drop_constraint("ck_run_steps_status", "run_steps", type_="check")
    op.create_check_constraint("ck_run_steps_status", "run_steps", "status IN ('ok', 'error')")
    op.drop_column("runs", "degraded")
    op.drop_column("runs", "llm_calls")

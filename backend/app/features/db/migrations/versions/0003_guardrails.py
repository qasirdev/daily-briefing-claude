"""guardrails: escalate verdict, briefing status and review time

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-13

Downgrade loses data on purpose: briefings with status `needs_review` or `discarded` are
deleted (their items cascade), so held or discarded content never reappears as published.
Runs with verdict `escalate` become `block`. Side effect: such a run stays `succeeded` but has
no briefing any more, so `run` reports "already done" for that date until `--force`.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("ck_runs_verdict", "runs", type_="check")
    op.create_check_constraint(
        "ck_runs_verdict", "runs", "verdict IN ('allow', 'escalate', 'block')"
    )
    op.add_column(
        "briefings",
        sa.Column(
            "status",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'published'"),
        ),
    )
    op.create_check_constraint(
        "ck_briefings_status", "briefings", "status IN ('published', 'needs_review', 'discarded')"
    )
    op.add_column("briefings", sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.execute("DELETE FROM briefings WHERE status IN ('needs_review', 'discarded')")
    op.execute("UPDATE runs SET verdict = 'block' WHERE verdict = 'escalate'")
    op.drop_constraint("ck_runs_verdict", "runs", type_="check")
    op.create_check_constraint("ck_runs_verdict", "runs", "verdict IN ('allow', 'block')")
    op.drop_column("briefings", "reviewed_at")
    op.drop_constraint("ck_briefings_status", "briefings", type_="check")
    op.drop_column("briefings", "status")

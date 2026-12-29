"""Failure counter and alert queue"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "monitors", sa.Column("failures", sa.Integer(), nullable=False, server_default="0")
    )
    # Sites that are down now were already reported. A count at the default
    # threshold avoids a second DOWN alert and still allows the UP alert.
    op.execute(sa.text("UPDATE monitors SET failures = 2 WHERE is_up = false"))
    op.create_table(
        "alerts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("alerts")
    op.drop_column("monitors", "failures")

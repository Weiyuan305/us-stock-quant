"""Persist safe request context for background runs.

Revision ID: 20260811_0005
Revises: 20260810_0004
"""

import sqlalchemy as sa

from alembic import op

revision = "20260811_0005"
down_revision = "20260810_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if not sa.inspect(op.get_bind()).has_table("run_requests"):
        op.create_table(
            "run_requests",
            sa.Column("run_id", sa.String(length=64), nullable=False),
            sa.Column("request_json", sa.JSON(), nullable=False),
            sa.ForeignKeyConstraint(["run_id"], ["runs.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("run_id"),
        )


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("run_requests"):
        op.drop_table("run_requests")

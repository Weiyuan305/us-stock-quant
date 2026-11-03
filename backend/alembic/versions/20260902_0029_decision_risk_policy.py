"""Persist deterministic decision risk policy on execution profiles.

Revision ID: 20260902_0029
Revises: 20260902_0028
"""

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision = "20260902_0029"
down_revision = "20260902_0028"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {item["name"] for item in inspect(op.get_bind()).get_columns("execution_profiles")}
    if "single_trade_risk_ratio" not in columns:
        op.add_column(
            "execution_profiles",
            sa.Column(
                "single_trade_risk_ratio",
                sa.String(length=64),
                nullable=False,
                server_default="0.02",
            ),
        )
    if "daily_loss_halt_ratio" not in columns:
        op.add_column(
            "execution_profiles",
            sa.Column(
                "daily_loss_halt_ratio",
                sa.String(length=64),
                nullable=False,
                server_default="0.05",
            ),
        )


def downgrade() -> None:
    columns = {item["name"] for item in inspect(op.get_bind()).get_columns("execution_profiles")}
    if "daily_loss_halt_ratio" in columns:
        op.drop_column("execution_profiles", "daily_loss_halt_ratio")
    if "single_trade_risk_ratio" in columns:
        op.drop_column("execution_profiles", "single_trade_risk_ratio")

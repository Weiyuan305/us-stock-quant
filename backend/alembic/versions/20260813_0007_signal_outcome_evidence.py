"""Persist signal baseline prices and benchmark-relative outcome evidence.

Revision ID: 20260813_0007
Revises: 20260813_0006
"""

import sqlalchemy as sa

from alembic import op
from us_stock_quant.infrastructure.database import install_immutable_triggers

revision = "20260813_0007"
down_revision = "20260813_0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    signal_columns = {column["name"] for column in inspector.get_columns("signals")}
    if "reference_price" not in signal_columns:
        op.add_column("signals", sa.Column("reference_price", sa.Float(), nullable=True))
    outcome_columns = {
        column["name"] for column in sa.inspect(op.get_bind()).get_columns("signal_outcomes")
    }
    if "benchmark_return" not in outcome_columns:
        op.add_column(
            "signal_outcomes",
            sa.Column("benchmark_return", sa.Float(), nullable=True),
        )
    install_immutable_triggers(op.get_bind())


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    outcome_columns = {column["name"] for column in inspector.get_columns("signal_outcomes")}
    if "benchmark_return" in outcome_columns:
        op.drop_column("signal_outcomes", "benchmark_return")
    signal_columns = {column["name"] for column in sa.inspect(bind).get_columns("signals")}
    if "reference_price" in signal_columns:
        op.drop_column("signals", "reference_price")
    install_immutable_triggers(bind)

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
    if "reference_price" not in outcome_columns:
        op.add_column(
            "signal_outcomes",
            sa.Column("reference_price", sa.Float(), nullable=True),
        )
    outcome_columns = {
        column["name"] for column in sa.inspect(op.get_bind()).get_columns("signal_outcomes")
    }
    if "snapshot_id" not in outcome_columns:
        with op.batch_alter_table("signal_outcomes") as batch:
            batch.add_column(sa.Column("snapshot_id", sa.String(length=64), nullable=True))
            batch.create_foreign_key(
                "fk_signal_outcomes_snapshot_id_data_snapshots",
                "data_snapshots",
                ["snapshot_id"],
                ["id"],
                ondelete="RESTRICT",
            )
    install_immutable_triggers(op.get_bind())


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    outcome_columns = {column["name"] for column in inspector.get_columns("signal_outcomes")}
    if "benchmark_return" in outcome_columns:
        op.drop_column("signal_outcomes", "benchmark_return")
    if "reference_price" in outcome_columns:
        op.drop_column("signal_outcomes", "reference_price")
    if "snapshot_id" in outcome_columns:
        with op.batch_alter_table("signal_outcomes") as batch:
            batch.drop_column("snapshot_id")
    signal_columns = {column["name"] for column in sa.inspect(bind).get_columns("signals")}
    if "reference_price" in signal_columns:
        op.drop_column("signals", "reference_price")
    install_immutable_triggers(bind)

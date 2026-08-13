"""Persist immutable strategy validation evidence.

Revision ID: 20260813_0006
Revises: 20260811_0005
"""

import sqlalchemy as sa

from alembic import op
from us_stock_quant.infrastructure.database import install_immutable_triggers

revision = "20260813_0006"
down_revision = "20260811_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("strategy_evidence"):
        op.create_table(
            "strategy_evidence",
            sa.Column("backtest_id", sa.String(length=64), nullable=False),
            sa.Column("mode", sa.String(length=8), nullable=False),
            sa.Column("strategy", sa.String(length=80), nullable=False),
            sa.Column("status", sa.String(length=24), nullable=False),
            sa.Column("evidence_json", sa.JSON(), nullable=False),
            sa.Column("checksum", sa.String(length=64), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.CheckConstraint("mode IN ('demo', 'live')", name="ck_strategy_evidence_mode"),
            sa.CheckConstraint(
                "status IN ('blocked', 'unvalidated', 'research_only', 'paper_ready')",
                name="ck_strategy_evidence_status",
            ),
            sa.ForeignKeyConstraint(["backtest_id"], ["backtests.id"], ondelete="RESTRICT"),
            sa.PrimaryKeyConstraint("backtest_id"),
            sa.UniqueConstraint("checksum", name="uq_strategy_evidence_checksum"),
        )
        op.create_index("ix_strategy_evidence_mode", "strategy_evidence", ["mode"], unique=False)
        op.create_index(
            "ix_strategy_evidence_status", "strategy_evidence", ["status"], unique=False
        )
    install_immutable_triggers(bind)


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("strategy_evidence"):
        op.drop_table("strategy_evidence")

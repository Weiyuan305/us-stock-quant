"""Persist durable quantitative research runs and evidence.

Revision ID: 20260814_0010
Revises: 20260814_0009
"""

import sqlalchemy as sa

from alembic import op
from us_stock_quant.infrastructure.database import install_immutable_triggers

revision = "20260814_0010"
down_revision = "20260814_0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    expected = {
        "quant_research_runs",
        "research_context_snapshots",
        "quant_research_timeline",
    }
    existing = expected.intersection(sa.inspect(op.get_bind()).get_table_names())
    if existing:
        if existing != expected:
            raise RuntimeError("partial quantitative research schema is unsupported")
        install_immutable_triggers(op.get_bind())
        return
    op.create_table(
        "quant_research_runs",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("mode", sa.String(length=8), nullable=False),
        sa.Column("question", sa.String(length=2000), nullable=False),
        sa.Column("max_rounds", sa.Integer(), nullable=False),
        sa.Column("include_trading_reports", sa.Boolean(), nullable=False),
        sa.Column("state", sa.String(length=24), nullable=False),
        sa.Column("current_node", sa.String(length=64), nullable=False),
        sa.Column("completed_rounds", sa.Integer(), nullable=False),
        sa.Column("context_id", sa.String(length=64), nullable=True),
        sa.Column("campaign_id", sa.String(length=96), nullable=True),
        sa.Column("stop_reason", sa.String(length=1000), nullable=True),
        sa.Column("error_json", sa.JSON(), nullable=True),
        sa.Column("report_json", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("mode = 'live'", name="ck_quant_research_run_live_mode"),
        sa.CheckConstraint(
            "state IN ('queued', 'running', 'awaiting_approval', 'paused', "
            "'stopped_early', 'succeeded', 'rejected', 'cancelled', 'failed')",
            name="ck_quant_research_run_state",
        ),
        sa.CheckConstraint(
            "max_rounds >= 3 AND max_rounds <= 20",
            name="ck_quant_research_run_round_budget",
        ),
        sa.CheckConstraint(
            "completed_rounds >= 0 AND completed_rounds <= max_rounds",
            name="ck_quant_research_run_completed_rounds",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_quant_research_runs_mode", "quant_research_runs", ["mode"])
    op.create_index("ix_quant_research_runs_state", "quant_research_runs", ["state"])
    op.create_index("ix_quant_research_runs_created_at", "quant_research_runs", ["created_at"])
    op.create_table(
        "research_context_snapshots",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("checksum", sa.String(length=64), nullable=False),
        sa.Column("relative_path", sa.Text(), nullable=False),
        sa.Column("manifest_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["quant_research_runs.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id", name="uq_research_context_run"),
    )
    op.create_index(
        "ix_research_context_snapshots_run_id",
        "research_context_snapshots",
        ["run_id"],
    )
    op.create_table(
        "quant_research_timeline",
        sa.Column("id", sa.String(length=96), nullable=False),
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("node", sa.String(length=64), nullable=False),
        sa.Column("state", sa.String(length=24), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("detail", sa.String(length=1000), nullable=False),
        sa.Column("evidence_json", sa.JSON(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("sequence >= 1", name="ck_quant_research_timeline_sequence"),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["quant_research_runs.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "run_id",
            "sequence",
            name="uq_quant_research_timeline_sequence",
        ),
    )
    op.create_index(
        "ix_quant_research_timeline_run_id",
        "quant_research_timeline",
        ["run_id"],
    )
    op.create_index(
        "ix_quant_research_timeline_occurred_at",
        "quant_research_timeline",
        ["occurred_at"],
    )
    install_immutable_triggers(op.get_bind())


def downgrade() -> None:
    op.drop_index(
        "ix_quant_research_timeline_occurred_at",
        table_name="quant_research_timeline",
    )
    op.drop_index(
        "ix_quant_research_timeline_run_id",
        table_name="quant_research_timeline",
    )
    op.drop_table("quant_research_timeline")
    op.drop_index(
        "ix_research_context_snapshots_run_id",
        table_name="research_context_snapshots",
    )
    op.drop_table("research_context_snapshots")
    op.drop_index("ix_quant_research_runs_created_at", table_name="quant_research_runs")
    op.drop_index("ix_quant_research_runs_state", table_name="quant_research_runs")
    op.drop_index("ix_quant_research_runs_mode", table_name="quant_research_runs")
    op.drop_table("quant_research_runs")

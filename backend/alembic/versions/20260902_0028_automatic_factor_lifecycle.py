"""Add durable automatic factor lifecycle and semantic trial authority.

Revision ID: 20260902_0028
Revises: 20260901_0027
"""

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op
from us_stock_quant.infrastructure.factor_lifecycle_schema_v0028 import (
    TABLES,
    assert_factor_lifecycle_schema_v0028,
    install_factor_lifecycle_triggers_v0028,
)

revision = "20260902_0028"
down_revision = "20260901_0027"
branch_labels = None
depends_on = None


_STATES = (
    "'pending_backtest', 'backtest_running', 'qualified_not_active', "
    "'strategy_candidate', 'shadow', 'active', 'rejected', 'inconclusive', "
    "'degraded', 'suspended', 'retired'"
)


def upgrade() -> None:
    present = TABLES.intersection(inspect(op.get_bind()).get_table_names())
    if present:
        if present != TABLES:
            raise RuntimeError("partial factor lifecycle authority is unsupported")
        install_factor_lifecycle_triggers_v0028(op.get_bind())
        assert_factor_lifecycle_schema_v0028(op.get_bind(), require_triggers=True)
        return
    op.create_table(
        "factor_trial_families",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column(
            "attempt_id",
            sa.String(length=64),
            sa.ForeignKey("agent_trial_attempts.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("family", sa.String(length=80), nullable=False),
        sa.Column(
            "parent_factor_version_id",
            sa.String(length=64),
            sa.ForeignKey("factor_versions.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("semantic_checksum", sa.String(length=64), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("attempt_id", "family", name="uq_factor_trial_attempt_family"),
        sa.UniqueConstraint("semantic_checksum", name="uq_factor_trial_family_checksum"),
    )
    op.create_index(
        "ix_factor_trial_families_attempt_id",
        "factor_trial_families",
        ["attempt_id"],
    )
    op.create_index("ix_factor_trial_families_family", "factor_trial_families", ["family"])
    op.create_table(
        "factor_lifecycle_jobs",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column(
            "run_id",
            sa.String(length=64),
            sa.ForeignKey("quant_research_runs.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "context_snapshot_id",
            sa.String(length=64),
            sa.ForeignKey("research_context_snapshots.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "strategy_version_id",
            sa.String(length=64),
            sa.ForeignKey("strategy_versions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("input_checksum", sa.String(length=64), nullable=False),
        sa.Column("state", sa.String(length=32), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column(
            "backtest_id",
            sa.String(length=64),
            sa.ForeignKey("backtests.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "backtest_trial_id",
            sa.String(length=64),
            sa.ForeignKey("strategy_backtest_trials.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("safe_failure_code", sa.String(length=64), nullable=True),
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("checksum", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("run_id", name="uq_factor_lifecycle_job_run"),
        sa.UniqueConstraint("checksum", name="uq_factor_lifecycle_job_checksum"),
        sa.CheckConstraint(f"state IN ({_STATES})", name="ck_factor_lifecycle_job_state"),
        sa.CheckConstraint("attempt_count >= 0", name="ck_factor_lifecycle_attempt_count"),
        sa.CheckConstraint(
            "safe_failure_code IS NULL OR safe_failure_code IN "
            "('provider_rate_limited', 'provider_unavailable', 'data_stale', "
            "'coverage_insufficient', 'statistically_rejected', 'overfit_rejected', "
            "'cost_rejected', 'redundant_rejected', 'final_authority_changed', "
            "'execution_failed')",
            name="ck_factor_lifecycle_failure_code",
        ),
    )
    op.create_index("ix_factor_lifecycle_jobs_run_id", "factor_lifecycle_jobs", ["run_id"])
    op.create_index(
        "ix_factor_lifecycle_jobs_context_snapshot_id",
        "factor_lifecycle_jobs",
        ["context_snapshot_id"],
    )
    op.create_index(
        "ix_factor_lifecycle_jobs_strategy_version_id",
        "factor_lifecycle_jobs",
        ["strategy_version_id"],
    )
    op.create_index("ix_factor_lifecycle_jobs_state", "factor_lifecycle_jobs", ["state"])
    op.create_table(
        "factor_lifecycle_events",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column(
            "job_id",
            sa.String(length=64),
            sa.ForeignKey("factor_lifecycle_jobs.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(length=48), nullable=False),
        sa.Column("from_state", sa.String(length=32), nullable=False),
        sa.Column("to_state", sa.String(length=32), nullable=False),
        sa.Column("payload_json", sa.JSON(), nullable=False),
        sa.Column("checksum", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("job_id", "sequence", name="uq_factor_lifecycle_event_sequence"),
        sa.UniqueConstraint("checksum", name="uq_factor_lifecycle_event_checksum"),
        sa.CheckConstraint("sequence >= 1", name="ck_factor_lifecycle_event_sequence"),
        sa.CheckConstraint(
            "event_type IN ('backtest_started', 'backtest_retry_scheduled', "
            "'factor_qualified_not_active', 'strategy_candidate_created', "
            "'backtest_rejected', 'backtest_inconclusive', 'shadow_started', "
            "'candidate_rejected', 'strategy_activated', 'shadow_suspended', "
            "'strategy_degraded', 'strategy_suspended', 'strategy_recovered', "
            "'strategy_reactivated', 'factor_retired')",
            name="ck_factor_lifecycle_event_type",
        ),
        sa.CheckConstraint(
            f"from_state IN ({_STATES})",
            name="ck_factor_lifecycle_event_from_state",
        ),
        sa.CheckConstraint(f"to_state IN ({_STATES})", name="ck_factor_lifecycle_event_to_state"),
    )
    op.create_index(
        "ix_factor_lifecycle_events_job_id", "factor_lifecycle_events", ["job_id"]
    )
    op.create_index(
        "ix_factor_lifecycle_events_event_type", "factor_lifecycle_events", ["event_type"]
    )
    op.create_index(
        "ix_factor_lifecycle_events_created_at", "factor_lifecycle_events", ["created_at"]
    )
    install_factor_lifecycle_triggers_v0028(op.get_bind())


def downgrade() -> None:
    for table in ("factor_lifecycle_events", "factor_lifecycle_jobs", "factor_trial_families"):
        op.drop_table(table)

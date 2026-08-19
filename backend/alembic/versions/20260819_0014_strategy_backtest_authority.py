"""Persist strategy-level trials and per-partition backtest evidence.

Revision ID: 20260819_0014
Revises: 20260818_0013
"""

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op
from us_stock_quant.infrastructure.strategy_backtest_schema_v0014 import (
    assert_strategy_backtest_schema_v0014,
    strategy_backtest_trigger_sql,
)

revision = "20260819_0014"
down_revision = "20260818_0013"
branch_labels = None
depends_on = None

_IMMUTABLE_TABLES = (
    "strategy_backtest_trials",
    "strategy_backtest_trial_completions",
    "backtest_scenario_partitions",
)


def _install_immutable_triggers(table: str) -> None:
    for operation in ("UPDATE", "DELETE"):
        op.execute(
            sa.text(
                f"""
                CREATE TRIGGER IF NOT EXISTS trg_{table}_{operation.lower()}_immutable
                BEFORE {operation} ON {table}
                BEGIN
                    SELECT RAISE(ABORT, '{table} is immutable');
                END
                """
            )
        )


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "sqlite":
        raise RuntimeError("strategy backtest authority requires SQLite")
    present = set(_IMMUTABLE_TABLES).intersection(inspect(bind).get_table_names())
    if present:
        if present != set(_IMMUTABLE_TABLES):
            raise RuntimeError("partial strategy backtest authority schema is unsupported")
        assert_strategy_backtest_schema_v0014(bind, require_triggers=False)
        for sql in strategy_backtest_trigger_sql().values():
            op.execute(sa.text(sql))
        assert_strategy_backtest_schema_v0014(bind, require_triggers=True)
        return
    op.create_table(
        "strategy_backtest_trials",
        sa.Column("sequence", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("id", sa.String(64), nullable=False),
        sa.Column("run_id", sa.String(64), nullable=True),
        sa.Column("strategy_version_id", sa.String(64), nullable=False),
        sa.Column("formal_strategy_version_id", sa.String(64), nullable=False),
        sa.Column("active_strategy_event_id", sa.String(64), nullable=False),
        sa.Column("active_strategy_lock_version", sa.Integer(), nullable=False),
        sa.Column("context_snapshot_id", sa.String(64), nullable=False),
        sa.Column("protocol", sa.String(16), nullable=False),
        sa.Column("semantic_checksum", sa.String(64), nullable=False),
        sa.Column("strategy_content_checksum", sa.String(64), nullable=False),
        sa.Column("formal_strategy_content_checksum", sa.String(64), nullable=False),
        sa.Column("context_checksum", sa.String(64), nullable=False),
        sa.Column("input_checksum", sa.String(64), nullable=False),
        sa.Column("evidence_checksum", sa.String(64), nullable=False),
        sa.Column("formal_evidence_checksum", sa.String(64), nullable=False),
        sa.Column("reservation_checksum", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("id", name="uq_strategy_backtest_trial_id"),
        sa.UniqueConstraint("semantic_checksum", name="uq_strategy_backtest_trial_semantic"),
        sa.CheckConstraint("sequence >= 1", name="ck_strategy_backtest_trial_sequence"),
        sa.CheckConstraint("protocol = 'promotion'", name="ck_strategy_backtest_trial_protocol"),
        sa.ForeignKeyConstraint(["run_id"], ["quant_research_runs.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["strategy_version_id"], ["strategy_versions.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["formal_strategy_version_id"], ["strategy_versions.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["active_strategy_event_id"], ["strategy_version_events.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["context_snapshot_id"], ["research_context_snapshots.id"], ondelete="RESTRICT"
        ),
    )
    for column in (
        "run_id",
        "strategy_version_id",
        "formal_strategy_version_id",
        "active_strategy_event_id",
        "context_snapshot_id",
    ):
        op.create_index(
            f"ix_strategy_backtest_trials_{column}", "strategy_backtest_trials", [column]
        )
    op.create_table(
        "strategy_backtest_trial_completions",
        sa.Column("trial_id", sa.String(64), primary_key=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("reason_code", sa.String(64), nullable=True),
        sa.Column("scenario_results_checksum", sa.String(64), nullable=False),
        sa.Column("gates_checksum", sa.String(64), nullable=False),
        sa.Column("strategy_content_checksum", sa.String(64), nullable=False),
        sa.Column("context_checksum", sa.String(64), nullable=False),
        sa.Column("input_checksum", sa.String(64), nullable=False),
        sa.Column("evidence_checksum", sa.String(64), nullable=False),
        sa.Column("formal_evidence_checksum", sa.String(64), nullable=False),
        sa.Column("dsr_evidence_json", sa.JSON(), nullable=False),
        sa.Column("completion_checksum", sa.String(64), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("completion_checksum", name="uq_strategy_backtest_trial_completion"),
        sa.CheckConstraint(
            "status IN ('completed', 'failed', 'unavailable', 'abandoned')",
            name="ck_strategy_backtest_trial_completion_status",
        ),
        sa.CheckConstraint(
            "reason_code IS NULL OR reason_code IN "
            "('mandatory_scenario_unavailable', 'mandatory_metric_unavailable', "
            "'final_authority_changed', 'execution_failed', 'abandoned')",
            name="ck_strategy_backtest_trial_completion_reason",
        ),
        sa.ForeignKeyConstraint(["trial_id"], ["strategy_backtest_trials.id"], ondelete="RESTRICT"),
    )
    op.create_table(
        "backtest_scenario_partitions",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("trial_id", sa.String(64), nullable=False),
        sa.Column("scenario_id", sa.String(64), nullable=True),
        sa.Column("scenario_code", sa.String(32), nullable=False),
        sa.Column("partition", sa.String(32), nullable=False),
        sa.Column("start_session", sa.Date(), nullable=False),
        sa.Column("end_session", sa.Date(), nullable=False),
        sa.Column("axis_json", sa.JSON(), nullable=False),
        sa.Column("axis_checksum", sa.String(64), nullable=False),
        sa.Column("candidate_result_json", sa.JSON(), nullable=False),
        sa.Column("candidate_result_checksum", sa.String(64), nullable=False),
        sa.Column("formal_result_json", sa.JSON(), nullable=False),
        sa.Column("formal_result_checksum", sa.String(64), nullable=False),
        sa.Column("comparison_metrics_json", sa.JSON(), nullable=False),
        sa.Column("authority_json", sa.JSON(), nullable=False),
        sa.Column("artifact_manifest_json", sa.JSON(), nullable=False),
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "trial_id",
            "scenario_code",
            "partition",
            name="uq_backtest_partition_identity",
        ),
        sa.UniqueConstraint("checksum", name="uq_backtest_partition_checksum"),
        sa.CheckConstraint(
            "partition = 'full' OR partition = 'final_holdout' OR partition LIKE 'walk_forward_%'",
            name="ck_backtest_partition_name",
        ),
        sa.CheckConstraint("start_session <= end_session", name="ck_backtest_partition_sessions"),
        sa.ForeignKeyConstraint(["trial_id"], ["strategy_backtest_trials.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["scenario_id"], ["backtest_scenarios.id"], ondelete="RESTRICT"),
    )
    op.create_index(
        "ix_backtest_scenario_partitions_trial_id",
        "backtest_scenario_partitions",
        ["trial_id"],
    )
    op.create_index(
        "ix_backtest_scenario_partitions_scenario_id",
        "backtest_scenario_partitions",
        ["scenario_id"],
    )
    for table in _IMMUTABLE_TABLES:
        _install_immutable_triggers(table)
    for sql in strategy_backtest_trigger_sql().values():
        op.execute(sa.text(sql))
    assert_strategy_backtest_schema_v0014(bind, require_triggers=True)


def downgrade() -> None:
    for trigger in strategy_backtest_trigger_sql():
        op.execute(sa.text(f"DROP TRIGGER IF EXISTS {trigger}"))
    for table in reversed(_IMMUTABLE_TABLES):
        for operation in ("update", "delete"):
            op.execute(sa.text(f"DROP TRIGGER IF EXISTS trg_{table}_{operation}_immutable"))
    op.drop_index(
        "ix_backtest_scenario_partitions_scenario_id",
        table_name="backtest_scenario_partitions",
    )
    op.drop_index(
        "ix_backtest_scenario_partitions_trial_id",
        table_name="backtest_scenario_partitions",
    )
    op.drop_table("backtest_scenario_partitions")
    op.drop_table("strategy_backtest_trial_completions")
    for column in reversed(
        (
            "run_id",
            "strategy_version_id",
            "formal_strategy_version_id",
            "active_strategy_event_id",
            "context_snapshot_id",
        )
    ):
        op.drop_index(
            f"ix_strategy_backtest_trials_{column}", table_name="strategy_backtest_trials"
        )
    op.drop_table("strategy_backtest_trials")

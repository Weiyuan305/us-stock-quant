"""Persist immutable factor research and formal strategy versions.

Revision ID: 20260817_0011
Revises: 20260814_0010
"""

import sqlalchemy as sa

from alembic import op
from us_stock_quant.infrastructure.database import install_immutable_triggers
from us_stock_quant.infrastructure.factor_research_schema_v0011 import (
    VERSION_LINK_TABLES,
    bootstrap_factor_research_schema_v0011,
    factor_research_schema_state,
)

revision = "20260817_0011"
down_revision = "20260814_0010"
branch_labels = None
depends_on = None

_STANDARD_INDEXES = (
    ("ix_factor_versions_family", "factor_versions", ("family",)),
    ("ix_factor_versions_created_at", "factor_versions", ("created_at",)),
    (
        "ix_factor_evaluations_factor_version_id",
        "factor_evaluations",
        ("factor_version_id",),
    ),
    (
        "ix_factor_evaluations_context_snapshot_id",
        "factor_evaluations",
        ("context_snapshot_id",),
    ),
    ("ix_factor_evaluations_verdict", "factor_evaluations", ("verdict",)),
    (
        "ix_factor_evaluations_created_at",
        "factor_evaluations",
        ("created_at",),
    ),
    ("ix_strategy_versions_created_at", "strategy_versions", ("created_at",)),
    (
        "ix_strategy_version_factors_strategy_version_id",
        "strategy_version_factors",
        ("strategy_version_id",),
    ),
    (
        "ix_strategy_version_factors_factor_version_id",
        "strategy_version_factors",
        ("factor_version_id",),
    ),
    ("ix_backtest_scenarios_backtest_id", "backtest_scenarios", ("backtest_id",)),
    (
        "ix_backtest_scenarios_strategy_version_id",
        "backtest_scenarios",
        ("strategy_version_id",),
    ),
    ("ix_backtest_scenarios_created_at", "backtest_scenarios", ("created_at",)),
    (
        "ix_backtest_rejections_scenario_id",
        "backtest_rejections",
        ("scenario_id",),
    ),
    (
        "ix_strategy_version_events_strategy_version_id",
        "strategy_version_events",
        ("strategy_version_id",),
    ),
    (
        "ix_strategy_version_events_event_type",
        "strategy_version_events",
        ("event_type",),
    ),
    (
        "ix_strategy_version_events_created_at",
        "strategy_version_events",
        ("created_at",),
    ),
    (
        "ix_strategy_activations_strategy_version_id",
        "strategy_activations",
        ("strategy_version_id",),
    ),
    ("ix_strategy_activations_state", "strategy_activations", ("state",)),
    (
        "ix_strategy_activations_created_at",
        "strategy_activations",
        ("created_at",),
    ),
    ("ix_today_decisions_snapshot_id", "today_decisions", ("snapshot_id",)),
    (
        "ix_today_decisions_strategy_version_id",
        "today_decisions",
        ("strategy_version_id",),
    ),
    ("ix_today_decisions_created_at", "today_decisions", ("created_at",)),
    ("ix_backtests_strategy_version_id", "backtests", ("strategy_version_id",)),
    ("ix_screenings_strategy_version_id", "screenings", ("strategy_version_id",)),
    ("ix_signal_batches_strategy_version_id", "signal_batches", ("strategy_version_id",)),
)


def _add_version_link(bind: sa.Connection, table: str) -> None:
    bind.exec_driver_sql(
        f'ALTER TABLE "{table}" ADD COLUMN strategy_version_id VARCHAR(64) '
        "REFERENCES strategy_versions (id) ON DELETE RESTRICT"
    )


def _drop_version_link(bind: sa.Connection, table: str) -> None:
    columns = {column["name"] for column in sa.inspect(bind).get_columns(table)}
    if "strategy_version_id" in columns:
        with op.batch_alter_table(table, recreate="always") as batch:
            batch.drop_column("strategy_version_id")


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "sqlite":
        raise RuntimeError("factor research persistence requires SQLite")
    schema_state = factor_research_schema_state(bind)
    # The initial revision historically creates the current ORM metadata.  A
    # fresh database can therefore already contain the exact seeded 0011
    # schema before Alembic advances its revision marker.
    if schema_state == "canonical":
        return
    if schema_state == "unseeded":
        bootstrap_factor_research_schema_v0011(
            bind,
            allow_unseeded=True,
        )
        return
    if schema_state != "absent":
        raise RuntimeError("unsupported factor research schema: revision marker mismatch")

    op.create_table(
        "factor_versions",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("family", sa.String(length=80), nullable=False),
        sa.Column("source_dependencies_json", sa.JSON(), nullable=False),
        sa.Column("expression_json", sa.JSON(), nullable=False),
        sa.Column("observation_policy_json", sa.JSON(), nullable=False),
        sa.Column("expected_direction", sa.Integer(), nullable=False),
        sa.Column("primary_horizon", sa.Integer(), nullable=False),
        sa.Column("code_checksum", sa.String(length=64), nullable=False),
        sa.Column("parent_factor_version_id", sa.String(length=64), nullable=True),
        sa.Column("created_by_run_id", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("expected_direction IN (-1, 1)", name="ck_factor_version_direction"),
        sa.CheckConstraint("primary_horizon IN (1, 5, 20, 60)", name="ck_factor_version_horizon"),
        sa.ForeignKeyConstraint(
            ["parent_factor_version_id"], ["factor_versions.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["created_by_run_id"], ["quant_research_runs.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "factor_evaluations",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("factor_version_id", sa.String(length=64), nullable=False),
        sa.Column("context_snapshot_id", sa.String(length=64), nullable=False),
        sa.Column("data_manifest_checksum", sa.String(length=64), nullable=False),
        sa.Column("judge_policy_version", sa.String(length=64), nullable=False),
        sa.Column("metrics_json", sa.JSON(), nullable=False),
        sa.Column("gates_json", sa.JSON(), nullable=False),
        sa.Column("artifacts_manifest_json", sa.JSON(), nullable=False),
        sa.Column("verdict", sa.String(length=16), nullable=False),
        sa.Column("checksum", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "verdict IN ('blocked', 'failed', 'limited', 'qualified')",
            name="ck_factor_evaluation_verdict",
        ),
        sa.ForeignKeyConstraint(["factor_version_id"], ["factor_versions.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["context_snapshot_id"],
            ["research_context_snapshots.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("checksum", name="uq_factor_evaluation_checksum"),
    )
    op.create_table(
        "strategy_versions",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("parent_version_id", sa.String(length=64), nullable=True),
        sa.Column("target_size", sa.Integer(), nullable=False),
        sa.Column("rebalance_rule", sa.String(length=16), nullable=False),
        sa.Column("hard_risk_policy_id", sa.String(length=64), nullable=False),
        sa.Column("created_by_run_id", sa.String(length=64), nullable=True),
        sa.Column("content_checksum", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "target_size >= 5 AND target_size <= 40",
            name="ck_strategy_version_target_size",
        ),
        sa.CheckConstraint(
            "rebalance_rule IN ('weekly', 'biweekly', 'monthly')",
            name="ck_strategy_version_rebalance_rule",
        ),
        sa.CheckConstraint(
            "hard_risk_policy_id = 'northstar-hard-risk-v1'",
            name="ck_strategy_version_hard_risk",
        ),
        sa.ForeignKeyConstraint(
            ["parent_version_id"], ["strategy_versions.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["created_by_run_id"], ["quant_research_runs.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("content_checksum", name="uq_strategy_version_content_checksum"),
    )
    for table in VERSION_LINK_TABLES:
        _add_version_link(bind, table)
    op.create_table(
        "strategy_version_factors",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("strategy_version_id", sa.String(length=64), nullable=False),
        sa.Column("factor_version_id", sa.String(length=64), nullable=False),
        sa.Column("weight", sa.Float(), nullable=False),
        sa.Column("direction", sa.Integer(), nullable=False),
        sa.Column("transform_json", sa.JSON(), nullable=False),
        sa.Column("missing_policy_json", sa.JSON(), nullable=False),
        sa.CheckConstraint("weight > 0 AND weight <= 1", name="ck_strategy_factor_weight"),
        sa.CheckConstraint("direction IN (-1, 1)", name="ck_strategy_factor_direction"),
        sa.ForeignKeyConstraint(
            ["strategy_version_id"], ["strategy_versions.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(["factor_version_id"], ["factor_versions.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "strategy_version_id",
            "factor_version_id",
            name="uq_strategy_version_factor",
        ),
    )
    op.create_table(
        "backtest_scenarios",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("backtest_id", sa.String(length=64), nullable=False),
        sa.Column("strategy_version_id", sa.String(length=64), nullable=False),
        sa.Column("protocol", sa.String(length=16), nullable=False),
        sa.Column("scenario", sa.String(length=64), nullable=False),
        sa.Column("execution_protocol_json", sa.JSON(), nullable=False),
        sa.Column("start_session", sa.Date(), nullable=False),
        sa.Column("end_session", sa.Date(), nullable=False),
        sa.Column("folds_json", sa.JSON(), nullable=False),
        sa.Column("costs_json", sa.JSON(), nullable=False),
        sa.Column("delay_sessions", sa.Integer(), nullable=False),
        sa.Column("capacity_json", sa.JSON(), nullable=False),
        sa.Column("metrics_json", sa.JSON(), nullable=False),
        sa.Column("checksum", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "protocol IN ('exploration', 'promotion')",
            name="ck_backtest_scenario_protocol",
        ),
        sa.CheckConstraint("start_session <= end_session", name="ck_backtest_scenario_sessions"),
        sa.CheckConstraint("delay_sessions >= 0", name="ck_backtest_scenario_delay"),
        sa.ForeignKeyConstraint(["backtest_id"], ["backtests.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["strategy_version_id"], ["strategy_versions.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("checksum", name="uq_backtest_scenario_checksum"),
    )
    op.create_table(
        "backtest_rejections",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("scenario_id", sa.String(length=64), nullable=False),
        sa.Column("signal_session", sa.Date(), nullable=False),
        sa.Column("execution_session", sa.Date(), nullable=False),
        sa.Column("ticker", sa.String(length=16), nullable=False),
        sa.Column("action", sa.String(length=8), nullable=False),
        sa.Column("requested_shares", sa.Float(), nullable=False),
        sa.Column("reason_code", sa.String(length=64), nullable=False),
        sa.Column("details_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("action IN ('buy', 'sell')", name="ck_backtest_rejection_action"),
        sa.CheckConstraint(
            "requested_shares > 0",
            name="ck_backtest_rejection_requested_shares",
        ),
        sa.CheckConstraint(
            "signal_session <= execution_session",
            name="ck_backtest_rejection_sessions",
        ),
        sa.ForeignKeyConstraint(["scenario_id"], ["backtest_scenarios.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "strategy_version_events",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("strategy_version_id", sa.String(length=64), nullable=False),
        sa.Column("mode", sa.String(length=8), nullable=False),
        sa.Column("event_type", sa.String(length=32), nullable=False),
        sa.Column("actor_type", sa.String(length=16), nullable=False),
        sa.Column("actor_id", sa.String(length=128), nullable=True),
        sa.Column("payload_json", sa.JSON(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("mode = 'live'", name="ck_strategy_version_event_live"),
        sa.CheckConstraint(
            "event_type IN ('created', 'validation_started', 'validation_failed', "
            "'shadow_started', 'paper_ready', 'activation_requested', 'activated', "
            "'superseded', 'rejected', 'rollback_requested', 'reactivated')",
            name="ck_strategy_version_event_type",
        ),
        sa.ForeignKeyConstraint(
            ["strategy_version_id"], ["strategy_versions.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idempotency_key", name="uq_strategy_version_event_idempotency"),
    )
    op.create_table(
        "strategy_activations",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("mode", sa.String(length=8), nullable=False),
        sa.Column("strategy_version_id", sa.String(length=64), nullable=False),
        sa.Column("replaced_strategy_version_id", sa.String(length=64), nullable=True),
        sa.Column("request_event_id", sa.String(length=64), nullable=True),
        sa.Column("approved_by", sa.String(length=128), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("evidence_checksum", sa.String(length=64), nullable=False),
        sa.Column("effective_snapshot_id", sa.String(length=64), nullable=True),
        sa.Column("effective_signal_batch_id", sa.String(length=64), nullable=True),
        sa.Column("rollback_of_activation_id", sa.String(length=64), nullable=True),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("warnings_json", sa.JSON(), nullable=False),
        sa.Column("note", sa.String(length=2000), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("safe_error_json", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("mode = 'live'", name="ck_strategy_activation_live"),
        sa.CheckConstraint(
            "state IN ('pending', 'activated', 'failed', 'cancelled', 'superseded')",
            name="ck_strategy_activation_state",
        ),
        sa.CheckConstraint(
            "(state = 'pending' AND activated_at IS NULL AND safe_error_json IS NULL) OR "
            "(state = 'activated' AND activated_at IS NOT NULL AND safe_error_json IS NULL) OR "
            "(state = 'failed' AND activated_at IS NULL AND safe_error_json IS NOT NULL) OR "
            "(state IN ('cancelled', 'superseded') AND activated_at IS NULL "
            "AND safe_error_json IS NULL)",
            name="ck_strategy_activation_outcome",
        ),
        sa.ForeignKeyConstraint(
            ["strategy_version_id"], ["strategy_versions.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["replaced_strategy_version_id"],
            ["strategy_versions.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["request_event_id"], ["strategy_version_events.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["effective_snapshot_id"], ["data_snapshots.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["effective_signal_batch_id"], ["signal_batches.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["rollback_of_activation_id"],
            ["strategy_activations.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idempotency_key", name="uq_strategy_activation_idempotency"),
    )
    op.create_index(
        "uq_strategy_activation_pending_mode",
        "strategy_activations",
        ["mode"],
        unique=True,
        sqlite_where=sa.text("state = 'pending'"),
    )
    op.create_table(
        "active_strategy",
        sa.Column("mode", sa.String(length=8), nullable=False),
        sa.Column("strategy_version_id", sa.String(length=64), nullable=False),
        sa.Column("activation_event_id", sa.String(length=64), nullable=False),
        sa.Column("lock_version", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("mode = 'live'", name="ck_active_strategy_live"),
        sa.CheckConstraint("lock_version >= 1", name="ck_active_strategy_lock_version"),
        sa.ForeignKeyConstraint(
            ["strategy_version_id"], ["strategy_versions.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["activation_event_id"],
            ["strategy_version_events.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("mode"),
    )
    op.create_table(
        "today_decisions",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("snapshot_id", sa.String(length=64), nullable=False),
        sa.Column("strategy_version_id", sa.String(length=64), nullable=False),
        sa.Column("mode", sa.String(length=8), nullable=False),
        sa.Column("session", sa.Date(), nullable=False),
        sa.Column("decision_json", sa.JSON(), nullable=False),
        sa.Column("checksum", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("mode = 'live'", name="ck_today_decision_live"),
        sa.ForeignKeyConstraint(["snapshot_id"], ["data_snapshots.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["strategy_version_id"], ["strategy_versions.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "snapshot_id", "strategy_version_id", name="uq_today_decision_identity"
        ),
        sa.UniqueConstraint("checksum", name="uq_today_decision_checksum"),
    )
    for index_name, table_name, columns in _STANDARD_INDEXES:
        op.create_index(index_name, table_name, list(columns))
    op.create_index(
        "uq_backtest_scenarios_promotion_identity",
        "backtest_scenarios",
        ["backtest_id", "scenario"],
        unique=True,
        sqlite_where=sa.text("protocol = 'promotion'"),
    )
    bootstrap_factor_research_schema_v0011(
        bind,
        allow_unseeded=True,
    )


def downgrade() -> None:
    bind = op.get_bind()
    foreign_keys_enabled = int(bind.exec_driver_sql("PRAGMA foreign_keys").scalar_one())
    if bind.in_transaction():
        bind.commit()
    bind.execution_options(isolation_level="AUTOCOMMIT")
    bind.exec_driver_sql("PRAGMA foreign_keys=OFF")
    try:
        op.drop_table("today_decisions")
        op.drop_table("active_strategy")
        op.drop_index("uq_strategy_activation_pending_mode", table_name="strategy_activations")
        op.drop_table("strategy_activations")
        op.drop_table("strategy_version_events")
        op.drop_table("backtest_rejections")
        op.drop_index("uq_backtest_scenarios_promotion_identity", table_name="backtest_scenarios")
        op.drop_table("backtest_scenarios")
        op.drop_table("strategy_version_factors")
        op.drop_table("factor_evaluations")
        for table in VERSION_LINK_TABLES:
            op.drop_index(f"ix_{table}_strategy_version_id", table_name=table)
            _drop_version_link(bind, table)
        op.drop_table("strategy_versions")
        op.drop_table("factor_versions")
        install_immutable_triggers(bind)
    finally:
        if bind.in_transaction():
            bind.commit()
        bind.exec_driver_sql(f"PRAGMA foreign_keys={foreign_keys_enabled}")
        if bind.in_transaction():
            bind.commit()
        bind.execution_options(isolation_level="SERIALIZABLE")

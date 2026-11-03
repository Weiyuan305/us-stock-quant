from __future__ import annotations

from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.dialects import sqlite
from sqlalchemy.schema import CreateIndex

FACTOR_RESEARCH_TABLES = {
    "factor_versions",
    "factor_evaluations",
    "strategy_versions",
    "strategy_version_factors",
    "backtest_scenarios",
    "backtest_rejections",
    "strategy_version_events",
    "strategy_activations",
    "active_strategy",
    "today_decisions",
}
VERSION_LINK_TABLES = ("backtests", "screenings", "signal_batches")
TRIGGER_TABLES = FACTOR_RESEARCH_TABLES | set(VERSION_LINK_TABLES)
APPEND_ONLY_TABLES = (
    "factor_versions",
    "factor_evaluations",
    "strategy_versions",
    "strategy_version_factors",
    "backtest_scenarios",
    "backtest_rejections",
    "strategy_version_events",
    "today_decisions",
)

BASELINE_ID = "strategy-price-baseline-v2"
MOMENTUM_FACTOR_ID = "f237d05248db7807452b711da717feafcdf7271a81b3716510f26719d08ab02e"
RISK_FACTOR_ID = "97b462d2271ee42d87f39eb829e49de0a81ec7b41fe9caa99f0048a49b23ba43"
BASELINE_CONTENT_CHECKSUM = "e3275ab5421673d4c2b5f938ae79434d0a33e4b3fab6a50dcd77621c6fac2f4f"
PRICE_STRATEGY_IMPLEMENTATION_MANIFEST_V1 = {
    "manifest_version": 1,
    "functions": (
        "factors._score_column",
        "factors.score_price_strategy",
        "statistics.percentile_score",
        "statistics.weighted_available_score",
        "statistics.winsorize_series",
    ),
    "constants": ("MOMENTUM_WEIGHTS", "RISK_WEIGHTS"),
}
PRICE_STRATEGY_CODE_CHECKSUM = "b76a00a57159d12799dbb55abb0766558965745b4a74b50d7f0e082d488be759"
CREATED_EVENT_ID = "event-price-baseline-v2-created"
ACTIVATED_EVENT_ID = "event-price-baseline-v2-activated"
BOOTSTRAP_ACTIVATION_ID = "activation-price-baseline-v2-bootstrap"
SEEDED_AT = datetime(2026, 8, 17, tzinfo=UTC)
ACTIVATED_AT = datetime(2026, 8, 17, 0, 0, 1, tzinfo=UTC)
OBSERVATION_POLICY = {"as_of": "session_close", "lag_sessions": 1, "missing": None}

MOMENTUM_RECIPE = {
    "name": "Price momentum",
    "family": "momentum",
    "source_dependencies": ["price_volume"],
    "expression": {
        "operator": "weighted_sum",
        "terms": [
            {"weight": 0.6, "input": {"operator": "column", "name": "momentum_12_1"}},
            {"weight": 0.4, "input": {"operator": "column", "name": "momentum_6_1"}},
        ],
    },
    "observation_policy": OBSERVATION_POLICY,
    "expected_direction": 1,
    "primary_horizon": 20,
    "parent_factor_version_id": None,
}
RISK_RECIPE = {
    "name": "Price risk",
    "family": "risk",
    "source_dependencies": ["price_volume", "market"],
    "expression": {
        "operator": "weighted_sum",
        "terms": [
            {
                "weight": 0.4,
                "input": {"operator": "column", "name": "volatility_63d_score"},
            },
            {
                "weight": 0.35,
                "input": {"operator": "column", "name": "max_drawdown_252d_score"},
            },
            {
                "weight": 0.25,
                "input": {"operator": "column", "name": "beta_252d_score"},
            },
        ],
    },
    "observation_policy": OBSERVATION_POLICY,
    "expected_direction": 1,
    "primary_horizon": 20,
    "parent_factor_version_id": None,
}

V0011_STANDARD_INDEXES = (
    ("ix_factor_versions_family", "factor_versions", ("family",)),
    ("ix_factor_versions_created_at", "factor_versions", ("created_at",)),
    ("ix_factor_evaluations_factor_version_id", "factor_evaluations", ("factor_version_id",)),
    (
        "ix_factor_evaluations_context_snapshot_id",
        "factor_evaluations",
        ("context_snapshot_id",),
    ),
    ("ix_factor_evaluations_verdict", "factor_evaluations", ("verdict",)),
    ("ix_factor_evaluations_created_at", "factor_evaluations", ("created_at",)),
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
    ("ix_backtest_rejections_scenario_id", "backtest_rejections", ("scenario_id",)),
    (
        "ix_strategy_version_events_strategy_version_id",
        "strategy_version_events",
        ("strategy_version_id",),
    ),
    ("ix_strategy_version_events_event_type", "strategy_version_events", ("event_type",)),
    ("ix_strategy_version_events_created_at", "strategy_version_events", ("created_at",)),
    (
        "ix_strategy_activations_strategy_version_id",
        "strategy_activations",
        ("strategy_version_id",),
    ),
    ("ix_strategy_activations_state", "strategy_activations", ("state",)),
    ("ix_strategy_activations_created_at", "strategy_activations", ("created_at",)),
    ("ix_today_decisions_snapshot_id", "today_decisions", ("snapshot_id",)),
    (
        "ix_today_decisions_strategy_version_id",
        "today_decisions",
        ("strategy_version_id",),
    ),
    ("ix_today_decisions_created_at", "today_decisions", ("created_at",)),
)


def _build_v0011_metadata() -> sa.MetaData:
    metadata = sa.MetaData()
    for table_name in (
        "quant_research_runs",
        "research_context_snapshots",
        "data_snapshots",
        "backtests",
        "signal_batches",
    ):
        sa.Table(
            table_name,
            metadata,
            sa.Column("id", sa.String(64), primary_key=True),
            info={"v0011_external_stub": True},
        )

    sa.Table(
        "factor_versions",
        metadata,
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("family", sa.String(80), nullable=False),
        sa.Column("source_dependencies_json", sa.JSON(), nullable=False),
        sa.Column("expression_json", sa.JSON(), nullable=False),
        sa.Column("observation_policy_json", sa.JSON(), nullable=False),
        sa.Column("expected_direction", sa.Integer(), nullable=False),
        sa.Column("primary_horizon", sa.Integer(), nullable=False),
        sa.Column("code_checksum", sa.String(64), nullable=False),
        sa.Column(
            "parent_factor_version_id",
            sa.String(64),
            sa.ForeignKey("factor_versions.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "created_by_run_id",
            sa.String(64),
            sa.ForeignKey("quant_research_runs.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("expected_direction IN (-1, 1)", name="ck_factor_version_direction"),
        sa.CheckConstraint("primary_horizon IN (1, 5, 20, 60)", name="ck_factor_version_horizon"),
    )
    sa.Table(
        "factor_evaluations",
        metadata,
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "factor_version_id",
            sa.String(64),
            sa.ForeignKey("factor_versions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "context_snapshot_id",
            sa.String(64),
            sa.ForeignKey("research_context_snapshots.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("data_manifest_checksum", sa.String(64), nullable=False),
        sa.Column("judge_policy_version", sa.String(64), nullable=False),
        sa.Column("metrics_json", sa.JSON(), nullable=False),
        sa.Column("gates_json", sa.JSON(), nullable=False),
        sa.Column("artifacts_manifest_json", sa.JSON(), nullable=False),
        sa.Column("verdict", sa.String(16), nullable=False),
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "verdict IN ('blocked', 'failed', 'limited', 'qualified')",
            name="ck_factor_evaluation_verdict",
        ),
        sa.UniqueConstraint("checksum", name="uq_factor_evaluation_checksum"),
    )
    sa.Table(
        "strategy_versions",
        metadata,
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "parent_version_id",
            sa.String(64),
            sa.ForeignKey("strategy_versions.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("target_size", sa.Integer(), nullable=False),
        sa.Column("rebalance_rule", sa.String(16), nullable=False),
        sa.Column("hard_risk_policy_id", sa.String(64), nullable=False),
        sa.Column(
            "created_by_run_id",
            sa.String(64),
            sa.ForeignKey("quant_research_runs.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("content_checksum", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "target_size >= 5 AND target_size <= 40", name="ck_strategy_version_target_size"
        ),
        sa.CheckConstraint(
            "rebalance_rule IN ('weekly', 'biweekly', 'monthly')",
            name="ck_strategy_version_rebalance_rule",
        ),
        sa.CheckConstraint(
            "hard_risk_policy_id = 'northstar-hard-risk-v1'",
            name="ck_strategy_version_hard_risk",
        ),
        sa.UniqueConstraint("content_checksum", name="uq_strategy_version_content_checksum"),
    )
    sa.Table(
        "strategy_version_factors",
        metadata,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "strategy_version_id",
            sa.String(64),
            sa.ForeignKey("strategy_versions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "factor_version_id",
            sa.String(64),
            sa.ForeignKey("factor_versions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("weight", sa.Float(), nullable=False),
        sa.Column("direction", sa.Integer(), nullable=False),
        sa.Column("transform_json", sa.JSON(), nullable=False),
        sa.Column("missing_policy_json", sa.JSON(), nullable=False),
        sa.CheckConstraint("weight > 0 AND weight <= 1", name="ck_strategy_factor_weight"),
        sa.CheckConstraint("direction IN (-1, 1)", name="ck_strategy_factor_direction"),
        sa.UniqueConstraint(
            "strategy_version_id", "factor_version_id", name="uq_strategy_version_factor"
        ),
    )
    sa.Table(
        "backtest_scenarios",
        metadata,
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "backtest_id",
            sa.String(64),
            sa.ForeignKey("backtests.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "strategy_version_id",
            sa.String(64),
            sa.ForeignKey("strategy_versions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("protocol", sa.String(16), nullable=False),
        sa.Column("scenario", sa.String(64), nullable=False),
        sa.Column("execution_protocol_json", sa.JSON(), nullable=False),
        sa.Column("start_session", sa.Date(), nullable=False),
        sa.Column("end_session", sa.Date(), nullable=False),
        sa.Column("folds_json", sa.JSON(), nullable=False),
        sa.Column("costs_json", sa.JSON(), nullable=False),
        sa.Column("delay_sessions", sa.Integer(), nullable=False),
        sa.Column("capacity_json", sa.JSON(), nullable=False),
        sa.Column("metrics_json", sa.JSON(), nullable=False),
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "protocol IN ('exploration', 'promotion')", name="ck_backtest_scenario_protocol"
        ),
        sa.CheckConstraint("start_session <= end_session", name="ck_backtest_scenario_sessions"),
        sa.CheckConstraint("delay_sessions >= 0", name="ck_backtest_scenario_delay"),
        sa.UniqueConstraint("checksum", name="uq_backtest_scenario_checksum"),
    )
    sa.Table(
        "backtest_rejections",
        metadata,
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "scenario_id",
            sa.String(64),
            sa.ForeignKey("backtest_scenarios.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("signal_session", sa.Date(), nullable=False),
        sa.Column("execution_session", sa.Date(), nullable=False),
        sa.Column("ticker", sa.String(16), nullable=False),
        sa.Column("action", sa.String(8), nullable=False),
        sa.Column("requested_shares", sa.Float(), nullable=False),
        sa.Column("reason_code", sa.String(64), nullable=False),
        sa.Column("details_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("action IN ('buy', 'sell')", name="ck_backtest_rejection_action"),
        sa.CheckConstraint("requested_shares > 0", name="ck_backtest_rejection_requested_shares"),
        sa.CheckConstraint(
            "signal_session <= execution_session", name="ck_backtest_rejection_sessions"
        ),
    )
    sa.Table(
        "strategy_version_events",
        metadata,
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "strategy_version_id",
            sa.String(64),
            sa.ForeignKey("strategy_versions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("mode", sa.String(8), nullable=False),
        sa.Column("event_type", sa.String(32), nullable=False),
        sa.Column("actor_type", sa.String(16), nullable=False),
        sa.Column("actor_id", sa.String(128), nullable=True),
        sa.Column("payload_json", sa.JSON(), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("mode = 'live'", name="ck_strategy_version_event_live"),
        sa.CheckConstraint(
            "event_type IN ('created', 'validation_started', 'validation_failed', "
            "'shadow_started', 'paper_ready', 'activation_requested', 'activated', "
            "'superseded', 'rejected', 'rollback_requested', 'reactivated')",
            name="ck_strategy_version_event_type",
        ),
        sa.UniqueConstraint("idempotency_key", name="uq_strategy_version_event_idempotency"),
    )
    sa.Table(
        "strategy_activations",
        metadata,
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("mode", sa.String(8), nullable=False),
        sa.Column(
            "strategy_version_id",
            sa.String(64),
            sa.ForeignKey("strategy_versions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "replaced_strategy_version_id",
            sa.String(64),
            sa.ForeignKey("strategy_versions.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "request_event_id",
            sa.String(64),
            sa.ForeignKey("strategy_version_events.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("approved_by", sa.String(128), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("evidence_checksum", sa.String(64), nullable=False),
        sa.Column(
            "effective_snapshot_id",
            sa.String(64),
            sa.ForeignKey("data_snapshots.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "effective_signal_batch_id",
            sa.String(64),
            sa.ForeignKey("signal_batches.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "rollback_of_activation_id",
            sa.String(64),
            sa.ForeignKey("strategy_activations.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("warnings_json", sa.JSON(), nullable=False),
        sa.Column("note", sa.String(2000), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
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
        sa.UniqueConstraint("idempotency_key", name="uq_strategy_activation_idempotency"),
    )
    sa.Table(
        "active_strategy",
        metadata,
        sa.Column("mode", sa.String(8), primary_key=True),
        sa.Column(
            "strategy_version_id",
            sa.String(64),
            sa.ForeignKey("strategy_versions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "activation_event_id",
            sa.String(64),
            sa.ForeignKey("strategy_version_events.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("lock_version", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("mode = 'live'", name="ck_active_strategy_live"),
        sa.CheckConstraint("lock_version >= 1", name="ck_active_strategy_lock_version"),
    )
    sa.Table(
        "today_decisions",
        metadata,
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "snapshot_id",
            sa.String(64),
            sa.ForeignKey("data_snapshots.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "strategy_version_id",
            sa.String(64),
            sa.ForeignKey("strategy_versions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("mode", sa.String(8), nullable=False),
        sa.Column("session", sa.Date(), nullable=False),
        sa.Column("decision_json", sa.JSON(), nullable=False),
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("mode = 'live'", name="ck_today_decision_live"),
        sa.UniqueConstraint(
            "snapshot_id", "strategy_version_id", name="uq_today_decision_identity"
        ),
        sa.UniqueConstraint("checksum", name="uq_today_decision_checksum"),
    )

    for index_name, table_name, columns in V0011_STANDARD_INDEXES:
        table = metadata.tables[table_name]
        sa.Index(index_name, *(table.c[column] for column in columns))
    activation_table = metadata.tables["strategy_activations"]
    sa.Index(
        "uq_strategy_activation_pending_mode",
        activation_table.c.mode,
        unique=True,
        sqlite_where=sa.text("state = 'pending'"),
    )
    scenario_table = metadata.tables["backtest_scenarios"]
    sa.Index(
        "uq_backtest_scenarios_promotion_identity",
        scenario_table.c.backtest_id,
        scenario_table.c.scenario,
        unique=True,
        sqlite_where=sa.text("protocol = 'promotion'"),
    )
    return metadata


V0011_METADATA = _build_v0011_metadata()

_IMMUTABLE_ACTIVATION_COLUMNS = (
    "id",
    "mode",
    "strategy_version_id",
    "replaced_strategy_version_id",
    "request_event_id",
    "approved_by",
    "approved_at",
    "evidence_checksum",
    "rollback_of_activation_id",
    "warnings_json",
    "note",
    "idempotency_key",
    "created_at",
)


def _normalize_sql(value: str) -> str:
    return " ".join(value.split()).lower()


def _immutable_trigger_sql(table: str, operation: str) -> str:
    return f"""
        CREATE TRIGGER trg_{table}_{operation.lower()}_immutable
        BEFORE {operation} ON {table}
        BEGIN
            SELECT RAISE(ABORT, '{table} is immutable');
        END
    """


def _activation_transition_trigger_sql() -> str:
    unchanged = "\n                  AND ".join(
        f"NEW.{column} IS OLD.{column}" for column in _IMMUTABLE_ACTIVATION_COLUMNS
    )
    return f"""
        CREATE TRIGGER trg_strategy_activations_update_transition
        BEFORE UPDATE ON strategy_activations
        WHEN NOT (
            OLD.state = 'pending'
            AND NEW.state IN ('activated', 'failed', 'cancelled', 'superseded')
            AND {unchanged}
            AND (
                (NEW.state = 'activated'
                    AND OLD.activated_at IS NULL AND NEW.activated_at IS NOT NULL
                    AND OLD.effective_snapshot_id IS NULL
                    AND NEW.effective_snapshot_id IS NOT NULL
                    AND OLD.effective_signal_batch_id IS NULL
                    AND NEW.effective_signal_batch_id IS NOT NULL
                    AND NEW.safe_error_json IS OLD.safe_error_json)
                OR (NEW.state = 'failed'
                    AND OLD.safe_error_json IS NULL AND NEW.safe_error_json IS NOT NULL
                    AND NEW.effective_snapshot_id IS OLD.effective_snapshot_id
                    AND NEW.effective_signal_batch_id IS OLD.effective_signal_batch_id
                    AND NEW.activated_at IS OLD.activated_at)
                OR (NEW.state IN ('cancelled', 'superseded')
                    AND NEW.effective_snapshot_id IS OLD.effective_snapshot_id
                    AND NEW.effective_signal_batch_id IS OLD.effective_signal_batch_id
                    AND NEW.activated_at IS OLD.activated_at
                    AND NEW.safe_error_json IS OLD.safe_error_json)
            )
        )
        BEGIN
            SELECT RAISE(ABORT, 'invalid strategy activation transition');
        END
    """


def _activation_request_link_is_invalid_sql() -> str:
    return """
        (
            NEW.rollback_of_activation_id IS NULL
            AND NOT EXISTS (
                SELECT 1 FROM strategy_version_events AS event
                WHERE event.id = NEW.request_event_id
                  AND event.strategy_version_id = NEW.strategy_version_id
                  AND event.event_type = 'activation_requested'
            )
        ) OR (
            NEW.rollback_of_activation_id IS NOT NULL
            AND NOT EXISTS (
                SELECT 1
                FROM strategy_version_events AS event
                JOIN strategy_activations AS original
                  ON original.id = NEW.rollback_of_activation_id
                WHERE event.id = NEW.request_event_id
                  AND event.strategy_version_id = NEW.strategy_version_id
                  AND event.event_type = 'rollback_requested'
                  AND original.state = 'activated'
                  AND original.strategy_version_id = NEW.replaced_strategy_version_id
                  AND original.replaced_strategy_version_id = NEW.strategy_version_id
            )
        )
    """


def _activation_insert_consistency_trigger_sql() -> str:
    invalid_request_link = _activation_request_link_is_invalid_sql()
    return f"""
        CREATE TRIGGER trg_strategy_activations_insert_consistency
        BEFORE INSERT ON strategy_activations
        WHEN NEW.state != 'pending'
          OR NEW.request_event_id IS NULL
          OR NEW.effective_snapshot_id IS NOT NULL
          OR NEW.effective_signal_batch_id IS NOT NULL
          OR ({invalid_request_link})
        BEGIN
            SELECT RAISE(ABORT, 'runtime activation must be pending with exact request event');
        END
    """


def _activation_update_consistency_trigger_sql() -> str:
    invalid_request_link = _activation_request_link_is_invalid_sql()
    return f"""
        CREATE TRIGGER trg_strategy_activations_update_consistency
        BEFORE UPDATE ON strategy_activations
        WHEN ({invalid_request_link}) OR (
            NEW.effective_snapshot_id IS NOT NULL
            AND NOT EXISTS (
                SELECT 1 FROM data_snapshots AS snapshot
                WHERE snapshot.id = NEW.effective_snapshot_id AND snapshot.mode = 'live'
            )
        ) OR (
            NEW.effective_signal_batch_id IS NOT NULL
            AND NOT EXISTS (
                SELECT 1 FROM signal_batches AS batch
                WHERE batch.id = NEW.effective_signal_batch_id
                  AND batch.mode = 'live'
                  AND batch.strategy_version_id = NEW.strategy_version_id
                  AND batch.snapshot_id = NEW.effective_snapshot_id
            )
        )
        BEGIN
            SELECT RAISE(ABORT, 'activation request event or live strategy link mismatch');
        END
    """


def _activation_event_payload_trigger_sql() -> str:
    return """
        CREATE TRIGGER trg_strategy_version_events_insert_activation_payload
        BEFORE INSERT ON strategy_version_events
        WHEN NEW.event_type IN ('activated', 'reactivated')
          AND CASE
              WHEN json_valid(NEW.payload_json) = 0 THEN 1
              WHEN json_type(NEW.payload_json) != 'object'
                OR json_type(NEW.payload_json, '$.activation_id') != 'text'
                OR trim(json_extract(NEW.payload_json, '$.activation_id')) = ''
                OR json_type(NEW.payload_json, '$.effective_snapshot_id') IS NULL
                OR json_type(NEW.payload_json, '$.effective_snapshot_id')
                    NOT IN ('text', 'null')
                OR json_type(NEW.payload_json, '$.effective_signal_batch_id') IS NULL
                OR json_type(NEW.payload_json, '$.effective_signal_batch_id')
                    NOT IN ('text', 'null')
                OR (SELECT COUNT(*) FROM json_each(NEW.payload_json)) != 3
                THEN 1
              ELSE (
                  NOT EXISTS (
                      SELECT 1 FROM strategy_activations AS activation
                      WHERE activation.id = json_extract(NEW.payload_json, '$.activation_id')
                        AND activation.strategy_version_id = NEW.strategy_version_id
                        AND activation.state = 'activated'
                        AND json_extract(NEW.payload_json, '$.effective_snapshot_id')
                            IS activation.effective_snapshot_id
                        AND json_extract(NEW.payload_json, '$.effective_signal_batch_id')
                            IS activation.effective_signal_batch_id
                        AND (
                            (NEW.event_type = 'activated'
                                AND activation.rollback_of_activation_id IS NULL)
                            OR (NEW.event_type = 'reactivated'
                                AND activation.rollback_of_activation_id IS NOT NULL)
                        )
                  )
                  OR EXISTS (
                      SELECT 1 FROM strategy_version_events AS prior
                      WHERE prior.event_type IN ('activated', 'reactivated')
                        AND json_valid(prior.payload_json) = 1
                        AND json_extract(prior.payload_json, '$.activation_id')
                            = json_extract(NEW.payload_json, '$.activation_id')
                  )
              )
          END
        BEGIN
            SELECT RAISE(
                ABORT,
                'activation event requires exact activation payload and activated relationship'
            );
        END
    """


def _active_strategy_consistency_trigger_sql(operation: str) -> str:
    update_requirements = ""
    if operation == "UPDATE":
        update_requirements = """
              AND NEW.activation_event_id != OLD.activation_event_id
              AND activation.id != json_extract(
                  (SELECT payload_json FROM strategy_version_events
                   WHERE id = OLD.activation_event_id), '$.activation_id'
              )
              AND activation.replaced_strategy_version_id = OLD.strategy_version_id
              AND julianday(event.created_at) > julianday(
                  (SELECT created_at FROM strategy_version_events
                   WHERE id = OLD.activation_event_id)
              )
              AND NEW.lock_version = OLD.lock_version + 1
        """
    return f"""
        CREATE TRIGGER trg_active_strategy_{operation.lower()}_consistency
        BEFORE {operation} ON active_strategy
        WHEN NOT EXISTS (
            SELECT 1 FROM strategy_version_events AS event
            JOIN strategy_activations AS activation
              ON activation.id = json_extract(event.payload_json, '$.activation_id')
            WHERE event.id = NEW.activation_event_id
              AND event.strategy_version_id = NEW.strategy_version_id
              AND event.event_type IN ('activated', 'reactivated')
              AND json_valid(event.payload_json) = 1
              AND json_type(event.payload_json) = 'object'
              AND json_type(event.payload_json, '$.activation_id') = 'text'
              AND json_type(event.payload_json, '$.effective_snapshot_id')
                  IN ('text', 'null')
              AND json_type(event.payload_json, '$.effective_signal_batch_id')
                  IN ('text', 'null')
              AND (SELECT COUNT(*) FROM json_each(event.payload_json)) = 3
              AND json_extract(event.payload_json, '$.effective_snapshot_id')
                  IS activation.effective_snapshot_id
              AND json_extract(event.payload_json, '$.effective_signal_batch_id')
                  IS activation.effective_signal_batch_id
              AND activation.strategy_version_id = NEW.strategy_version_id
              AND activation.state = 'activated'
              AND (
                  SELECT COUNT(*) FROM strategy_version_events AS outcome
                  WHERE outcome.event_type IN ('activated', 'reactivated')
                    AND json_valid(outcome.payload_json) = 1
                    AND json_extract(outcome.payload_json, '$.activation_id') = activation.id
              ) = 1
              AND (
                  (event.event_type = 'activated'
                      AND activation.rollback_of_activation_id IS NULL)
                  OR (event.event_type = 'reactivated'
                      AND activation.rollback_of_activation_id IS NOT NULL)
              )
              {update_requirements}
        )
        BEGIN
            SELECT RAISE(ABORT, 'active strategy requires a matching activated activation');
        END
    """


def _backtest_scenario_consistency_trigger_sql() -> str:
    return """
        CREATE TRIGGER trg_backtest_scenarios_insert_consistency
        BEFORE INSERT ON backtest_scenarios
        WHEN NOT EXISTS (
            SELECT 1 FROM backtests AS backtest
            WHERE backtest.id = NEW.backtest_id
              AND backtest.strategy_version_id = NEW.strategy_version_id
              AND backtest.mode = 'live'
              AND EXISTS (
                  SELECT 1 FROM data_snapshots AS snapshot
                  WHERE snapshot.id = backtest.snapshot_id
                    AND snapshot.mode = 'live'
              )
        )
        BEGIN
            SELECT RAISE(ABORT, 'backtest strategy requires matching live parent and snapshot');
        END
    """


def _version_link_live_trigger_sql(table: str, operation: str) -> str:
    return f"""
        CREATE TRIGGER trg_{table}_{operation.lower()}_live_version
        BEFORE {operation} ON {table}
        WHEN NEW.strategy_version_id IS NOT NULL
          AND (
              NEW.mode != 'live'
              OR NOT EXISTS (
                  SELECT 1 FROM data_snapshots AS snapshot
                  WHERE snapshot.id = NEW.snapshot_id
                    AND snapshot.mode = 'live'
              )
          )
        BEGIN
            SELECT RAISE(ABORT, '{table} formal strategy requires live row and live snapshot');
        END
    """


def _today_decision_consistency_trigger_sql() -> str:
    return """
        CREATE TRIGGER trg_today_decisions_insert_consistency
        BEFORE INSERT ON today_decisions
        WHEN NOT EXISTS (
            SELECT 1 FROM data_snapshots AS snapshot
            WHERE snapshot.id = NEW.snapshot_id AND snapshot.mode = 'live'
        ) OR NOT EXISTS (
            SELECT 1 FROM active_strategy AS active
            WHERE active.mode = 'live'
              AND active.strategy_version_id = NEW.strategy_version_id
        )
        BEGIN
            SELECT RAISE(ABORT, 'today decision requires live snapshot and active strategy');
        END
    """


def _trigger_sql() -> dict[str, tuple[str, ...]]:
    result = {
        table: tuple(_immutable_trigger_sql(table, operation) for operation in ("UPDATE", "DELETE"))
        for table in APPEND_ONLY_TABLES
    }
    result["strategy_activations"] = (
        _activation_transition_trigger_sql(),
        _immutable_trigger_sql("strategy_activations", "DELETE"),
        _activation_insert_consistency_trigger_sql(),
        _activation_update_consistency_trigger_sql(),
    )
    result["strategy_version_events"] = (
        *result["strategy_version_events"],
        _activation_event_payload_trigger_sql(),
    )
    result["active_strategy"] = (
        _active_strategy_consistency_trigger_sql("INSERT"),
        _active_strategy_consistency_trigger_sql("UPDATE"),
    )
    result["backtest_scenarios"] = (
        *result["backtest_scenarios"],
        _backtest_scenario_consistency_trigger_sql(),
    )
    result["today_decisions"] = (
        *result["today_decisions"],
        _today_decision_consistency_trigger_sql(),
    )
    for table in VERSION_LINK_TABLES:
        result[table] = tuple(
            _version_link_live_trigger_sql(table, operation) for operation in ("INSERT", "UPDATE")
        )
    return result


TRIGGER_SQL = _trigger_sql()


def _raise_unsupported(reason: str) -> RuntimeError:
    return RuntimeError(f"unsupported factor research schema: {reason}")


def _assert_no_foreign_key_violations(bind: sa.Connection, *, phase: str) -> None:
    if any(
        bind.exec_driver_sql(f"PRAGMA foreign_key_check('{table}')").first() is not None
        for table in sorted(FACTOR_RESEARCH_TABLES | set(VERSION_LINK_TABLES))
    ):
        raise _raise_unsupported(f"foreign key violations {phase}")


def _metadata_table_signature(table: sa.Table) -> tuple[object, ...]:
    dialect = sqlite.dialect()
    columns = tuple(
        (
            column.name,
            _normalize_sql(column.type.compile(dialect=dialect)),
            column.nullable,
            None if column.server_default is None else str(column.server_default.arg),
        )
        for column in table.columns
    )
    primary_key = (table.primary_key.name, tuple(column.name for column in table.primary_key))
    checks = frozenset(
        (constraint.name, _normalize_sql(str(constraint.sqltext)))
        for constraint in table.constraints
        if isinstance(constraint, sa.CheckConstraint)
    )
    uniques = frozenset(
        (constraint.name, tuple(column.name for column in constraint.columns))
        for constraint in table.constraints
        if isinstance(constraint, sa.UniqueConstraint)
    )
    foreign_keys = frozenset(
        (
            constraint.name,
            tuple(element.parent.name for element in constraint.elements),
            constraint.elements[0].column.table.name,
            tuple(element.column.name for element in constraint.elements),
            constraint.ondelete,
        )
        for constraint in table.constraints
        if isinstance(constraint, sa.ForeignKeyConstraint)
    )
    indexes = frozenset(
        _normalize_sql(str(CreateIndex(index).compile(dialect=dialect))) for index in table.indexes
    )
    return columns, primary_key, checks, uniques, foreign_keys, indexes


def assert_current_factor_research_orm_parity(metadata: sa.MetaData) -> None:
    for table_name in FACTOR_RESEARCH_TABLES:
        if table_name == "today_decisions":
            continue
        current = metadata.tables.get(table_name)
        if current is None or _metadata_table_signature(current) != _metadata_table_signature(
            V0011_METADATA.tables[table_name]
        ):
            raise _raise_unsupported(f"current ORM parity mismatch: {table_name}")
    for table_name in VERSION_LINK_TABLES:
        current = metadata.tables.get(table_name)
        if current is None or "strategy_version_id" not in current.c:
            raise _raise_unsupported(f"current ORM parity mismatch: {table_name}")
        column = current.c.strategy_version_id
        foreign_keys = [
            constraint
            for constraint in current.foreign_key_constraints
            if tuple(element.parent.name for element in constraint.elements)
            == ("strategy_version_id",)
        ]
        indexes = [
            index
            for index in current.indexes
            if tuple(item.name for item in index.columns) == ("strategy_version_id",)
        ]
        if (
            _normalize_sql(column.type.compile(dialect=sqlite.dialect())) != "varchar(64)"
            or column.nullable is not True
            or column.server_default is not None
            or len(foreign_keys) != 1
            or foreign_keys[0].elements[0].column.table.name != "strategy_versions"
            or foreign_keys[0].elements[0].column.name != "id"
            or foreign_keys[0].ondelete != "RESTRICT"
            or [index.name for index in indexes] != [f"ix_{table_name}_strategy_version_id"]
        ):
            raise _raise_unsupported(f"current ORM parity mismatch: {table_name}")


def _structure_state(bind: sa.Connection) -> str:
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())
    table_collisions = sorted(FACTOR_RESEARCH_TABLES.intersection(existing_tables))
    column_collisions = sorted(
        table
        for table in VERSION_LINK_TABLES
        if table in existing_tables
        and "strategy_version_id" in {column["name"] for column in inspector.get_columns(table)}
    )
    if not table_collisions and not column_collisions:
        return "absent"
    if set(table_collisions) != FACTOR_RESEARCH_TABLES or set(column_collisions) != set(
        VERSION_LINK_TABLES
    ):
        details = ", ".join([*table_collisions, *column_collisions])
        raise _raise_unsupported(f"partial structures: {details}")

    for table_name in FACTOR_RESEARCH_TABLES:
        if table_name == "today_decisions":
            from us_stock_quant.infrastructure.today_decision_schema_v0016 import (
                is_today_decision_schema_v0016,
            )

            if is_today_decision_schema_v0016(bind):
                continue
        expected_table = V0011_METADATA.tables[table_name]
        actual_columns = [
            (
                column["name"],
                _normalize_sql(column["type"].compile(dialect=bind.dialect)),
                column["nullable"],
                column["default"],
            )
            for column in inspector.get_columns(table_name)
        ]
        expected_columns = [
            (
                column.name,
                _normalize_sql(column.type.compile(dialect=bind.dialect)),
                column.nullable,
                None if column.server_default is None else str(column.server_default.arg),
            )
            for column in expected_table.columns
        ]
        if actual_columns != expected_columns:
            raise _raise_unsupported(f"column definition mismatch: {table_name}")
        actual_primary_key = inspector.get_pk_constraint(table_name)
        expected_primary_key = expected_table.primary_key
        if (
            actual_primary_key["constrained_columns"]
            != [column.name for column in expected_primary_key.columns]
            or actual_primary_key.get("name") != expected_primary_key.name
        ):
            raise _raise_unsupported(f"primary key mismatch: {table_name}")
        actual_checks = {
            (constraint.get("name"), _normalize_sql(str(constraint.get("sqltext", ""))))
            for constraint in inspector.get_check_constraints(table_name)
        }
        expected_checks = {
            (constraint.name, _normalize_sql(str(constraint.sqltext)))
            for constraint in expected_table.constraints
            if isinstance(constraint, sa.CheckConstraint)
        }
        if actual_checks != expected_checks:
            raise _raise_unsupported(f"check constraint mismatch: {table_name}")
        actual_uniques = {
            (constraint.get("name"), tuple(constraint.get("column_names") or ()))
            for constraint in inspector.get_unique_constraints(table_name)
        }
        expected_uniques = {
            (constraint.name, tuple(column.name for column in constraint.columns))
            for constraint in expected_table.constraints
            if isinstance(constraint, sa.UniqueConstraint)
        }
        if actual_uniques != expected_uniques:
            raise _raise_unsupported(f"unique constraint mismatch: {table_name}")
        actual_foreign_keys = {
            (
                constraint.get("name"),
                tuple(constraint.get("constrained_columns") or ()),
                constraint.get("referred_table"),
                tuple(constraint.get("referred_columns") or ()),
                constraint.get("options", {}).get("ondelete"),
            )
            for constraint in inspector.get_foreign_keys(table_name)
        }
        expected_foreign_keys = {
            (
                constraint.name,
                tuple(element.parent.name for element in constraint.elements),
                constraint.elements[0].column.table.name,
                tuple(element.column.name for element in constraint.elements),
                constraint.ondelete,
            )
            for constraint in expected_table.constraints
            if isinstance(constraint, sa.ForeignKeyConstraint)
        }
        if actual_foreign_keys != expected_foreign_keys:
            raise _raise_unsupported(f"foreign key mismatch: {table_name}")
        actual_indexes = {
            _normalize_sql(sql)
            for (sql,) in bind.execute(
                sa.text(
                    "SELECT sql FROM sqlite_master WHERE type='index' "
                    "AND tbl_name=:name AND sql IS NOT NULL"
                ),
                {"name": table_name},
            ).tuples()
        }
        expected_indexes = {
            _normalize_sql(str(CreateIndex(index).compile(dialect=bind.dialect)))
            for index in expected_table.indexes
        }
        if actual_indexes != expected_indexes:
            raise _raise_unsupported(f"index definition mismatch: {table_name}")

    for table_name in VERSION_LINK_TABLES:
        column = next(
            column
            for column in inspector.get_columns(table_name)
            if column["name"] == "strategy_version_id"
        )
        matching_foreign_keys = [
            row
            for row in bind.exec_driver_sql(f'PRAGMA foreign_key_list("{table_name}")').all()
            if row[3] == "strategy_version_id"
        ]
        matching_indexes = [
            index
            for index in inspector.get_indexes(table_name)
            if index["column_names"] == ["strategy_version_id"]
        ]
        if (
            column["nullable"] is not True
            or column["default"] is not None
            or len(matching_foreign_keys) != 1
            or matching_foreign_keys[0][2] != "strategy_versions"
            or matching_foreign_keys[0][4] != "id"
            or matching_foreign_keys[0][6] != "RESTRICT"
            or [index["name"] for index in matching_indexes]
            != [f"ix_{table_name}_strategy_version_id"]
        ):
            raise _raise_unsupported(f"legacy version link mismatch: {table_name}")
    return "present"


def _actual_trigger_sql(bind: sa.Connection) -> dict[str, set[str]]:
    result: dict[str, set[str]] = {}
    for table in TRIGGER_TABLES:
        expected_names = {
            statement.split("CREATE TRIGGER ", 1)[1].split(None, 1)[0]
            for statement in TRIGGER_SQL.get(table, ())
        }
        found = {
            _normalize_sql(sql or "")
            for name, sql in bind.execute(
                sa.text(
                    "SELECT name,sql FROM sqlite_master WHERE type='trigger' "
                    "AND tbl_name=:table ORDER BY name"
                ),
                {"table": table},
            ).tuples()
            if table in FACTOR_RESEARCH_TABLES or name in expected_names
        }
        result[table] = found
    return result


def _expected_trigger_sql() -> dict[str, set[str]]:
    return {
        table: {_normalize_sql(sql) for sql in TRIGGER_SQL.get(table, ())}
        for table in TRIGGER_TABLES
    }


def _expected_runtime_augmented_trigger_sql() -> dict[str, set[str]]:
    result = _expected_trigger_sql()
    additions = {
        "factor_evaluations": """
            CREATE TRIGGER trg_factor_evaluations_require_running
            BEFORE INSERT ON factor_evaluations
            WHEN NOT EXISTS (SELECT 1 FROM research_context_snapshots c
                JOIN quant_research_runs r ON r.id = c.run_id
                WHERE c.id = NEW.context_snapshot_id AND r.state = 'running')
                OR EXISTS (SELECT 1 FROM factor_judge_attempt_failures f
                WHERE f.attempt_id = NEW.id)
            BEGIN
                SELECT RAISE(ABORT, 'research run is not active');
            END
        """,
        "strategy_versions": """
            CREATE TRIGGER trg_strategy_versions_require_running_creator
            BEFORE INSERT ON strategy_versions
            WHEN NEW.created_by_run_id IS NOT NULL AND NOT EXISTS
                (SELECT 1 FROM quant_research_runs r
                WHERE r.id = NEW.created_by_run_id AND r.state = 'running')
            BEGIN
                SELECT RAISE(ABORT, 'research run is not active');
            END
        """,
    }
    for table, statement in additions.items():
        result[table] = {*result[table], _normalize_sql(statement)}
    return result


def _expected_v0016_trigger_sql(*, runtime_augmented: bool) -> dict[str, set[str]]:
    from us_stock_quant.infrastructure.today_decision_schema_v0016 import (
        today_decision_trigger_sql,
    )

    result = (
        _expected_runtime_augmented_trigger_sql() if runtime_augmented else _expected_trigger_sql()
    )
    result["today_decisions"] = {
        _normalize_sql(sql) for sql in today_decision_trigger_sql().values()
    }
    return result


def _new_tables_are_empty(bind: sa.Connection) -> bool:
    return all(
        bind.exec_driver_sql(f'SELECT 1 FROM "{table}" LIMIT 1').first() is None
        for table in FACTOR_RESEARCH_TABLES
    )


def _baseline_is_canonical(bind: sa.Connection) -> bool:
    metadata = sa.MetaData()
    tables = {
        name: sa.Table(name, metadata, autoload_with=bind)
        for name in (
            "factor_versions",
            "strategy_versions",
            "strategy_version_factors",
            "strategy_version_events",
            "strategy_activations",
        )
    }
    seeded_at = SEEDED_AT.replace(tzinfo=None)
    activated_at = ACTIVATED_AT.replace(tzinfo=None)

    factor_rows = [
        dict(row)
        for row in bind.execute(
            sa.select(tables["factor_versions"])
            .where(tables["factor_versions"].c.id.in_((MOMENTUM_FACTOR_ID, RISK_FACTOR_ID)))
            .order_by(tables["factor_versions"].c.id)
        ).mappings()
    ]
    expected_factors = []
    for factor_id, recipe in sorted(
        ((MOMENTUM_FACTOR_ID, MOMENTUM_RECIPE), (RISK_FACTOR_ID, RISK_RECIPE))
    ):
        expected_factors.append(
            {
                "id": factor_id,
                "name": recipe["name"],
                "family": recipe["family"],
                "source_dependencies_json": recipe["source_dependencies"],
                "expression_json": recipe["expression"],
                "observation_policy_json": recipe["observation_policy"],
                "expected_direction": recipe["expected_direction"],
                "primary_horizon": recipe["primary_horizon"],
                "code_checksum": PRICE_STRATEGY_CODE_CHECKSUM,
                "parent_factor_version_id": None,
                "created_by_run_id": None,
                "created_at": seeded_at,
            }
        )
    if factor_rows != expected_factors:
        return False

    strategy_rows = [
        dict(row)
        for row in bind.execute(
            sa.select(tables["strategy_versions"]).where(
                tables["strategy_versions"].c.id == BASELINE_ID
            )
        ).mappings()
    ]
    if strategy_rows != [
        {
            "id": BASELINE_ID,
            "parent_version_id": None,
            "target_size": 20,
            "rebalance_rule": "monthly",
            "hard_risk_policy_id": "northstar-hard-risk-v1",
            "created_by_run_id": None,
            "content_checksum": BASELINE_CONTENT_CHECKSUM,
            "created_at": seeded_at,
        }
    ]:
        return False

    link_rows = [
        dict(row)
        for row in bind.execute(
            sa.select(tables["strategy_version_factors"])
            .where(tables["strategy_version_factors"].c.strategy_version_id == BASELINE_ID)
            .order_by(tables["strategy_version_factors"].c.id)
        ).mappings()
    ]
    if link_rows != [
        {
            "id": 1,
            "strategy_version_id": BASELINE_ID,
            "factor_version_id": MOMENTUM_FACTOR_ID,
            "weight": 0.65,
            "direction": 1,
            "transform_json": {"operator": "identity"},
            "missing_policy_json": {"missing": None},
        },
        {
            "id": 2,
            "strategy_version_id": BASELINE_ID,
            "factor_version_id": RISK_FACTOR_ID,
            "weight": 0.35,
            "direction": 1,
            "transform_json": {"operator": "identity"},
            "missing_policy_json": {"missing": None},
        },
    ]:
        return False

    event_rows = [
        dict(row)
        for row in bind.execute(
            sa.select(tables["strategy_version_events"])
            .where(
                tables["strategy_version_events"].c.id.in_((CREATED_EVENT_ID, ACTIVATED_EVENT_ID))
            )
            .order_by(tables["strategy_version_events"].c.created_at)
        ).mappings()
    ]
    if event_rows != [
        {
            "id": CREATED_EVENT_ID,
            "strategy_version_id": BASELINE_ID,
            "mode": "live",
            "event_type": "created",
            "actor_type": "system",
            "actor_id": None,
            "payload_json": {},
            "idempotency_key": "bootstrap-price-baseline-v2-created",
            "created_at": seeded_at,
        },
        {
            "id": ACTIVATED_EVENT_ID,
            "strategy_version_id": BASELINE_ID,
            "mode": "live",
            "event_type": "activated",
            "actor_type": "system",
            "actor_id": None,
            "payload_json": {
                "activation_id": BOOTSTRAP_ACTIVATION_ID,
                "effective_snapshot_id": None,
                "effective_signal_batch_id": None,
            },
            "idempotency_key": "bootstrap-price-baseline-v2-activated",
            "created_at": activated_at,
        },
    ]:
        return False

    activation_rows = [
        dict(row)
        for row in bind.execute(
            sa.select(tables["strategy_activations"]).where(
                tables["strategy_activations"].c.id == BOOTSTRAP_ACTIVATION_ID
            )
        ).mappings()
    ]
    if activation_rows != [
        {
            "id": BOOTSTRAP_ACTIVATION_ID,
            "mode": "live",
            "strategy_version_id": BASELINE_ID,
            "replaced_strategy_version_id": None,
            "request_event_id": None,
            "approved_by": "system",
            "approved_at": activated_at,
            "evidence_checksum": BASELINE_CONTENT_CHECKSUM,
            "effective_snapshot_id": None,
            "effective_signal_batch_id": None,
            "rollback_of_activation_id": None,
            "state": "activated",
            "warnings_json": [],
            "note": "Bootstrap the validated price-baseline-v2 strategy.",
            "idempotency_key": "bootstrap-price-baseline-v2-activation",
            "safe_error_json": None,
            "created_at": seeded_at,
            "activated_at": activated_at,
        }
    ]:
        return False

    pointer_total = bind.exec_driver_sql("SELECT COUNT(*) FROM active_strategy").scalar_one()
    pointer_count = bind.execute(
        sa.text(
            "SELECT COUNT(*) FROM active_strategy AS active "
            "JOIN strategy_version_events AS event ON event.id=active.activation_event_id "
            "JOIN strategy_activations AS activation "
            "ON activation.id=json_extract(event.payload_json,'$.activation_id') "
            "WHERE active.mode='live' AND event.strategy_version_id=active.strategy_version_id "
            "AND event.event_type IN ('activated','reactivated') "
            "AND json_type(event.payload_json)='object' "
            "AND json_type(event.payload_json,'$.activation_id')='text' "
            "AND trim(json_extract(event.payload_json,'$.activation_id')) != '' "
            "AND json_type(event.payload_json,'$.effective_snapshot_id') "
            "IN ('text','null') "
            "AND json_type(event.payload_json,'$.effective_signal_batch_id') "
            "IN ('text','null') "
            "AND (SELECT COUNT(*) FROM json_each(event.payload_json))=3 "
            "AND activation.strategy_version_id=active.strategy_version_id "
            "AND json_extract(event.payload_json,'$.effective_snapshot_id') "
            "IS activation.effective_snapshot_id "
            "AND json_extract(event.payload_json,'$.effective_signal_batch_id') "
            "IS activation.effective_signal_batch_id "
            "AND activation.state='activated' AND active.lock_version >= 1 "
            "AND ((event.event_type='activated' "
            "AND activation.rollback_of_activation_id IS NULL) "
            "OR (event.event_type='reactivated' "
            "AND activation.rollback_of_activation_id IS NOT NULL)) "
            "AND active.updated_at IS NOT NULL"
        )
    ).scalar_one()
    return pointer_total == 1 and pointer_count == 1


def factor_research_schema_state(bind: sa.Connection) -> str:
    structure = _structure_state(bind)
    if structure == "absent":
        return "absent"
    _assert_no_foreign_key_violations(bind, phase="before bootstrap")
    actual_triggers = _actual_trigger_sql(bind)
    expected_triggers = _expected_trigger_sql()
    if all(not triggers for triggers in actual_triggers.values()) and _new_tables_are_empty(bind):
        return "unseeded"
    if actual_triggers in (
        expected_triggers,
        _expected_runtime_augmented_trigger_sql(),
        _expected_v0016_trigger_sql(runtime_augmented=False),
        _expected_v0016_trigger_sql(runtime_augmented=True),
    ) and _baseline_is_canonical(bind):
        return "canonical"
    raise _raise_unsupported("canonical seed or triggers do not match")


def prepare_absent_factor_research_schema_v0011(bind: sa.Connection) -> None:
    """Finish the three additive legacy links after metadata creates the 0011 tables."""
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())
    if not FACTOR_RESEARCH_TABLES <= existing_tables:
        raise _raise_unsupported("metadata did not create every 0011 table")
    for table_name in VERSION_LINK_TABLES:
        columns = {column["name"] for column in inspector.get_columns(table_name)}
        if "strategy_version_id" not in columns:
            bind.exec_driver_sql(
                f'ALTER TABLE "{table_name}" ADD COLUMN strategy_version_id VARCHAR(64) '
                "REFERENCES strategy_versions (id) ON DELETE RESTRICT"
            )
        indexes = {index["name"] for index in sa.inspect(bind).get_indexes(table_name)}
        index_name = f"ix_{table_name}_strategy_version_id"
        if index_name not in indexes:
            bind.exec_driver_sql(
                f'CREATE INDEX "{index_name}" ON "{table_name}" (strategy_version_id)'
            )


def _seed_baseline(bind: sa.Connection) -> None:
    metadata = sa.MetaData()
    factor_versions = sa.Table("factor_versions", metadata, autoload_with=bind)
    strategy_versions = sa.Table("strategy_versions", metadata, autoload_with=bind)
    strategy_factors = sa.Table("strategy_version_factors", metadata, autoload_with=bind)
    strategy_events = sa.Table("strategy_version_events", metadata, autoload_with=bind)
    activations = sa.Table("strategy_activations", metadata, autoload_with=bind)
    active_strategy = sa.Table("active_strategy", metadata, autoload_with=bind)

    bind.execute(
        factor_versions.insert(),
        [
            {
                "id": factor_id,
                "name": recipe["name"],
                "family": recipe["family"],
                "source_dependencies_json": recipe["source_dependencies"],
                "expression_json": recipe["expression"],
                "observation_policy_json": recipe["observation_policy"],
                "expected_direction": recipe["expected_direction"],
                "primary_horizon": recipe["primary_horizon"],
                "code_checksum": PRICE_STRATEGY_CODE_CHECKSUM,
                "parent_factor_version_id": None,
                "created_by_run_id": None,
                "created_at": SEEDED_AT,
            }
            for factor_id, recipe in (
                (MOMENTUM_FACTOR_ID, MOMENTUM_RECIPE),
                (RISK_FACTOR_ID, RISK_RECIPE),
            )
        ],
    )
    bind.execute(
        strategy_versions.insert(),
        {
            "id": BASELINE_ID,
            "parent_version_id": None,
            "target_size": 20,
            "rebalance_rule": "monthly",
            "hard_risk_policy_id": "northstar-hard-risk-v1",
            "created_by_run_id": None,
            "content_checksum": BASELINE_CONTENT_CHECKSUM,
            "created_at": SEEDED_AT,
        },
    )
    bind.execute(
        strategy_factors.insert(),
        [
            {
                "strategy_version_id": BASELINE_ID,
                "factor_version_id": MOMENTUM_FACTOR_ID,
                "weight": 0.65,
                "direction": 1,
                "transform_json": {"operator": "identity"},
                "missing_policy_json": {"missing": None},
            },
            {
                "strategy_version_id": BASELINE_ID,
                "factor_version_id": RISK_FACTOR_ID,
                "weight": 0.35,
                "direction": 1,
                "transform_json": {"operator": "identity"},
                "missing_policy_json": {"missing": None},
            },
        ],
    )
    bind.execute(
        strategy_events.insert(),
        [
            {
                "id": CREATED_EVENT_ID,
                "strategy_version_id": BASELINE_ID,
                "mode": "live",
                "event_type": "created",
                "actor_type": "system",
                "actor_id": None,
                "payload_json": {},
                "idempotency_key": "bootstrap-price-baseline-v2-created",
                "created_at": SEEDED_AT,
            },
            {
                "id": ACTIVATED_EVENT_ID,
                "strategy_version_id": BASELINE_ID,
                "mode": "live",
                "event_type": "activated",
                "actor_type": "system",
                "actor_id": None,
                "payload_json": {
                    "activation_id": BOOTSTRAP_ACTIVATION_ID,
                    "effective_snapshot_id": None,
                    "effective_signal_batch_id": None,
                },
                "idempotency_key": "bootstrap-price-baseline-v2-activated",
                "created_at": ACTIVATED_AT,
            },
        ],
    )
    bind.execute(
        activations.insert(),
        {
            "id": BOOTSTRAP_ACTIVATION_ID,
            "mode": "live",
            "strategy_version_id": BASELINE_ID,
            "replaced_strategy_version_id": None,
            "request_event_id": None,
            "approved_by": "system",
            "approved_at": ACTIVATED_AT,
            "evidence_checksum": BASELINE_CONTENT_CHECKSUM,
            "effective_snapshot_id": None,
            "effective_signal_batch_id": None,
            "rollback_of_activation_id": None,
            "state": "activated",
            "warnings_json": [],
            "note": "Bootstrap the validated price-baseline-v2 strategy.",
            "idempotency_key": "bootstrap-price-baseline-v2-activation",
            "safe_error_json": sa.null(),
            "created_at": SEEDED_AT,
            "activated_at": ACTIVATED_AT,
        },
    )
    bind.execute(
        active_strategy.insert(),
        {
            "mode": "live",
            "strategy_version_id": BASELINE_ID,
            "activation_event_id": ACTIVATED_EVENT_ID,
            "lock_version": 1,
            "updated_at": ACTIVATED_AT,
        },
    )


def bootstrap_factor_research_schema_v0011(
    bind: sa.Connection,
    *,
    allow_unseeded: bool,
) -> None:
    state = factor_research_schema_state(bind)
    if state == "canonical":
        return
    if state != "unseeded" or not allow_unseeded:
        raise _raise_unsupported("unseeded schema is not allowed")
    _assert_no_foreign_key_violations(bind, phase="before seed")
    _seed_baseline(bind)
    for statements in TRIGGER_SQL.values():
        for statement in statements:
            bind.exec_driver_sql(statement)
    _assert_no_foreign_key_violations(bind, phase="after seed")
    if factor_research_schema_state(bind) != "canonical":
        raise _raise_unsupported("bootstrap verification failed")

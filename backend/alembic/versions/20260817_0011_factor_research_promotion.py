"""Persist immutable factor research and formal strategy versions.

Revision ID: 20260817_0011
Revises: 20260814_0010
"""

from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.schema import CreateIndex, CreateTable

from alembic import op
from us_stock_quant.domain.research_protocol import (
    FactorRecipe,
    StrategyFactor,
    StrategyRecipe,
    canonical_factor_id,
    canonical_strategy_content_checksum,
)
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.database import install_immutable_triggers
from us_stock_quant.infrastructure.orm import Base

revision = "20260817_0011"
down_revision = "20260814_0010"
branch_labels = None
depends_on = None

_NEW_TABLES = {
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
_VERSION_LINK_TABLES = ("backtests", "screenings", "signal_batches")
_APPEND_ONLY_TABLES = (
    "factor_versions",
    "factor_evaluations",
    "strategy_versions",
    "strategy_version_factors",
    "backtest_scenarios",
    "backtest_rejections",
    "strategy_version_events",
    "strategy_activations",
    "today_decisions",
)
_BASELINE_ID = "strategy-price-baseline-v2"
_CREATED_EVENT_ID = "event-price-baseline-v2-created"
_ACTIVATED_EVENT_ID = "event-price-baseline-v2-activated"
_BOOTSTRAP_ACTIVATION_ID = "activation-price-baseline-v2-bootstrap"
_SEEDED_AT = datetime(2026, 8, 17, tzinfo=UTC)
_ACTIVATED_AT = datetime(2026, 8, 17, 0, 0, 1, tzinfo=UTC)
_OBSERVATION_POLICY = {"as_of": "session_close", "lag_sessions": 1, "missing": None}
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
)


def _factor_recipes() -> tuple[FactorRecipe, FactorRecipe]:
    momentum = FactorRecipe.from_json(
        {
            "name": "Price momentum",
            "family": "momentum",
            "source_dependencies": ["price_volume"],
            "expression": {
                "operator": "weighted_sum",
                "terms": [
                    {
                        "weight": 0.6,
                        "input": {"operator": "column", "name": "momentum_12_1"},
                    },
                    {
                        "weight": 0.4,
                        "input": {"operator": "column", "name": "momentum_6_1"},
                    },
                ],
            },
            "observation_policy": _OBSERVATION_POLICY,
            "expected_direction": 1,
            "primary_horizon": 20,
            "parent_factor_version_id": None,
        }
    )
    risk = FactorRecipe.from_json(
        {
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
                        "input": {
                            "operator": "column",
                            "name": "max_drawdown_252d_score",
                        },
                    },
                    {
                        "weight": 0.25,
                        "input": {"operator": "column", "name": "beta_252d_score"},
                    },
                ],
            },
            "observation_policy": _OBSERVATION_POLICY,
            "expected_direction": 1,
            "primary_horizon": 20,
            "parent_factor_version_id": None,
        }
    )
    return momentum, risk


def _normalize_sql(value: str) -> str:
    return " ".join(value.split()).lower()


def _schema_state(bind: sa.Connection) -> str:
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())
    table_collisions = sorted(_NEW_TABLES.intersection(existing_tables))
    column_collisions = sorted(
        table
        for table in _VERSION_LINK_TABLES
        if "strategy_version_id" in {column["name"] for column in inspector.get_columns(table)}
    )
    if not table_collisions and not column_collisions:
        return "clean"
    if set(table_collisions) == _NEW_TABLES and set(column_collisions) == set(_VERSION_LINK_TABLES):
        for table_name in _NEW_TABLES:
            expected_table = Base.metadata.tables[table_name]
            actual_table_sql = bind.execute(
                sa.text("SELECT sql FROM sqlite_master WHERE type='table' AND name=:name"),
                {"name": table_name},
            ).scalar_one()
            expected_table_sql = str(CreateTable(expected_table).compile(dialect=bind.dialect))
            if _normalize_sql(actual_table_sql) != _normalize_sql(expected_table_sql):
                break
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
                break
            if bind.execute(
                sa.text(
                    "SELECT COUNT(*) FROM sqlite_master WHERE type='trigger' AND tbl_name=:name"
                ),
                {"name": table_name},
            ).scalar_one():
                break
            if bind.exec_driver_sql(f'SELECT 1 FROM "{table_name}" LIMIT 1').first() is not None:
                break
        else:
            for table_name in _VERSION_LINK_TABLES:
                column = next(
                    column
                    for column in inspector.get_columns(table_name)
                    if column["name"] == "strategy_version_id"
                )
                matching_foreign_keys = [
                    foreign_key
                    for foreign_key in inspector.get_foreign_keys(table_name)
                    if foreign_key["constrained_columns"] == ["strategy_version_id"]
                ]
                if (
                    column["nullable"] is not True
                    or column["default"] is not None
                    or len(matching_foreign_keys) != 1
                    or matching_foreign_keys[0]["referred_table"] != "strategy_versions"
                    or matching_foreign_keys[0]["referred_columns"] != ["id"]
                    or matching_foreign_keys[0]["options"].get("ondelete") != "RESTRICT"
                ):
                    break
            else:
                return "precreated"
    if table_collisions or column_collisions:
        details = ", ".join([*table_collisions, *column_collisions])
        raise RuntimeError(f"unsupported pre-existing factor research schema: {details}")
    raise AssertionError("unreachable schema state")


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


def _install_append_only_triggers(bind: sa.Connection) -> None:
    for table in _APPEND_ONLY_TABLES:
        for operation in ("UPDATE", "DELETE"):
            bind.exec_driver_sql(
                f"""
                CREATE TRIGGER trg_{table}_{operation.lower()}_immutable
                BEFORE {operation} ON {table}
                BEGIN
                    SELECT RAISE(ABORT, '{table} is immutable');
                END
                """
            )


def _seed_baseline(bind: sa.Connection) -> None:
    metadata = sa.MetaData()
    factor_versions = sa.Table("factor_versions", metadata, autoload_with=bind)
    strategy_versions = sa.Table("strategy_versions", metadata, autoload_with=bind)
    strategy_factors = sa.Table("strategy_version_factors", metadata, autoload_with=bind)
    strategy_events = sa.Table("strategy_version_events", metadata, autoload_with=bind)
    activations = sa.Table("strategy_activations", metadata, autoload_with=bind)
    active_strategy = sa.Table("active_strategy", metadata, autoload_with=bind)

    momentum, risk = _factor_recipes()
    factor_rows = []
    for recipe in (momentum, risk):
        payload = recipe.to_json()
        factor_rows.append(
            {
                "id": canonical_factor_id(recipe),
                "name": recipe.name,
                "family": recipe.family,
                "source_dependencies_json": payload["source_dependencies"],
                "expression_json": payload["expression"],
                "observation_policy_json": payload["observation_policy"],
                "expected_direction": recipe.expected_direction,
                "primary_horizon": recipe.primary_horizon,
                "code_checksum": canonical_checksum(
                    {
                        "implementation": "score_price_strategy",
                        "component": recipe.family,
                        "strategy": "price-baseline-v2",
                    }
                ),
                "parent_factor_version_id": None,
                "created_by_run_id": None,
                "created_at": _SEEDED_AT,
            }
        )
    bind.execute(factor_versions.insert(), factor_rows)

    factor_weights = {
        canonical_factor_id(momentum): 0.65,
        canonical_factor_id(risk): 0.35,
    }
    recipe = StrategyRecipe.create(
        factors=tuple(
            StrategyFactor(factor_id, weight, 1) for factor_id, weight in factor_weights.items()
        ),
        target_size=20,
        rebalance_rule="monthly",
        hard_risk_policy_id="northstar-hard-risk-v1",
    )
    content_checksum = canonical_strategy_content_checksum(recipe)
    bind.execute(
        strategy_versions.insert(),
        {
            "id": _BASELINE_ID,
            "parent_version_id": None,
            "target_size": recipe.target_size,
            "rebalance_rule": recipe.rebalance_rule,
            "hard_risk_policy_id": recipe.hard_risk_policy_id,
            "created_by_run_id": None,
            "content_checksum": content_checksum,
            "created_at": _SEEDED_AT,
        },
    )
    bind.execute(
        strategy_factors.insert(),
        [
            {
                "strategy_version_id": _BASELINE_ID,
                "factor_version_id": factor.factor_version_id,
                "weight": factor.weight,
                "direction": factor.direction,
                "transform_json": {"operator": "identity"},
                "missing_policy_json": {"missing": None},
            }
            for factor in recipe.factors
        ],
    )
    bind.execute(
        strategy_events.insert(),
        [
            {
                "id": _CREATED_EVENT_ID,
                "strategy_version_id": _BASELINE_ID,
                "mode": "live",
                "event_type": "created",
                "actor_type": "system",
                "actor_id": None,
                "payload_json": {"bootstrap": True},
                "idempotency_key": "bootstrap-price-baseline-v2-created",
                "created_at": _SEEDED_AT,
            },
            {
                "id": _ACTIVATED_EVENT_ID,
                "strategy_version_id": _BASELINE_ID,
                "mode": "live",
                "event_type": "activated",
                "actor_type": "system",
                "actor_id": None,
                "payload_json": {"activation_id": _BOOTSTRAP_ACTIVATION_ID},
                "idempotency_key": "bootstrap-price-baseline-v2-activated",
                "created_at": _ACTIVATED_AT,
            },
        ],
    )
    bind.execute(
        activations.insert(),
        {
            "id": _BOOTSTRAP_ACTIVATION_ID,
            "mode": "live",
            "strategy_version_id": _BASELINE_ID,
            "replaced_strategy_version_id": None,
            "request_event_id": None,
            "approved_by": "system",
            "approved_at": _ACTIVATED_AT,
            "evidence_checksum": content_checksum,
            "effective_snapshot_id": None,
            "effective_signal_batch_id": None,
            "rollback_of_activation_id": None,
            "state": "activated",
            "warnings_json": [],
            "note": "Bootstrap the validated price-baseline-v2 strategy.",
            "idempotency_key": "bootstrap-price-baseline-v2-activation",
            "safe_error_json": None,
            "created_at": _SEEDED_AT,
            "activated_at": _ACTIVATED_AT,
        },
    )
    bind.execute(
        active_strategy.insert(),
        {
            "mode": "live",
            "strategy_version_id": _BASELINE_ID,
            "activation_event_id": _ACTIVATED_EVENT_ID,
            "lock_version": 1,
            "updated_at": _ACTIVATED_AT,
        },
    )


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "sqlite":
        raise RuntimeError("factor research persistence requires SQLite")
    schema_state = _schema_state(bind)
    if schema_state == "precreated":
        _seed_baseline(bind)
        _install_append_only_triggers(bind)
        return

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
    for table in _VERSION_LINK_TABLES:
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
        sa.Column("safe_error_json", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("mode = 'live'", name="ck_strategy_activation_live"),
        sa.CheckConstraint(
            "state IN ('pending', 'activated', 'failed', 'cancelled', 'superseded')",
            name="ck_strategy_activation_state",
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
    _seed_baseline(bind)
    _install_append_only_triggers(bind)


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
        op.drop_table("backtest_scenarios")
        op.drop_table("strategy_version_factors")
        op.drop_table("factor_evaluations")
        for table in _VERSION_LINK_TABLES:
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

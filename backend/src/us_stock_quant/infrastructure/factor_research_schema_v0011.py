from __future__ import annotations

import json
from datetime import UTC, datetime

import sqlalchemy as sa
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
PRICE_STRATEGY_CODE_CHECKSUM = "2f5376c86ac42c9d640bc746b7b5c705e92ed8a49c557ed124c7d20855fa2eb0"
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

_IMMUTABLE_ACTIVATION_COLUMNS = (
    "id",
    "mode",
    "strategy_version_id",
    "replaced_strategy_version_id",
    "request_event_id",
    "approved_by",
    "approved_at",
    "evidence_checksum",
    "effective_snapshot_id",
    "effective_signal_batch_id",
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
                    AND NEW.safe_error_json IS OLD.safe_error_json)
                OR (NEW.state = 'failed'
                    AND OLD.safe_error_json IS NULL AND NEW.safe_error_json IS NOT NULL
                    AND NEW.activated_at IS OLD.activated_at)
                OR (NEW.state IN ('cancelled', 'superseded')
                    AND NEW.activated_at IS OLD.activated_at
                    AND NEW.safe_error_json IS OLD.safe_error_json)
            )
        )
        BEGIN
            SELECT RAISE(ABORT, 'invalid strategy activation transition');
        END
    """


def _activation_consistency_trigger_sql(operation: str) -> str:
    return f"""
        CREATE TRIGGER trg_strategy_activations_{operation.lower()}_consistency
        BEFORE {operation} ON strategy_activations
        WHEN (
            NEW.request_event_id IS NOT NULL
            AND NOT EXISTS (
                SELECT 1 FROM strategy_version_events AS event
                WHERE event.id = NEW.request_event_id
                  AND event.strategy_version_id = NEW.strategy_version_id
                  AND event.event_type = 'activation_requested'
            )
        ) OR (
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
            )
        )
        BEGIN
            SELECT RAISE(ABORT, 'activation request event or live strategy link mismatch');
        END
    """


def _active_strategy_consistency_trigger_sql(operation: str) -> str:
    return f"""
        CREATE TRIGGER trg_active_strategy_{operation.lower()}_consistency
        BEFORE {operation} ON active_strategy
        WHEN NOT EXISTS (
            SELECT 1 FROM strategy_version_events AS event
            WHERE event.id = NEW.activation_event_id
              AND event.strategy_version_id = NEW.strategy_version_id
              AND event.event_type IN ('activated', 'reactivated')
        )
        BEGIN
            SELECT RAISE(ABORT, 'active strategy requires a matching activation event');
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
        )
        BEGIN
            SELECT RAISE(ABORT, 'backtest strategy does not match scenario strategy');
        END
    """


def _today_decision_consistency_trigger_sql() -> str:
    return """
        CREATE TRIGGER trg_today_decisions_insert_consistency
        BEFORE INSERT ON today_decisions
        WHEN NOT EXISTS (
            SELECT 1 FROM data_snapshots AS snapshot
            WHERE snapshot.id = NEW.snapshot_id AND snapshot.mode = 'live'
        )
        BEGIN
            SELECT RAISE(ABORT, 'today decision requires a live snapshot');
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
        _activation_consistency_trigger_sql("INSERT"),
        _activation_consistency_trigger_sql("UPDATE"),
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
    return result


TRIGGER_SQL = _trigger_sql()


def _raise_unsupported(reason: str) -> RuntimeError:
    return RuntimeError(f"unsupported factor research schema: {reason}")


def _assert_no_foreign_key_violations(bind: sa.Connection, *, phase: str) -> None:
    violations = bind.exec_driver_sql("PRAGMA foreign_key_check").all()
    if violations:
        raise _raise_unsupported(f"foreign key violations {phase}")


def _structure_state(bind: sa.Connection, metadata: sa.MetaData) -> str:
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
        expected_table = metadata.tables[table_name]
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
    return {
        table: {
            _normalize_sql(sql or "")
            for (sql,) in bind.execute(
                sa.text(
                    "SELECT sql FROM sqlite_master WHERE type='trigger' "
                    "AND tbl_name=:table ORDER BY name"
                ),
                {"table": table},
            ).tuples()
        }
        for table in FACTOR_RESEARCH_TABLES
    }


def _expected_trigger_sql() -> dict[str, set[str]]:
    return {
        table: {_normalize_sql(sql) for sql in TRIGGER_SQL.get(table, ())}
        for table in FACTOR_RESEARCH_TABLES
    }


def _new_tables_are_empty(bind: sa.Connection) -> bool:
    return all(
        bind.exec_driver_sql(f'SELECT 1 FROM "{table}" LIMIT 1').first() is None
        for table in FACTOR_RESEARCH_TABLES
    )


def _baseline_is_canonical(bind: sa.Connection) -> bool:
    factor_rows = (
        bind.execute(
            sa.text(
                "SELECT id,name,family,source_dependencies_json,expression_json,"
                "observation_policy_json,expected_direction,primary_horizon,code_checksum,"
                "parent_factor_version_id,created_by_run_id FROM factor_versions "
                "WHERE id IN (:momentum,:risk) ORDER BY id"
            ),
            {"momentum": MOMENTUM_FACTOR_ID, "risk": RISK_FACTOR_ID},
        )
        .mappings()
        .all()
    )
    if len(factor_rows) != 2:
        return False
    expected_recipes = {MOMENTUM_FACTOR_ID: MOMENTUM_RECIPE, RISK_FACTOR_ID: RISK_RECIPE}
    for row in factor_rows:
        recipe = expected_recipes[row["id"]]
        if (
            row["name"] != recipe["name"]
            or row["family"] != recipe["family"]
            or json.loads(row["source_dependencies_json"]) != recipe["source_dependencies"]
            or json.loads(row["expression_json"]) != recipe["expression"]
            or json.loads(row["observation_policy_json"]) != recipe["observation_policy"]
            or row["expected_direction"] != recipe["expected_direction"]
            or row["primary_horizon"] != recipe["primary_horizon"]
            or row["code_checksum"] != PRICE_STRATEGY_CODE_CHECKSUM
            or row["parent_factor_version_id"] is not None
            or row["created_by_run_id"] is not None
        ):
            return False
    strategy = (
        bind.execute(
            sa.text(
                "SELECT target_size,rebalance_rule,hard_risk_policy_id,content_checksum,"
                "parent_version_id,created_by_run_id FROM strategy_versions WHERE id=:id"
            ),
            {"id": BASELINE_ID},
        )
        .mappings()
        .one_or_none()
    )
    if strategy is None or dict(strategy) != {
        "target_size": 20,
        "rebalance_rule": "monthly",
        "hard_risk_policy_id": "northstar-hard-risk-v1",
        "content_checksum": BASELINE_CONTENT_CHECKSUM,
        "parent_version_id": None,
        "created_by_run_id": None,
    }:
        return False
    links = (
        bind.execute(
            sa.text(
                "SELECT factor_version_id,weight,direction,transform_json,missing_policy_json "
                "FROM strategy_version_factors WHERE strategy_version_id=:id "
                "ORDER BY factor_version_id"
            ),
            {"id": BASELINE_ID},
        )
        .mappings()
        .all()
    )
    if [
        (
            row["factor_version_id"],
            row["weight"],
            row["direction"],
            json.loads(row["transform_json"]),
            json.loads(row["missing_policy_json"]),
        )
        for row in links
    ] != [
        (RISK_FACTOR_ID, 0.35, 1, {"operator": "identity"}, {"missing": None}),
        (MOMENTUM_FACTOR_ID, 0.65, 1, {"operator": "identity"}, {"missing": None}),
    ]:
        return False
    events = (
        bind.execute(
            sa.text(
                "SELECT id,event_type,strategy_version_id FROM strategy_version_events "
                "WHERE id IN (:created,:activated) ORDER BY id"
            ),
            {"created": CREATED_EVENT_ID, "activated": ACTIVATED_EVENT_ID},
        )
        .tuples()
        .all()
    )
    if set(events) != {
        (CREATED_EVENT_ID, "created", BASELINE_ID),
        (ACTIVATED_EVENT_ID, "activated", BASELINE_ID),
    }:
        return False
    activation = (
        bind.execute(
            sa.text(
                "SELECT state,strategy_version_id,activated_at,safe_error_json "
                "FROM strategy_activations WHERE id=:id"
            ),
            {"id": BOOTSTRAP_ACTIVATION_ID},
        )
        .mappings()
        .one_or_none()
    )
    if (
        activation is None
        or activation["state"] != "activated"
        or activation["strategy_version_id"] != BASELINE_ID
        or activation["activated_at"] is None
        or activation["safe_error_json"] is not None
    ):
        return False
    pointer_count = bind.execute(
        sa.text(
            "SELECT COUNT(*) FROM active_strategy AS active "
            "JOIN strategy_version_events AS event ON event.id=active.activation_event_id "
            "WHERE active.mode='live' AND event.strategy_version_id=active.strategy_version_id "
            "AND event.event_type IN ('activated','reactivated') AND active.lock_version >= 1"
        )
    ).scalar_one()
    return pointer_count == 1


def factor_research_schema_state(bind: sa.Connection, metadata: sa.MetaData) -> str:
    structure = _structure_state(bind, metadata)
    if structure == "absent":
        return "absent"
    _assert_no_foreign_key_violations(bind, phase="before bootstrap")
    actual_triggers = _actual_trigger_sql(bind)
    expected_triggers = _expected_trigger_sql()
    if all(not triggers for triggers in actual_triggers.values()) and _new_tables_are_empty(bind):
        return "unseeded"
    if actual_triggers == expected_triggers and _baseline_is_canonical(bind):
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
                "payload_json": {"bootstrap": True},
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
                "payload_json": {"activation_id": BOOTSTRAP_ACTIVATION_ID},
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
    metadata: sa.MetaData,
    *,
    allow_unseeded: bool,
) -> None:
    state = factor_research_schema_state(bind, metadata)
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
    if factor_research_schema_state(bind, metadata) != "canonical":
        raise _raise_unsupported("bootstrap verification failed")

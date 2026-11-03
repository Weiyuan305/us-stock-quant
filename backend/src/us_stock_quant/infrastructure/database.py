from __future__ import annotations

from pathlib import Path

from sqlalchemy import Connection, Engine, create_engine, event, inspect, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.schema import CreateIndex, CreateTable

from us_stock_quant.infrastructure.capital_readiness_schema_v0015 import (
    assert_capital_readiness_schema_v0015,
)
from us_stock_quant.infrastructure.data_authority_schema_v0022 import (
    assert_data_authority_schema_v0022,
    upgrade_legacy_data_authority_source_identity,
)
from us_stock_quant.infrastructure.data_bootstrap_schema_v0023 import (
    assert_data_bootstrap_schema_v0023,
)
from us_stock_quant.infrastructure.factor_discovery_schema_v0030 import (
    assert_factor_discovery_schema_v0030,
    install_factor_discovery_triggers_v0030,
)
from us_stock_quant.infrastructure.factor_lifecycle_schema_v0028 import (
    assert_factor_lifecycle_schema_v0028,
    install_factor_lifecycle_triggers_v0028,
)
from us_stock_quant.infrastructure.factor_research_runtime_schema_v0013 import (
    RUNTIME_AUTHORITY_TABLES,
    assert_current_factor_research_runtime_schema_v0013,
)
from us_stock_quant.infrastructure.factor_research_schema_v0011 import (
    assert_current_factor_research_orm_parity,
    bootstrap_factor_research_schema_v0011,
    factor_research_schema_state,
    prepare_absent_factor_research_schema_v0011,
)
from us_stock_quant.infrastructure.orm import Base
from us_stock_quant.infrastructure.personal_account_schema import (
    assert_personal_account_schema,
    install_personal_account_triggers,
)
from us_stock_quant.infrastructure.personal_runtime_schema_v0017 import (
    assert_personal_runtime_schema_v0017,
    install_personal_runtime_triggers_v0017,
)
from us_stock_quant.infrastructure.strategy_backtest_schema_v0014 import (
    TABLES as STRATEGY_BACKTEST_TABLES_V0014,
)
from us_stock_quant.infrastructure.strategy_backtest_schema_v0014 import (
    assert_strategy_backtest_schema_v0014,
    strategy_backtest_trigger_sql,
)
from us_stock_quant.infrastructure.today_decision_schema_v0016 import (
    assert_today_decision_orm_parity_v0016,
    assert_today_decision_schema_v0016,
    upgrade_today_decision_schema_v0016,
)

_EMPTY_LEGACY_RUNTIME_TABLES = frozenset(RUNTIME_AUTHORITY_TABLES) - {
    "autoquant_workspace_publications"
}
_EMPTY_LEGACY_RUNTIME_COLUMNS = {
    table: frozenset(column.name for column in Base.metadata.tables[table].columns)
    for table in _EMPTY_LEGACY_RUNTIME_TABLES
}
_EMPTY_LEGACY_RUNTIME_COLUMNS["autoquant_continuations"] -= {"staging_relative"}
_EMPTY_LEGACY_QUANT_RUN_COLUMNS = frozenset(
    {
        "id",
        "mode",
        "question",
        "max_rounds",
        "include_trading_reports",
        "state",
        "current_node",
        "completed_rounds",
        "context_id",
        "campaign_id",
        "stop_reason",
        "error_json",
        "report_json",
        "created_at",
        "updated_at",
    }
)
_EMPTY_LEGACY_RUN_COLUMNS = frozenset(
    {
        "id",
        "kind",
        "state",
        "progress",
        "result_id",
        "error_json",
        "created_at",
        "updated_at",
    }
)
_EMPTY_LEGACY_DROP_ORDER = (
    "factor_candidate_lock_completions",
    "factor_candidate_locks",
    "factor_development_evaluations",
    "autoquant_continuation_sessions",
    "autoquant_continuations",
    "agent_trial_attempt_completions",
    "agent_trial_proposals",
    "agent_trial_attempts",
    "factor_judge_attempt_failures",
)

IMMUTABLE_TABLES = (
    "experiments",
    "research_notes",
    "signal_batches",
    "signals",
    "signal_outcomes",
    "strategy_evidence",
    "news_universe_snapshots",
    "news_universe_symbols",
    "news_source_items",
    "news_quarantine_items",
    "news_events",
    "news_event_sources",
    "news_event_symbols",
    "news_ai_analyses",
    "news_event_reviews",
    "news_provider_run_items",
    "holding_bars",
    "holding_fundamentals",
    "holding_factor_snapshots",
    "research_context_snapshots",
    "quant_research_timeline",
    "factor_judge_attempts",
    "factor_judge_attempt_completions",
    "factor_judge_attempt_failures",
    "agent_trial_attempts",
    "agent_trial_proposals",
    "agent_trial_attempt_completions",
    "autoquant_continuations",
    "autoquant_continuation_sessions",
    "autoquant_workspace_publications",
    "factor_development_evaluations",
    "factor_candidate_locks",
    "factor_candidate_lock_completions",
    "strategy_backtest_trials",
    "strategy_backtest_trial_completions",
    "backtest_scenario_partitions",
    "qlib_validation_runs",
    "data_license_attestations",
    "execution_observations",
    "capital_readiness_assessments",
    "data_usage_authorities",
    "data_authority_manifests",
    "data_authority_sources",
    "data_source_receipts",
    "data_credit_usage",
    "factor_discovery_batches",
    "factor_discovery_candidates",
    "factor_discovery_events",
)

_ACTIVE_RUN_INSERT_TRIGGERS = {
    "trg_factor_judge_attempts_require_running": (
        "factor_judge_attempts",
        "NOT EXISTS (SELECT 1 FROM research_context_snapshots c "
        "JOIN quant_research_runs r ON r.id = c.run_id "
        "WHERE c.id = NEW.context_snapshot_id AND r.state = 'running')",
    ),
    "trg_factor_evaluations_require_running": (
        "factor_evaluations",
        "NOT EXISTS (SELECT 1 FROM research_context_snapshots c "
        "JOIN quant_research_runs r ON r.id = c.run_id "
        "WHERE c.id = NEW.context_snapshot_id AND r.state = 'running') "
        "OR EXISTS (SELECT 1 FROM factor_judge_attempt_failures f "
        "WHERE f.attempt_id = NEW.id)",
    ),
    "trg_factor_judge_completions_require_running": (
        "factor_judge_attempt_completions",
        "NOT EXISTS (SELECT 1 FROM factor_judge_attempts a "
        "JOIN research_context_snapshots c ON c.id = a.context_snapshot_id "
        "JOIN quant_research_runs r ON r.id = c.run_id "
        "WHERE a.id = NEW.attempt_id AND r.state = 'running') "
        "OR EXISTS (SELECT 1 FROM factor_judge_attempt_failures f "
        "WHERE f.attempt_id = NEW.attempt_id)",
    ),
    "trg_factor_judge_failures_require_open": (
        "factor_judge_attempt_failures",
        "EXISTS (SELECT 1 FROM factor_judge_attempt_completions c "
        "WHERE c.attempt_id = NEW.attempt_id)",
    ),
    "trg_factor_candidate_locks_require_running": (
        "factor_candidate_locks",
        "NOT EXISTS (SELECT 1 FROM quant_research_runs r "
        "WHERE r.id = NEW.run_id AND r.state = 'running')",
    ),
    "trg_autoquant_workspace_publications_require_running": (
        "autoquant_workspace_publications",
        "NOT EXISTS (SELECT 1 FROM autoquant_continuations c "
        "JOIN quant_research_runs r ON r.id = c.run_id "
        "WHERE c.id = NEW.continuation_id AND r.state = 'running')",
    ),
    "trg_factor_candidate_completions_require_running": (
        "factor_candidate_lock_completions",
        "NOT EXISTS (SELECT 1 FROM factor_candidate_locks l "
        "JOIN quant_research_runs r ON r.id = l.run_id "
        "WHERE l.id = NEW.lock_id AND r.state = 'running')",
    ),
    "trg_strategy_versions_require_running_creator": (
        "strategy_versions",
        "NEW.created_by_run_id IS NOT NULL AND NOT EXISTS "
        "(SELECT 1 FROM quant_research_runs r "
        "WHERE r.id = NEW.created_by_run_id AND r.state = 'running')",
    ),
}

_NEWS_UNIVERSE_TABLE = "news_universe_snapshots"
_NEWS_UNIVERSE_COMPAT_TABLE = "_news_universe_snapshots_compat"
_NEWS_UNIVERSE_COLUMNS = (
    (0, "id", "VARCHAR(64)", 1, None, 1, 0),
    (1, "screening_id", "VARCHAR(64)", 0, None, 0, 0),
    (2, "market_snapshot_id", "VARCHAR(64)", 0, None, 0, 0),
    (3, "mode", "VARCHAR(8)", 1, None, 0, 0),
    (4, "source_state", "VARCHAR(16)", 1, None, 0, 0),
    (5, "symbol_count", "INTEGER", 1, None, 0, 0),
    (6, "created_at", "DATETIME", 1, None, 0, 0),
)
_NEWS_UNIVERSE_COMMON_CHECKS = {
    "ck_news_universe_mode": "mode IN ('demo', 'live')",
    "ck_news_universe_symbol_count": "symbol_count >= 0",
}
_NEWS_UNIVERSE_CURRENT_STATE_CHECK = "source_state IN ('latest_screening', 'previous_success')"
_NEWS_UNIVERSE_LEGACY_STATE_CHECK = "source_state IN ('fresh', 'stale', 'blocked', 'partial')"
_NEWS_UNIVERSE_LEGACY_STATE_MAP = {
    "fresh": "latest_screening",
    "stale": "previous_success",
    "blocked": "previous_success",
    "partial": "previous_success",
}
_NEWS_UNIVERSE_CURRENT_TABLE_SQL = f"""
CREATE TABLE {_NEWS_UNIVERSE_COMPAT_TABLE} (
    id VARCHAR(64) NOT NULL,
    screening_id VARCHAR(64),
    market_snapshot_id VARCHAR(64),
    mode VARCHAR(8) NOT NULL,
    source_state VARCHAR(16) NOT NULL,
    symbol_count INTEGER NOT NULL,
    created_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT ck_news_universe_mode CHECK (mode IN ('demo', 'live')),
    CONSTRAINT ck_news_universe_source_state
        CHECK (source_state IN ('latest_screening', 'previous_success')),
    CONSTRAINT ck_news_universe_symbol_count CHECK (symbol_count >= 0),
    FOREIGN KEY(screening_id) REFERENCES screenings (id) ON DELETE RESTRICT,
    FOREIGN KEY(market_snapshot_id) REFERENCES data_snapshots (id) ON DELETE RESTRICT
)
"""


def _normalize_schema_sql(value: str) -> str:
    return " ".join(value.split()).lower()


def _table_ddl_body(value: str) -> str:
    normalized = _normalize_schema_sql(value)
    body_start = normalized.find("(")
    body_end = normalized.rfind(")")
    if body_start < 0 or body_end <= body_start or normalized[body_end + 1 :].strip():
        raise _unsupported_news_universe_schema("table DDL does not match")
    return normalized[body_start + 1 : body_end].strip()


def _immutable_trigger_sql(table: str, operation: str) -> str:
    trigger = f"trg_{table}_{operation.lower()}_immutable"
    return f"""
        CREATE TRIGGER IF NOT EXISTS {trigger}
        BEFORE {operation} ON {table}
        BEGIN
            SELECT RAISE(ABORT, '{table} is immutable');
        END
    """


def _create_table_immutable_triggers(connection: Connection, table: str) -> None:
    for operation in ("UPDATE", "DELETE"):
        connection.execute(text(_immutable_trigger_sql(table, operation)))


def _create_immutable_triggers(
    connection: Connection, *, include_strategy_backtests: bool = False
) -> None:
    existing_tables = set(inspect(connection).get_table_names())
    for table in IMMUTABLE_TABLES:
        if table in existing_tables:
            _create_table_immutable_triggers(connection, table)
    revision = (
        connection.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one_or_none()
        if "alembic_version" in existing_tables
        else None
    )
    if STRATEGY_BACKTEST_TABLES_V0014 <= existing_tables and (
        include_strategy_backtests or revision == "20260819_0014"
    ):
        for sql in strategy_backtest_trigger_sql().values():
            connection.execute(text(sql))


def _create_active_run_insert_triggers(connection: Connection) -> None:
    existing_tables = set(inspect(connection).get_table_names())
    for name, (table, predicate) in _ACTIVE_RUN_INSERT_TRIGGERS.items():
        if table not in existing_tables:
            continue
        connection.execute(
            text(
                f"""
                CREATE TRIGGER IF NOT EXISTS {name}
                BEFORE INSERT ON {table}
                WHEN {predicate}
                BEGIN
                    SELECT RAISE(ABORT, 'research run is not active');
                END
                """
            )
        )


def _is_empty_legacy_runtime_bootstrap(
    connection: Connection,
    existing_tables: set[str],
) -> bool:
    runtime_tables = set(RUNTIME_AUTHORITY_TABLES).intersection(existing_tables)
    if runtime_tables != set(_EMPTY_LEGACY_RUNTIME_TABLES):
        return False
    inspector = inspect(connection)
    for table, expected in _EMPTY_LEGACY_RUNTIME_COLUMNS.items():
        actual = frozenset(column["name"] for column in inspector.get_columns(table))
        if actual != expected:
            return False
        if connection.exec_driver_sql(f'SELECT COUNT(*) FROM "{table}"').scalar_one() != 0:
            return False
    if (
        frozenset(column["name"] for column in inspector.get_columns("quant_research_runs"))
        != _EMPTY_LEGACY_QUANT_RUN_COLUMNS
        or frozenset(column["name"] for column in inspector.get_columns("runs"))
        != _EMPTY_LEGACY_RUN_COLUMNS
    ):
        return False
    failure_sql = _normalize_schema_sql(
        connection.exec_driver_sql(
            "SELECT sql FROM sqlite_master WHERE type='table' "
            "AND name='factor_judge_attempt_failures'"
        ).scalar_one()
    )
    continuation_sql = _normalize_schema_sql(
        connection.exec_driver_sql(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='autoquant_continuations'"
        ).scalar_one()
    )
    return (
        "terminal_state = 'cancelled'" in failure_sql
        and "safe_error_code = 'run_cancelled'" in failure_sql
        and "staging_relative" not in continuation_sql
    )


def _has_legacy_run_schema(connection: Connection) -> bool:
    inspector = inspect(connection)
    tables = set(inspector.get_table_names())
    if not {"quant_research_runs", "runs"} <= tables:
        return False
    return (
        frozenset(column["name"] for column in inspector.get_columns("quant_research_runs"))
        == _EMPTY_LEGACY_QUANT_RUN_COLUMNS
        and frozenset(column["name"] for column in inspector.get_columns("runs"))
        == _EMPTY_LEGACY_RUN_COLUMNS
    )


def _rebuild_legacy_run_tables(connection: Connection) -> None:
    connection.exec_driver_sql("PRAGMA legacy_alter_table=ON")
    quant_table = Base.metadata.tables["quant_research_runs"]
    quant_sql = str(CreateTable(quant_table).compile(dialect=connection.dialect))
    quant_sql = quant_sql.replace(
        "CREATE TABLE quant_research_runs",
        "CREATE TABLE _quant_research_runs_v0013",
        1,
    )
    connection.exec_driver_sql(quant_sql)
    legacy_columns = ",".join(_EMPTY_LEGACY_QUANT_RUN_COLUMNS)
    connection.exec_driver_sql(
        "INSERT INTO _quant_research_runs_v0013 ("
        f"{legacy_columns},formal_factor_version_ids_json,formal_evaluation_ids_json,"
        "formal_strategy_version_id,runtime_round_offset,formal_state,execution_owner_id,"
        "execution_fence) SELECT "
        f"{legacy_columns},NULL,NULL,NULL,0,'pending',NULL,0 FROM quant_research_runs"
    )
    connection.exec_driver_sql("DROP TABLE quant_research_runs")
    connection.exec_driver_sql(
        "ALTER TABLE _quant_research_runs_v0013 RENAME TO quant_research_runs"
    )
    for index in quant_table.indexes:
        connection.exec_driver_sql(str(CreateIndex(index).compile(dialect=connection.dialect)))

    run_table = Base.metadata.tables["runs"]
    run_sql = str(CreateTable(run_table).compile(dialect=connection.dialect))
    run_sql = run_sql.replace("CREATE TABLE runs", "CREATE TABLE _runs_v0013", 1)
    connection.exec_driver_sql(run_sql)
    legacy_run_columns = ",".join(_EMPTY_LEGACY_RUN_COLUMNS)
    connection.exec_driver_sql(
        f"INSERT INTO _runs_v0013 ({legacy_run_columns},completed_at) "
        f"SELECT {legacy_run_columns},NULL FROM runs"
    )
    connection.exec_driver_sql("DROP TABLE runs")
    connection.exec_driver_sql("ALTER TABLE _runs_v0013 RENAME TO runs")
    for index in run_table.indexes:
        connection.exec_driver_sql(str(CreateIndex(index).compile(dialect=connection.dialect)))
    connection.exec_driver_sql("PRAGMA legacy_alter_table=OFF")


def _upgrade_legacy_runtime_bootstrap(
    connection: Connection,
    *,
    drop_empty_runtime: bool,
) -> None:
    connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
    connection.exec_driver_sql("BEGIN IMMEDIATE")
    try:
        if drop_empty_runtime:
            for trigger in _ACTIVE_RUN_INSERT_TRIGGERS:
                connection.exec_driver_sql(f'DROP TRIGGER IF EXISTS "{trigger}"')
            for table in _EMPTY_LEGACY_DROP_ORDER:
                connection.exec_driver_sql(f'DROP TABLE "{table}"')
        _rebuild_legacy_run_tables(connection)
        connection.exec_driver_sql("COMMIT")
    except BaseException:
        if connection.in_transaction():
            connection.exec_driver_sql("ROLLBACK")
        raise
    finally:
        connection.exec_driver_sql("PRAGMA foreign_keys=ON")
    if connection.exec_driver_sql("PRAGMA foreign_key_check").first() is not None:
        raise RuntimeError("empty legacy runtime bootstrap produced foreign key violations")


def _unsupported_news_universe_schema(reason: str) -> RuntimeError:
    return RuntimeError(f"unsupported news universe schema: {reason}")


def _news_universe_schema_state(connection: Connection) -> str:
    inspector = inspect(connection)
    if inspector.has_table(_NEWS_UNIVERSE_COMPAT_TABLE):
        raise _unsupported_news_universe_schema("reserved compatibility table already exists")
    if not inspector.has_table(_NEWS_UNIVERSE_TABLE):
        return "absent"

    columns = tuple(
        tuple(row)
        for row in connection.exec_driver_sql(f'PRAGMA table_xinfo("{_NEWS_UNIVERSE_TABLE}")').all()
    )
    if columns != _NEWS_UNIVERSE_COLUMNS:
        raise _unsupported_news_universe_schema("columns do not match the audited schema")

    primary_key = inspector.get_pk_constraint(_NEWS_UNIVERSE_TABLE)
    if primary_key.get("name") is not None or primary_key.get("constrained_columns") != ["id"]:
        raise _unsupported_news_universe_schema("primary key does not match the audited schema")

    checks = [
        (constraint.get("name"), _normalize_schema_sql(str(constraint.get("sqltext", ""))))
        for constraint in inspector.get_check_constraints(_NEWS_UNIVERSE_TABLE)
    ]
    source_checks = [sqltext for name, sqltext in checks if name == "ck_news_universe_source_state"]
    common_checks = {
        name: _normalize_schema_sql(sqltext)
        for name, sqltext in _NEWS_UNIVERSE_COMMON_CHECKS.items()
    }
    actual_common_checks = {
        name: sqltext for name, sqltext in checks if name != "ck_news_universe_source_state"
    }
    if len(checks) != 3 or len(source_checks) != 1 or actual_common_checks != common_checks:
        raise _unsupported_news_universe_schema("check constraints do not match")

    foreign_keys = {
        tuple(row)[1:]
        for row in connection.exec_driver_sql(
            f'PRAGMA foreign_key_list("{_NEWS_UNIVERSE_TABLE}")'
        ).all()
    }
    expected_foreign_keys = {
        (0, "data_snapshots", "market_snapshot_id", "id", "NO ACTION", "RESTRICT", "NONE"),
        (0, "screenings", "screening_id", "id", "NO ACTION", "RESTRICT", "NONE"),
    }
    if foreign_keys != expected_foreign_keys:
        raise _unsupported_news_universe_schema("foreign keys do not match")

    indexes = {
        tuple(row)[1:]
        for row in connection.exec_driver_sql(f'PRAGMA index_list("{_NEWS_UNIVERSE_TABLE}")').all()
    }
    if indexes != {
        ("ix_news_universe_snapshots_created_at", 0, "c", 0),
        ("sqlite_autoindex_news_universe_snapshots_1", 1, "pk", 0),
    }:
        raise _unsupported_news_universe_schema("indexes do not match")
    if connection.exec_driver_sql(
        'PRAGMA index_xinfo("ix_news_universe_snapshots_created_at")'
    ).all() != [
        (0, 6, "created_at", 0, "BINARY", 1),
        (1, -1, None, 0, "BINARY", 0),
    ]:
        raise _unsupported_news_universe_schema("created-at index columns do not match")
    if connection.exec_driver_sql(
        'PRAGMA index_xinfo("sqlite_autoindex_news_universe_snapshots_1")'
    ).all() != [
        (0, 0, "id", 0, "BINARY", 1),
        (1, -1, None, 0, "BINARY", 0),
    ]:
        raise _unsupported_news_universe_schema("primary-key index columns do not match")
    index_sql = connection.execute(
        text("SELECT sql FROM sqlite_master WHERE type = 'index' AND name = :index"),
        {"index": "ix_news_universe_snapshots_created_at"},
    ).scalar_one()
    if _normalize_schema_sql(index_sql) != _normalize_schema_sql(
        "CREATE INDEX ix_news_universe_snapshots_created_at ON news_universe_snapshots (created_at)"
    ):
        raise _unsupported_news_universe_schema("created-at index DDL does not match")

    trigger_rows = (
        connection.execute(
            text(
                "SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name = :table "
                "ORDER BY name"
            ),
            {"table": _NEWS_UNIVERSE_TABLE},
        )
        .tuples()
        .all()
    )
    expected_triggers = {
        f"trg_{_NEWS_UNIVERSE_TABLE}_{operation.lower()}_immutable": _normalize_schema_sql(
            _immutable_trigger_sql(_NEWS_UNIVERSE_TABLE, operation).replace("IF NOT EXISTS ", "")
        )
        for operation in ("UPDATE", "DELETE")
    }
    actual_triggers = {name: _normalize_schema_sql(sql or "") for name, sql in trigger_rows}
    if actual_triggers not in ({}, expected_triggers):
        raise _unsupported_news_universe_schema("triggers do not match")

    table_sql = connection.execute(
        text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = :table"),
        {"table": _NEWS_UNIVERSE_TABLE},
    ).scalar_one()
    source_check = source_checks[0]
    if source_check == _normalize_schema_sql(_NEWS_UNIVERSE_CURRENT_STATE_CHECK):
        if _table_ddl_body(table_sql) != _table_ddl_body(_NEWS_UNIVERSE_CURRENT_TABLE_SQL):
            raise _unsupported_news_universe_schema("current table DDL does not match")
        return "current"
    if source_check == _normalize_schema_sql(_NEWS_UNIVERSE_LEGACY_STATE_CHECK):
        legacy_table_sql = _NEWS_UNIVERSE_CURRENT_TABLE_SQL.replace(
            _NEWS_UNIVERSE_CURRENT_STATE_CHECK,
            _NEWS_UNIVERSE_LEGACY_STATE_CHECK,
        )
        if _table_ddl_body(table_sql) != _table_ddl_body(legacy_table_sql):
            raise _unsupported_news_universe_schema("legacy table DDL does not match")
        states = set(
            connection.execute(
                text(f"SELECT DISTINCT source_state FROM {_NEWS_UNIVERSE_TABLE}")
            ).scalars()
        )
        if not states <= set(_NEWS_UNIVERSE_LEGACY_STATE_MAP):
            raise _unsupported_news_universe_schema("legacy rows contain unknown states")
        existing_tables = set(inspect(connection).get_table_names())
        if any(
            connection.exec_driver_sql(f"PRAGMA foreign_key_check('{table}')").first() is not None
            for table in (_NEWS_UNIVERSE_TABLE, "news_universe_symbols")
            if table in existing_tables
        ):
            raise _unsupported_news_universe_schema("existing foreign key violations")
        return "legacy"
    raise _unsupported_news_universe_schema("source state constraint does not match")


def migrate_legacy_news_universe_state(connection: Connection) -> bool:
    """Normalize the one audited legacy universe schema without touching any other table."""
    foreign_keys_enabled = int(connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one())
    connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
    if int(connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one()) != 0:
        raise RuntimeError(
            "legacy news universe migration requires a transaction-free SQLite connection"
        )

    transaction_started = False
    try:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        transaction_started = True
        migrated = _news_universe_schema_state(connection) == "legacy"
        if migrated:
            connection.execute(text(_NEWS_UNIVERSE_CURRENT_TABLE_SQL))
            connection.execute(
                text(
                    f"""
                    INSERT INTO {_NEWS_UNIVERSE_COMPAT_TABLE}
                        (id, screening_id, market_snapshot_id, mode, source_state, symbol_count,
                         created_at)
                    SELECT id, screening_id, market_snapshot_id, mode,
                        CASE source_state
                            WHEN 'fresh' THEN 'latest_screening'
                            WHEN 'stale' THEN 'previous_success'
                            WHEN 'blocked' THEN 'previous_success'
                            WHEN 'partial' THEN 'previous_success'
                        END,
                        symbol_count, created_at
                    FROM {_NEWS_UNIVERSE_TABLE}
                    """
                )
            )
            connection.exec_driver_sql(f"DROP TABLE {_NEWS_UNIVERSE_TABLE}")
            connection.exec_driver_sql(
                f"ALTER TABLE {_NEWS_UNIVERSE_COMPAT_TABLE} RENAME TO {_NEWS_UNIVERSE_TABLE}"
            )
            connection.exec_driver_sql(
                "CREATE INDEX ix_news_universe_snapshots_created_at "
                "ON news_universe_snapshots (created_at)"
            )
            _create_table_immutable_triggers(connection, _NEWS_UNIVERSE_TABLE)
        existing_tables = set(inspect(connection).get_table_names())
        if any(
            connection.exec_driver_sql(f"PRAGMA foreign_key_check('{table}')").first() is not None
            for table in (_NEWS_UNIVERSE_TABLE, "news_universe_symbols")
            if table in existing_tables
        ):
            raise _unsupported_news_universe_schema("migration produced foreign key violations")
        connection.exec_driver_sql("COMMIT")
        transaction_started = False
    except BaseException:
        if transaction_started:
            connection.exec_driver_sql("ROLLBACK")
        raise
    finally:
        connection.exec_driver_sql(f"PRAGMA foreign_keys={foreign_keys_enabled}")
    return migrated


def install_immutable_triggers(
    bind: Engine | Connection, *, include_strategy_backtests: bool = False
) -> None:
    if isinstance(bind, Engine):
        with bind.begin() as connection:
            _create_immutable_triggers(
                connection, include_strategy_backtests=include_strategy_backtests
            )
    else:
        _create_immutable_triggers(bind, include_strategy_backtests=include_strategy_backtests)


def install_active_run_insert_triggers(bind: Engine | Connection) -> None:
    if isinstance(bind, Engine):
        with bind.begin() as connection:
            _create_active_run_insert_triggers(connection)
    else:
        _create_active_run_insert_triggers(bind)


def install_market_alert_triggers(bind: Engine | Connection) -> None:
    def install(connection: Connection) -> None:
        connection.execute(
            text(
                """
                CREATE TRIGGER IF NOT EXISTS trg_market_alerts_semantic_immutable
                BEFORE UPDATE ON market_alerts
                WHEN NEW.id IS NOT OLD.id
                  OR NEW.ticker IS NOT OLD.ticker
                  OR NEW.kind IS NOT OLD.kind
                  OR NEW.severity IS NOT OLD.severity
                  OR NEW.message IS NOT OLD.message
                  OR NEW.threshold_json IS NOT OLD.threshold_json
                  OR NEW.quote_json IS NOT OLD.quote_json
                  OR NEW.provider IS NOT OLD.provider
                  OR NEW.market_timestamp IS NOT OLD.market_timestamp
                  OR NEW.created_at IS NOT OLD.created_at
                BEGIN
                    SELECT RAISE(ABORT, 'market_alerts payload is immutable');
                END
                """
            )
        )
        connection.execute(
            text(
                """
                CREATE TRIGGER IF NOT EXISTS trg_market_alerts_delete_immutable
                BEFORE DELETE ON market_alerts
                BEGIN
                    SELECT RAISE(ABORT, 'market_alerts is immutable');
                END
                """
            )
        )

    if isinstance(bind, Engine):
        with bind.begin() as connection:
            install(connection)
    else:
        install(bind)


def install_news_triggers(bind: Engine | Connection) -> None:
    def install(connection: Connection) -> None:
        connection.execute(
            text(
                """
                CREATE TRIGGER IF NOT EXISTS trg_news_ingestion_runs_update_transition
                BEFORE UPDATE ON news_ingestion_runs
                WHEN OLD.status != 'running'
                  OR NEW.status NOT IN ('succeeded', 'partial', 'failed', 'skipped')
                  OR NEW.id IS NOT OLD.id
                  OR NEW.generic_run_id IS NOT OLD.generic_run_id
                  OR NEW.phase IS NOT OLD.phase
                  OR NEW.mode IS NOT OLD.mode
                  OR NEW.slot IS NOT OLD.slot
                  OR NEW.scheduled_for IS NOT OLD.scheduled_for
                  OR NEW.started_at IS NOT OLD.started_at
                  OR NEW.universe_id IS NOT OLD.universe_id
                  OR NEW.requested_providers_json IS NOT OLD.requested_providers_json
                BEGIN
                    SELECT RAISE(ABORT, 'news_ingestion_runs is immutable');
                END
                """
            )
        )
        connection.execute(
            text(
                """
                CREATE TRIGGER IF NOT EXISTS trg_news_ingestion_runs_delete_immutable
                BEFORE DELETE ON news_ingestion_runs
                BEGIN
                    SELECT RAISE(ABORT, 'news_ingestion_runs is immutable');
                END
                """
            )
        )
        connection.execute(
            text(
                """
                CREATE TRIGGER IF NOT EXISTS trg_news_provider_cursors_update_immutable
                BEFORE UPDATE ON news_provider_cursors
                WHEN NEW.id IS NOT OLD.id
                  OR NEW.provider IS NOT OLD.provider
                  OR NEW.scope IS NOT OLD.scope
                BEGIN
                    SELECT RAISE(ABORT, 'news_provider_cursors is immutable');
                END
                """
            )
        )
        connection.execute(
            text(
                """
                CREATE TRIGGER IF NOT EXISTS trg_news_provider_cursors_delete_immutable
                BEFORE DELETE ON news_provider_cursors
                BEGIN
                    SELECT RAISE(ABORT, 'news_provider_cursors is immutable');
                END
                """
            )
        )

    if isinstance(bind, Engine):
        with bind.begin() as connection:
            install(connection)
    else:
        install(bind)


class Database:
    def __init__(self, url: str) -> None:
        self.engine = create_engine(url, future=True, connect_args={"check_same_thread": False})

        @event.listens_for(self.engine, "connect")
        def configure_sqlite(dbapi_connection, _connection_record) -> None:  # type: ignore[no-untyped-def]
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=5000")
            cursor.close()

        self.session_factory = sessionmaker(
            self.engine,
            expire_on_commit=False,
            close_resets_only=False,
            class_=Session,
        )

    @classmethod
    def from_path(cls, path: Path) -> Database:
        path.parent.mkdir(parents=True, exist_ok=True)
        return cls(f"sqlite:///{path.resolve()}")

    def initialize(self) -> None:
        assert_current_factor_research_orm_parity(Base.metadata)
        assert_today_decision_orm_parity_v0016(Base.metadata)
        with self.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            existing_tables = set(inspect(connection).get_table_names())
            assert_strategy_backtest_schema_v0014(connection, require_triggers=False)
            factor_schema_state = factor_research_schema_state(connection)
            if factor_schema_state == "unseeded":
                bootstrap_factor_research_schema_v0011(
                    connection,
                    allow_unseeded=False,
                )
            upgrade_today_decision_schema_v0016(connection)
            runtime_tables = set(RUNTIME_AUTHORITY_TABLES).intersection(existing_tables)
            if runtime_tables:
                if runtime_tables == set(RUNTIME_AUTHORITY_TABLES):
                    assert_current_factor_research_runtime_schema_v0013(connection)
                elif _is_empty_legacy_runtime_bootstrap(connection, existing_tables):
                    _upgrade_legacy_runtime_bootstrap(
                        connection,
                        drop_empty_runtime=True,
                    )
                    existing_tables = set(inspect(connection).get_table_names())
                else:
                    raise RuntimeError("partial factor research runtime authority is unsupported")
            elif _has_legacy_run_schema(connection):
                _upgrade_legacy_runtime_bootstrap(
                    connection,
                    drop_empty_runtime=False,
                )
            migrate_legacy_news_universe_state(connection)
            # Audit the older factor/runtime authorities first so tampering is
            # attributed to the schema that owns it.  The v0015 audit includes
            # a global foreign-key check and would otherwise mask that cause.
            assert_capital_readiness_schema_v0015(
                connection,
                require_triggers=False,
                check_data=False,
            )
            upgrade_legacy_data_authority_source_identity(connection)
            assert_data_authority_schema_v0022(
                connection,
                require_triggers=False,
                check_data=False,
            )
            assert_data_bootstrap_schema_v0023(
                connection,
                require_triggers=False,
                check_data=False,
            )
            assert_personal_runtime_schema_v0017(
                connection,
                require_triggers=False,
                check_data=False,
            )
            assert_personal_account_schema(connection, require_triggers=False)
            assert_factor_lifecycle_schema_v0028(connection, require_triggers=False)
            assert_factor_discovery_schema_v0030(connection, require_triggers=False)
            connection.execute(text("PRAGMA journal_mode=WAL"))
        with self.engine.begin() as connection:
            Base.metadata.create_all(connection)
            if factor_schema_state == "absent":
                prepare_absent_factor_research_schema_v0011(connection)
            bootstrap_factor_research_schema_v0011(
                connection,
                allow_unseeded=factor_schema_state == "absent",
            )
            upgrade_today_decision_schema_v0016(connection)
        install_immutable_triggers(self.engine, include_strategy_backtests=True)
        install_active_run_insert_triggers(self.engine)
        install_market_alert_triggers(self.engine)
        install_news_triggers(self.engine)
        with self.engine.begin() as connection:
            install_personal_runtime_triggers_v0017(connection)
            install_personal_account_triggers(connection)
            install_factor_lifecycle_triggers_v0028(connection)
            install_factor_discovery_triggers_v0030(connection)
        with self.engine.connect() as connection:
            assert_current_factor_research_runtime_schema_v0013(connection)
            assert_strategy_backtest_schema_v0014(connection, require_triggers=True)
            assert_capital_readiness_schema_v0015(
                connection,
                require_triggers=True,
                check_data=False,
            )
            assert_data_authority_schema_v0022(
                connection,
                require_triggers=True,
                check_data=False,
            )
            assert_data_bootstrap_schema_v0023(
                connection,
                require_triggers=True,
                check_data=False,
            )
            assert_today_decision_schema_v0016(connection, require_triggers=True)
            assert_personal_runtime_schema_v0017(
                connection,
                require_triggers=True,
                check_data=False,
            )
            assert_personal_account_schema(connection, require_triggers=True)
            assert_factor_lifecycle_schema_v0028(connection, require_triggers=True)
            assert_factor_discovery_schema_v0030(connection, require_triggers=True)

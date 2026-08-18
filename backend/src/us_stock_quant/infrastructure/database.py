from __future__ import annotations

from pathlib import Path

from sqlalchemy import Connection, Engine, create_engine, event, inspect, text
from sqlalchemy.orm import Session, sessionmaker

from us_stock_quant.infrastructure.factor_research_schema_v0011 import (
    assert_current_factor_research_orm_parity,
    bootstrap_factor_research_schema_v0011,
    factor_research_schema_state,
    prepare_absent_factor_research_schema_v0011,
)
from us_stock_quant.infrastructure.orm import Base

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
    "factor_development_evaluations",
    "factor_candidate_locks",
    "factor_candidate_lock_completions",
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


def _create_immutable_triggers(connection: Connection) -> None:
    existing_tables = set(inspect(connection).get_table_names())
    for table in IMMUTABLE_TABLES:
        if table in existing_tables:
            _create_table_immutable_triggers(connection, table)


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
        if connection.exec_driver_sql("PRAGMA foreign_key_check").first() is not None:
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
        if connection.exec_driver_sql("PRAGMA foreign_key_check").first() is not None:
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


def install_immutable_triggers(bind: Engine | Connection) -> None:
    if isinstance(bind, Engine):
        with bind.begin() as connection:
            _create_immutable_triggers(connection)
    else:
        _create_immutable_triggers(bind)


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
        with self.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            factor_schema_state = factor_research_schema_state(connection)
            if factor_schema_state == "unseeded":
                bootstrap_factor_research_schema_v0011(
                    connection,
                    allow_unseeded=False,
                )
            migrate_legacy_news_universe_state(connection)
            connection.execute(text("PRAGMA journal_mode=WAL"))
        with self.engine.begin() as connection:
            Base.metadata.create_all(connection)
            if factor_schema_state == "absent":
                prepare_absent_factor_research_schema_v0011(connection)
            bootstrap_factor_research_schema_v0011(
                connection,
                allow_unseeded=factor_schema_state == "absent",
            )
        install_immutable_triggers(self.engine)
        install_active_run_insert_triggers(self.engine)
        install_market_alert_triggers(self.engine)
        install_news_triggers(self.engine)

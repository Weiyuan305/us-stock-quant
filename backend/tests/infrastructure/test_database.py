import threading
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import Engine, event, inspect, text
from sqlalchemy.exc import IntegrityError

import us_stock_quant.infrastructure.database as database_module
from alembic import command
from us_stock_quant.application.container import Container
from us_stock_quant.infrastructure.database import Database, install_immutable_triggers
from us_stock_quant.infrastructure.orm import Base
from us_stock_quant.infrastructure.settings import ProviderSettings

LEGACY_UNIVERSE_TABLE = """
CREATE TABLE news_universe_snapshots (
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
        CHECK (source_state IN ('fresh', 'stale', 'blocked', 'partial')),
    CONSTRAINT ck_news_universe_symbol_count CHECK (symbol_count >= 0),
    FOREIGN KEY(screening_id) REFERENCES screenings (id) ON DELETE RESTRICT,
    FOREIGN KEY(market_snapshot_id) REFERENCES data_snapshots (id) ON DELETE RESTRICT
)
"""
BACKEND_ROOT = Path(__file__).resolve().parents[2]


def _migration_config(path: Path) -> Config:
    result = Config(str(BACKEND_ROOT / "alembic.ini"))
    result.set_main_option("sqlalchemy.url", f"sqlite:///{path.resolve()}")
    return result


def _replace_universe_table(
    database: Database,
    create_sql: str,
    *,
    index_sql: str = (
        "CREATE INDEX ix_news_universe_snapshots_created_at ON news_universe_snapshots (created_at)"
    ),
) -> None:
    database.initialize()
    with database.engine.begin() as connection:
        connection.execute(text("DROP TABLE news_universe_snapshots"))
        connection.execute(text(create_sql))
        connection.execute(text(index_sql))
    install_immutable_triggers(database.engine)


def _seed_legacy_runtime(database: Database) -> None:
    _replace_universe_table(database, LEGACY_UNIVERSE_TABLE)
    with database.engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO data_snapshots "
                "(id, mode, state, latest_session, manifest_json, checksum, active, created_at) "
                "VALUES ('snapshot-1', 'demo', 'fresh', '2026-08-07', '{}', 'checksum-1', 1, "
                "'2026-08-07 12:00:00')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO screenings "
                "(id, snapshot_id, mode, session, strategy, payload_json, idempotency_key, "
                "created_at) "
                "VALUES ('screening-1', 'snapshot-1', 'demo', '2026-08-07', 'baseline', '{}', "
                "'screening-key-1', '2026-08-07 12:01:00')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO portfolios (id, name, mode, created_at, updated_at) "
                "VALUES ('portfolio-1', 'Holdings', 'demo', '2026-08-07 12:02:00', "
                "'2026-08-07 12:02:00')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO positions (portfolio_id, ticker, shares, cost_basis) "
                "VALUES ('portfolio-1', 'AAPL', 3.0, 190.0)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO backtests "
                "(id, snapshot_id, mode, strategy, parameters_json, metrics_json, checksum, "
                "created_at) "
                "VALUES ('backtest-1', 'snapshot-1', 'demo', 'baseline', '{}', '{}', "
                "'backtest-checksum-1', '2026-08-07 12:03:00')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO news_universe_snapshots "
                "(id, screening_id, market_snapshot_id, mode, source_state, symbol_count, "
                "created_at) "
                "VALUES "
                "('universe-fresh', 'screening-1', 'snapshot-1', 'demo', 'fresh', 1, "
                "'2026-08-07 12:04:00'), "
                "('universe-stale', NULL, 'snapshot-1', 'demo', 'stale', 1, "
                "'2026-08-07 12:05:00'), "
                "('universe-blocked', NULL, NULL, 'live', 'blocked', 1, "
                "'2026-08-07 12:06:00'), "
                "('universe-partial', NULL, NULL, 'live', 'partial', 1, "
                "'2026-08-07 12:07:00')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO news_universe_symbols "
                "(id, universe_id, ticker, name, sector, cik, rank, is_top30, is_holding) "
                "VALUES "
                "(1, 'universe-fresh', 'AAPL', 'Apple', 'Technology', '0000320193', 1, 1, 1), "
                "(2, 'universe-stale', 'MSFT', 'Microsoft', 'Technology', NULL, 2, 1, 0), "
                "(3, 'universe-blocked', 'NVDA', 'NVIDIA', NULL, NULL, NULL, 0, 1), "
                "(4, 'universe-partial', 'AMZN', 'Amazon', NULL, NULL, NULL, 0, 0)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO news_ingestion_runs "
                "(id, generic_run_id, phase, mode, slot, scheduled_for, started_at, completed_at, "
                "status, universe_id, requested_providers_json, source_count, event_count, "
                "symbol_count, unmatched_count, report_id, error_summary_json) "
                "VALUES ('news-run-legacy', NULL, 'fixed', 'demo', 'manual', NULL, "
                "'2026-08-07 12:08:00', '2026-08-07 12:09:00', 'succeeded', "
                "'universe-stale', '[\"demo\"]', 1, 1, 1, 0, NULL, NULL)"
            )
        )
    install_immutable_triggers(database.engine)


def _universe_schema_state(database: Database) -> tuple[list[tuple[object, ...]], list[str]]:
    with database.engine.connect() as connection:
        schema = (
            connection.execute(
                text(
                    "SELECT type, name, tbl_name, rootpage, sql FROM sqlite_master "
                    "WHERE name = 'news_universe_snapshots' "
                    "OR tbl_name = 'news_universe_snapshots' ORDER BY type, name"
                )
            )
            .tuples()
            .all()
        )
        rows = (
            connection.execute(
                text("SELECT id || ':' || source_state FROM news_universe_snapshots ORDER BY id")
            )
            .scalars()
            .all()
        )
    return [tuple(row) for row in schema], list(rows)


def test_database_initialization_enables_sqlite_safety_and_required_tables(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()

    tables = set(inspect(database.engine).get_table_names())
    assert tables >= {
        "data_snapshots",
        "data_files",
        "runs",
        "screenings",
        "portfolios",
        "positions",
        "backtests",
        "backtest_equity",
        "backtest_trades",
        "factor_studies",
        "experiments",
        "research_notes",
        "signal_batches",
        "signals",
        "signal_outcomes",
        "news_universe_snapshots",
        "news_universe_symbols",
        "news_source_items",
        "news_quarantine_items",
        "news_events",
        "news_event_sources",
        "news_event_symbols",
        "news_ai_analyses",
        "news_event_reviews",
        "news_ingestion_runs",
        "news_provider_run_items",
        "news_provider_cursors",
        "market_evidence_receipts",
        "market_evidence_rows",
        "corporate_action_events",
        "corporate_action_matches",
        "operations_runs",
        "operations_steps",
        "runtime_backups",
    }
    with database.engine.connect() as connection:
        assert connection.execute(text("PRAGMA journal_mode")).scalar_one().lower() == "wal"
        assert connection.execute(text("PRAGMA foreign_keys")).scalar_one() == 1
        assert connection.execute(
            text("SELECT strategy_version_id FROM active_strategy WHERE mode='live'")
        ).scalar_one() == ("strategy-price-baseline-v2")
        assert connection.execute(text("PRAGMA foreign_key_check")).all() == []
        trigger_names = {
            row[0]
            for row in connection.execute(
                text(
                    "SELECT name FROM sqlite_master WHERE type='trigger' "
                    "AND tbl_name IN ('strategy_activations','active_strategy')"
                )
            ).all()
        }
        assert {
            "trg_strategy_activations_update_transition",
            "trg_strategy_activations_delete_immutable",
            "trg_active_strategy_insert_consistency",
            "trg_active_strategy_update_consistency",
        } <= trigger_names


def test_repeated_initialization_never_runs_a_global_foreign_key_scan(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    statements: list[str] = []

    def record_statement(
        _connection: object,
        _cursor: object,
        statement: str,
        _parameters: object,
        _context: object,
        _executemany: bool,
    ) -> None:
        statements.append(" ".join(statement.lower().split()))

    event.listen(database.engine, "before_cursor_execute", record_statement)
    try:
        database.initialize()
    finally:
        event.remove(database.engine, "before_cursor_execute", record_statement)

    assert "pragma foreign_key_check" not in statements


def test_initialize_rejects_preexisting_unseeded_0011_schema_without_mutation(
    tmp_path: Path,
) -> None:
    database = Database.from_path(tmp_path / "half-initialized.sqlite3")
    Base.metadata.create_all(database.engine)
    with database.engine.connect() as connection:
        before = (
            connection.execute(
                text(
                    "SELECT type,name,tbl_name,sql FROM sqlite_master "
                    "WHERE name IN ('factor_versions','active_strategy') "
                    "OR tbl_name IN ('factor_versions','active_strategy') ORDER BY type,name"
                )
            )
            .tuples()
            .all()
        )

    with pytest.raises(RuntimeError, match="factor research schema"):
        database.initialize()

    with database.engine.connect() as connection:
        after = (
            connection.execute(
                text(
                    "SELECT type,name,tbl_name,sql FROM sqlite_master "
                    "WHERE name IN ('factor_versions','active_strategy') "
                    "OR tbl_name IN ('factor_versions','active_strategy') ORDER BY type,name"
                )
            )
            .tuples()
            .all()
        )
        assert after == before
        assert connection.execute(text("SELECT COUNT(*) FROM factor_versions")).scalar_one() == 0
        assert connection.execute(text("SELECT COUNT(*) FROM active_strategy")).scalar_one() == 0


def test_initialize_rejects_0011_schema_with_missing_constraint_before_seed(
    tmp_path: Path,
) -> None:
    database = Database.from_path(tmp_path / "missing-constraint.sqlite3")
    Base.metadata.create_all(database.engine)
    with database.engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        table_sql = connection.execute(
            text("SELECT sql FROM sqlite_master WHERE type='table' AND name='backtest_rejections'")
        ).scalar_one()
        missing_constraint_sql = table_sql.replace(
            "CONSTRAINT ck_backtest_rejection_requested_shares CHECK (requested_shares > 0),",
            "",
        )
        assert missing_constraint_sql != table_sql
        connection.exec_driver_sql("DROP TABLE backtest_rejections")
        connection.exec_driver_sql(missing_constraint_sql)
        connection.commit()
        connection.exec_driver_sql("PRAGMA foreign_keys=ON")

    with pytest.raises(RuntimeError, match="check constraint mismatch"):
        database.initialize()

    with database.engine.connect() as connection:
        assert connection.execute(text("SELECT COUNT(*) FROM factor_versions")).scalar_one() == 0
        assert connection.execute(text("SELECT COUNT(*) FROM active_strategy")).scalar_one() == 0


def test_initialize_rejects_canonical_0011_schema_with_missing_trigger(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "missing-trigger.sqlite3")
    database.initialize()
    with database.engine.begin() as connection:
        connection.exec_driver_sql("DROP TRIGGER trg_active_strategy_update_consistency")

    with pytest.raises(RuntimeError, match="canonical seed or triggers"):
        database.initialize()

    with database.engine.connect() as connection:
        assert connection.execute(
            text("SELECT strategy_version_id FROM active_strategy WHERE mode='live'")
        ).scalar_one() == ("strategy-price-baseline-v2")


def test_initialize_upgrades_existing_0010_runtime_without_rewriting_legacy_links(
    tmp_path: Path,
) -> None:
    path = tmp_path / "legacy-0010.sqlite3"
    config = _migration_config(path)
    command.upgrade(config, "head")
    command.downgrade(config, "20260814_0010")
    database = Database.from_path(path)
    with database.engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO data_snapshots "
            "(id,mode,state,latest_session,manifest_json,checksum,active,created_at) VALUES "
            "('legacy-snapshot','live','fresh','2026-08-17','{}','legacy-snapshot',0,"
            "'2026-08-17')"
        )
        connection.exec_driver_sql(
            "INSERT INTO backtests "
            "(id,snapshot_id,mode,strategy,parameters_json,metrics_json,checksum,created_at) "
            "VALUES ('legacy-backtest','legacy-snapshot','live','price-baseline-v2','{}','{}',"
            "'legacy-backtest','2026-08-17')"
        )

    database.initialize()

    with database.engine.connect() as connection:
        assert connection.execute(
            text("SELECT strategy_version_id FROM active_strategy WHERE mode='live'")
        ).scalar_one() == ("strategy-price-baseline-v2")
        assert (
            connection.execute(
                text("SELECT strategy_version_id FROM backtests WHERE id='legacy-backtest'")
            ).scalar_one_or_none()
            is None
        )
        assert connection.execute(text("PRAGMA foreign_key_check")).all() == []


def test_container_demo_uses_canonical_database_initialization(tmp_path: Path) -> None:
    runtime = tmp_path / "runtime"
    container = Container.for_demo(
        runtime,
        project_root=Path(__file__).resolve().parents[3],
        provider_settings=ProviderSettings(news_background_enabled=False),
    )

    with container.database.engine.connect() as connection:
        assert connection.execute(
            text("SELECT strategy_version_id FROM active_strategy WHERE mode='live'")
        ).scalar_one() == ("strategy-price-baseline-v2")
        assert connection.execute(text("PRAGMA foreign_key_check")).all() == []
        assert (
            connection.execute(
                text(
                    "SELECT COUNT(*) FROM sqlite_master WHERE type='trigger' "
                    "AND name='trg_strategy_activations_update_transition'"
                )
            ).scalar_one()
            == 1
        )
    container.database.engine.dispose()


def test_initialize_migrates_exact_legacy_news_universe_without_data_loss(
    tmp_path: Path,
) -> None:
    database = Database.from_path(tmp_path / "legacy.sqlite3")
    _seed_legacy_runtime(database)

    database.initialize()

    with database.engine.connect() as connection:
        universes = (
            connection.execute(
                text(
                    "SELECT id, screening_id, market_snapshot_id, mode, source_state, "
                    "symbol_count, "
                    "created_at FROM news_universe_snapshots ORDER BY id"
                )
            )
            .tuples()
            .all()
        )
        assert universes == [
            ("universe-blocked", None, None, "live", "previous_success", 1, "2026-08-07 12:06:00"),
            (
                "universe-fresh",
                "screening-1",
                "snapshot-1",
                "demo",
                "latest_screening",
                1,
                "2026-08-07 12:04:00",
            ),
            ("universe-partial", None, None, "live", "previous_success", 1, "2026-08-07 12:07:00"),
            (
                "universe-stale",
                None,
                "snapshot-1",
                "demo",
                "previous_success",
                1,
                "2026-08-07 12:05:00",
            ),
        ]
        assert connection.execute(
            text(
                "SELECT id, universe_id, ticker, is_holding FROM news_universe_symbols ORDER BY id"
            )
        ).tuples().all() == [
            (1, "universe-fresh", "AAPL", 1),
            (2, "universe-stale", "MSFT", 0),
            (3, "universe-blocked", "NVDA", 1),
            (4, "universe-partial", "AMZN", 0),
        ]
        assert connection.execute(
            text("SELECT id, universe_id FROM news_ingestion_runs")
        ).tuples().one() == ("news-run-legacy", "universe-stale")
        assert connection.execute(
            text("SELECT portfolio_id, ticker, shares, cost_basis FROM positions")
        ).tuples().one() == ("portfolio-1", "AAPL", 3.0, 190.0)
        assert connection.execute(text("SELECT id FROM backtests")).scalar_one() == "backtest-1"
        assert connection.execute(text("PRAGMA foreign_key_check")).all() == []

    with database.engine.begin() as connection, pytest.raises(IntegrityError, match="immutable"):
        connection.execute(
            text("UPDATE news_universe_snapshots SET symbol_count = 2 WHERE id = 'universe-fresh'")
        )
    with database.engine.begin() as connection, pytest.raises(IntegrityError, match="immutable"):
        connection.execute(text("DELETE FROM news_universe_snapshots WHERE id = 'universe-fresh'"))

    first_state = _universe_schema_state(database)
    database.initialize()
    assert _universe_schema_state(database) == first_state


def test_initialize_is_structural_noop_for_current_news_universe_schema(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "current.sqlite3")
    database.initialize()
    with database.engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO news_universe_snapshots "
                "(id, screening_id, market_snapshot_id, mode, source_state, symbol_count, "
                "created_at) "
                "VALUES ('current-universe', NULL, NULL, 'demo', 'latest_screening', 0, "
                "'2026-08-07 13:00:00')"
            )
        )
    before = _universe_schema_state(database)

    database.initialize()

    assert _universe_schema_state(database) == before


def test_initialize_rejects_unknown_news_universe_schema_without_changes(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "unknown.sqlite3")
    unknown_table = LEGACY_UNIVERSE_TABLE.replace(
        "source_state IN ('fresh', 'stale', 'blocked', 'partial')",
        "source_state IN ('fresh', 'rogue')",
    )
    _replace_universe_table(database, unknown_table)
    with database.engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO news_universe_snapshots "
                "(id, screening_id, market_snapshot_id, mode, source_state, symbol_count, "
                "created_at) "
                "VALUES ('unknown-universe', NULL, NULL, 'demo', 'rogue', 0, "
                "'2026-08-07 14:00:00')"
            )
        )
    before = _universe_schema_state(database)

    with pytest.raises(RuntimeError, match="unsupported news universe schema"):
        database.initialize()

    assert _universe_schema_state(database) == before
    with database.engine.connect() as connection:
        assert connection.execute(text("PRAGMA foreign_keys")).scalar_one() == 1
        assert (
            connection.execute(
                text(
                    "SELECT COUNT(*) FROM sqlite_master "
                    "WHERE type = 'table' AND name = '_news_universe_snapshots_compat'"
                )
            ).scalar_one()
            == 0
        )
    with pytest.raises(RuntimeError, match="unsupported news universe schema"):
        database.initialize()


def test_initialize_rejects_unknown_foreign_key_semantics_without_changes(
    tmp_path: Path,
) -> None:
    database = Database.from_path(tmp_path / "unknown-fk.sqlite3")
    unknown_table = LEGACY_UNIVERSE_TABLE.replace(
        "REFERENCES screenings (id) ON DELETE RESTRICT",
        "REFERENCES screenings (id) ON UPDATE CASCADE ON DELETE RESTRICT",
    )
    _replace_universe_table(database, unknown_table)
    before = _universe_schema_state(database)

    with pytest.raises(RuntimeError, match="unsupported news universe schema"):
        database.initialize()

    assert _universe_schema_state(database) == before


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("source_state VARCHAR(16) NOT NULL", "source_state VARCHAR(16) COLLATE NOCASE NOT NULL"),
        ("PRIMARY KEY (id)", "PRIMARY KEY (id) ON CONFLICT REPLACE"),
        (
            "REFERENCES data_snapshots (id) ON DELETE RESTRICT",
            "REFERENCES data_snapshots (id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED",
        ),
        (
            "REFERENCES screenings (id) ON DELETE RESTRICT",
            "REFERENCES screenings (id) MATCH FULL ON DELETE RESTRICT",
        ),
    ],
    ids=("collation", "conflict-policy", "deferrable", "match"),
)
def test_initialize_rejects_noncanonical_table_ddl_without_changes(
    tmp_path: Path,
    old: str,
    new: str,
) -> None:
    database = Database.from_path(tmp_path / "noncanonical-table.sqlite3")
    _replace_universe_table(database, LEGACY_UNIVERSE_TABLE.replace(old, new))
    before = _universe_schema_state(database)

    with pytest.raises(RuntimeError, match="unsupported news universe schema"):
        database.initialize()

    assert _universe_schema_state(database) == before


def test_initialize_rejects_partial_universe_index_without_changes(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "partial-index.sqlite3")
    _replace_universe_table(
        database,
        LEGACY_UNIVERSE_TABLE,
        index_sql=(
            "CREATE INDEX ix_news_universe_snapshots_created_at "
            "ON news_universe_snapshots (created_at) WHERE created_at IS NOT NULL"
        ),
    )
    before = _universe_schema_state(database)

    with pytest.raises(RuntimeError, match="unsupported news universe schema"):
        database.initialize()

    assert _universe_schema_state(database) == before


def test_concurrent_initialize_serializes_legacy_schema_decision(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "concurrent-legacy.sqlite3"
    database = Database.from_path(path)
    _seed_legacy_runtime(database)
    database.engine.dispose()

    real_audit = database_module._news_universe_schema_state
    real_migrate = database_module.migrate_legacy_news_universe_state
    start = threading.Barrier(3)
    migration_entry = threading.Barrier(2)
    audit_lock = threading.Lock()
    begin_attempt_count = 0
    legacy_audit_count = 0
    errors: list[BaseException] = []

    def observe_begin_immediate(
        _connection,  # type: ignore[no-untyped-def]
        _cursor,  # type: ignore[no-untyped-def]
        statement: str,
        _parameters,  # type: ignore[no-untyped-def]
        _context,  # type: ignore[no-untyped-def]
        _executemany: bool,
    ) -> None:
        nonlocal begin_attempt_count
        if statement != "BEGIN IMMEDIATE":
            return
        with audit_lock:
            begin_attempt_count += 1

    def counting_audit(connection):  # type: ignore[no-untyped-def]
        nonlocal legacy_audit_count
        state = real_audit(connection)
        if state == "legacy":
            with audit_lock:
                legacy_audit_count += 1
        return state

    def synchronized_migrate(connection):  # type: ignore[no-untyped-def]
        migration_entry.wait(timeout=10)
        return real_migrate(connection)

    monkeypatch.setattr(database_module, "_news_universe_schema_state", counting_audit)
    monkeypatch.setattr(database_module, "migrate_legacy_news_universe_state", synchronized_migrate)

    def initialize() -> None:
        worker_database = Database.from_path(path)
        try:
            start.wait(timeout=5)
            worker_database.initialize()
        except BaseException as error:
            errors.append(error)
        finally:
            worker_database.engine.dispose()

    workers = [threading.Thread(target=initialize) for _ in range(2)]
    event.listen(Engine, "before_cursor_execute", observe_begin_immediate)
    try:
        for worker in workers:
            worker.start()
        start.wait(timeout=5)
        for worker in workers:
            worker.join(timeout=10)
    finally:
        event.remove(Engine, "before_cursor_execute", observe_begin_immediate)

    assert all(not worker.is_alive() for worker in workers)
    assert errors == []
    assert begin_attempt_count == 2
    assert legacy_audit_count == 1

    verified = Database.from_path(path)
    with verified.engine.connect() as connection:
        assert connection.execute(
            text("SELECT id, source_state FROM news_universe_snapshots ORDER BY id")
        ).tuples().all() == [
            ("universe-blocked", "previous_success"),
            ("universe-fresh", "latest_screening"),
            ("universe-partial", "previous_success"),
            ("universe-stale", "previous_success"),
        ]
        assert connection.execute(text("PRAGMA foreign_key_check")).all() == []
        assert (
            connection.execute(
                text(
                    "SELECT COUNT(*) FROM sqlite_master "
                    "WHERE type = 'table' AND name = '_news_universe_snapshots_compat'"
                )
            ).scalar_one()
            == 0
        )
    verified.engine.dispose()

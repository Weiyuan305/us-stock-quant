from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

from alembic import command
from us_stock_quant.infrastructure.database import install_immutable_triggers

BACKEND_ROOT = Path(__file__).resolve().parents[2]
LEGACY_REVISION = "20260807_0003"
COMPAT_REVISION = "20260810_0004"
HEAD_REVISION = "20260824_0017"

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


def _config(path: Path) -> Config:
    config = Config(str(BACKEND_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{path.resolve()}")
    return config


def _replace_with_legacy_schema(path: Path) -> None:
    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
    with engine.begin() as connection:
        connection.execute(text("PRAGMA foreign_keys=ON"))
        connection.execute(text("DROP TABLE news_universe_snapshots"))
        connection.execute(text(LEGACY_UNIVERSE_TABLE))
        connection.execute(
            text(
                "CREATE INDEX ix_news_universe_snapshots_created_at "
                "ON news_universe_snapshots (created_at)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO data_snapshots "
                "(id, mode, state, latest_session, manifest_json, checksum, active, created_at) "
                "VALUES ('migration-snapshot', 'demo', 'fresh', '2026-08-07', '{}', "
                "'migration-checksum', 1, '2026-08-07 12:00:00')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO news_universe_snapshots "
                "(id, screening_id, market_snapshot_id, mode, source_state, symbol_count, "
                "created_at) VALUES "
                "('migration-fresh', NULL, 'migration-snapshot', 'demo', 'fresh', 1, "
                "'2026-08-07 12:01:00'), "
                "('migration-stale', NULL, NULL, 'live', 'stale', 1, "
                "'2026-08-07 12:02:00')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO news_universe_symbols "
                "(id, universe_id, ticker, name, sector, cik, rank, is_top30, is_holding) "
                "VALUES (101, 'migration-fresh', 'AAPL', 'Apple', NULL, NULL, 1, 1, 1), "
                "(102, 'migration-stale', 'MSFT', 'Microsoft', NULL, NULL, 2, 1, 0)"
            )
        )
    install_immutable_triggers(engine)
    engine.dispose()


def _universe_state(path: Path) -> tuple[list[tuple[object, ...]], list[tuple[object, ...]]]:
    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
    with engine.connect() as connection:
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
                text(
                    "SELECT id, screening_id, market_snapshot_id, mode, source_state, "
                    "symbol_count, "
                    "created_at FROM news_universe_snapshots ORDER BY id"
                )
            )
            .tuples()
            .all()
        )
    engine.dispose()
    return [tuple(row) for row in schema], [tuple(row) for row in rows]


def test_0004_migrates_marked_0003_legacy_schema_and_preserves_children(
    tmp_path: Path,
) -> None:
    path = tmp_path / "legacy-migration.sqlite3"
    config = _config(path)
    command.upgrade(config, LEGACY_REVISION)
    _replace_with_legacy_schema(path)

    command.upgrade(config, "head")

    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
    with engine.connect() as connection:
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            HEAD_REVISION
        )
        assert connection.execute(
            text("SELECT id, source_state FROM news_universe_snapshots ORDER BY id")
        ).tuples().all() == [
            ("migration-fresh", "latest_screening"),
            ("migration-stale", "previous_success"),
        ]
        assert connection.execute(
            text("SELECT id, universe_id, ticker FROM news_universe_symbols ORDER BY id")
        ).tuples().all() == [
            (101, "migration-fresh", "AAPL"),
            (102, "migration-stale", "MSFT"),
        ]
        assert connection.execute(text("PRAGMA foreign_key_check")).all() == []
    with engine.begin() as connection, pytest.raises(IntegrityError, match="immutable"):
        connection.execute(
            text("UPDATE news_universe_snapshots SET symbol_count = 2 WHERE id = 'migration-fresh'")
        )
    engine.dispose()

    normalized = _universe_state(path)
    command.downgrade(config, LEGACY_REVISION)
    assert _universe_state(path) == normalized
    command.upgrade(config, "head")
    assert _universe_state(path) == normalized


def test_0004_is_structural_noop_for_current_0003_schema(tmp_path: Path) -> None:
    path = tmp_path / "current-migration.sqlite3"
    config = _config(path)
    command.upgrade(config, LEGACY_REVISION)
    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO news_universe_snapshots "
                "(id, screening_id, market_snapshot_id, mode, source_state, symbol_count, "
                "created_at) VALUES ('migration-current', NULL, NULL, 'demo', "
                "'latest_screening', 0, '2026-08-07 13:00:00')"
            )
        )
    engine.dispose()
    current = _universe_state(path)

    command.upgrade(config, "head")
    assert _universe_state(path) == current
    command.downgrade(config, LEGACY_REVISION)
    assert _universe_state(path) == current
    command.upgrade(config, "head")
    assert _universe_state(path) == current

    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
    with engine.connect() as connection:
        assert connection.execute(text("PRAGMA foreign_key_check")).all() == []
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            HEAD_REVISION
        )
    engine.dispose()

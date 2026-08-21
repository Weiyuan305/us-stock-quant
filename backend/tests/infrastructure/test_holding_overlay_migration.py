from __future__ import annotations

from pathlib import Path

from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from alembic import command

BACKEND_ROOT = Path(__file__).resolve().parents[2]
PREVIOUS_REVISION = "20260813_0008"
HEAD_REVISION = "20260821_0016"
TABLES = {
    "holding_instruments",
    "holding_data_snapshots",
    "holding_bars",
    "holding_fundamentals",
    "portfolio_holding_syncs",
    "holding_factor_snapshots",
}


def _config(path: Path) -> Config:
    result = Config(str(BACKEND_ROOT / "alembic.ini"))
    result.set_main_option("sqlalchemy.url", f"sqlite:///{path.resolve()}")
    return result


def test_holding_overlay_upgrade_downgrade_and_reupgrade(tmp_path: Path) -> None:
    path = tmp_path / "holding-overlay.sqlite3"
    migration = _config(path)

    command.upgrade(migration, "head")
    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
    assert TABLES.issubset(inspect(engine).get_table_names())
    with engine.connect() as connection:
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            HEAD_REVISION
        )
        assert connection.execute(text("PRAGMA foreign_key_check")).all() == []
    engine.dispose()

    command.downgrade(migration, PREVIOUS_REVISION)
    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
    assert TABLES.isdisjoint(inspect(engine).get_table_names())
    with engine.connect() as connection:
        assert connection.execute(text("PRAGMA foreign_key_check")).all() == []
    engine.dispose()

    command.upgrade(migration, "head")
    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
    assert TABLES.issubset(inspect(engine).get_table_names())
    with engine.connect() as connection:
        assert connection.execute(text("PRAGMA foreign_key_check")).all() == []
    engine.dispose()


def test_holding_overlay_schema_has_exact_named_uniqueness(tmp_path: Path) -> None:
    path = tmp_path / "holding-overlay-constraints.sqlite3"
    command.upgrade(_config(path), "head")
    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
    inspector = inspect(engine)

    snapshot_uniques = {
        item["name"]: tuple(item["column_names"])
        for item in inspector.get_unique_constraints("holding_data_snapshots")
    }
    sync_uniques = {
        item["name"]: tuple(item["column_names"])
        for item in inspector.get_unique_constraints("portfolio_holding_syncs")
    }
    factor_uniques = {
        item["name"]: tuple(item["column_names"])
        for item in inspector.get_unique_constraints("holding_factor_snapshots")
    }

    assert snapshot_uniques["uq_holding_snapshot_ticker_checksum"] == ("ticker", "checksum")
    assert sync_uniques["uq_portfolio_holding_sync"] == ("portfolio_id", "ticker")
    assert factor_uniques["uq_holding_factor_evidence"] == (
        "base_snapshot_id",
        "ticker",
        "holding_checksum",
    )
    engine.dispose()

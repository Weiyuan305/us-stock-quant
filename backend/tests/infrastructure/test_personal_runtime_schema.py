from __future__ import annotations

from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import inspect, text

from alembic import command
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.personal_runtime_schema_v0017 import (
    PERSONAL_RUNTIME_TABLES,
    assert_personal_runtime_schema_v0017,
)

BACKEND_ROOT = Path(__file__).resolve().parents[2]
HEAD_REVISION = "20260827_0022"


def _config(path: Path) -> Config:
    config = Config(str(BACKEND_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{path.resolve()}")
    return config


def test_0017_installs_exact_personal_runtime_authority(tmp_path: Path) -> None:
    path = tmp_path / "quant.sqlite3"
    command.upgrade(_config(path), "head")
    database = Database.from_path(path)

    assert set(PERSONAL_RUNTIME_TABLES) <= set(inspect(database.engine).get_table_names())
    with database.engine.connect() as connection:
        assert connection.execute(text("PRAGMA foreign_key_check")).all() == []
        assert_personal_runtime_schema_v0017(connection, require_triggers=True)
        revision = connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        assert revision == HEAD_REVISION


def test_receipts_rows_actions_matches_and_backups_are_append_only(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()

    immutable = {
        "market_evidence_receipts",
        "market_evidence_rows",
        "corporate_action_events",
        "corporate_action_matches",
        "runtime_backups",
    }
    with database.engine.connect() as connection:
        triggers = {
            (row[0], row[1])
            for row in connection.execute(
                text("SELECT name, tbl_name FROM sqlite_master WHERE type='trigger' ORDER BY name")
            )
        }
    for table in immutable:
        assert (f"trg_{table}_update_immutable", table) in triggers
        assert (f"trg_{table}_delete_immutable", table) in triggers


def test_startup_rejects_same_name_schema_with_extra_trigger(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    with database.engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TRIGGER hostile_extra AFTER INSERT ON market_evidence_receipts "
            "BEGIN SELECT 1; END"
        )

    with pytest.raises(RuntimeError, match="personal runtime schema mismatch"):
        database.initialize()


def test_0017_downgrade_then_upgrade_is_exact(tmp_path: Path) -> None:
    path = tmp_path / "quant.sqlite3"
    config = _config(path)
    command.upgrade(config, HEAD_REVISION)
    command.downgrade(config, "20260821_0016")
    database = Database.from_path(path)
    assert not set(PERSONAL_RUNTIME_TABLES) & set(inspect(database.engine).get_table_names())
    command.upgrade(config, HEAD_REVISION)
    with database.engine.connect() as connection:
        assert_personal_runtime_schema_v0017(connection, require_triggers=True)

from __future__ import annotations

from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from alembic import command
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.factor_lifecycle_schema_v0028 import (
    TABLES,
    assert_factor_lifecycle_schema_v0028,
)

BACKEND_ROOT = Path(__file__).resolve().parents[2]
HEAD_REVISION = "20260905_0031"


def migration_config(path: Path) -> Config:
    result = Config(str(BACKEND_ROOT / "alembic.ini"))
    result.set_main_option("sqlalchemy.url", f"sqlite:///{path.resolve()}")
    return result


def test_v0028_adds_lifecycle_and_semantic_family_authority(tmp_path: Path) -> None:
    path = tmp_path / "factor-lifecycle.sqlite3"
    migration = migration_config(path)

    command.upgrade(migration, "head")

    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
    with engine.connect() as connection:
        assert TABLES <= set(inspect(connection).get_table_names())
        assert assert_factor_lifecycle_schema_v0028(connection, require_triggers=True) == "current"
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            HEAD_REVISION
        )
    engine.dispose()


def test_v0028_downgrade_removes_only_lifecycle_authority(tmp_path: Path) -> None:
    path = tmp_path / "factor-lifecycle-downgrade.sqlite3"
    migration = migration_config(path)
    command.upgrade(migration, "head")

    command.downgrade(migration, "20260901_0027")

    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
    with engine.connect() as connection:
        assert not TABLES.intersection(inspect(connection).get_table_names())
        assert inspect(connection).has_table("factor_versions")
    engine.dispose()


def test_runtime_rejects_modified_lifecycle_authority(tmp_path: Path) -> None:
    path = tmp_path / "factor-lifecycle-tampered.sqlite3"
    database = Database.from_path(path)
    database.initialize()
    with database.engine.begin() as connection:
        connection.exec_driver_sql("DROP TRIGGER trg_factor_lifecycle_events_update_immutable")
        connection.exec_driver_sql(
            "CREATE TRIGGER trg_factor_lifecycle_events_update_immutable "
            "BEFORE UPDATE ON factor_lifecycle_events BEGIN SELECT 1; END"
        )

    with pytest.raises(RuntimeError, match="factor lifecycle.*trigger"):
        Database.from_path(path).initialize()


def test_runtime_rejects_partial_lifecycle_authority(tmp_path: Path) -> None:
    path = tmp_path / "factor-lifecycle-partial.sqlite3"
    database = Database.from_path(path)
    database.initialize()
    with database.engine.begin() as connection:
        connection.exec_driver_sql("DROP TRIGGER trg_factor_lifecycle_events_delete_immutable")
        connection.exec_driver_sql("DROP TABLE factor_lifecycle_events")

    with pytest.raises(RuntimeError, match="partial factor lifecycle"):
        Database.from_path(path).initialize()

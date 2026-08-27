from __future__ import annotations

from sqlalchemy import inspect, text

from us_stock_quant.cli import _upgrade
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.schema_revision import CURRENT_SCHEMA_REVISION


def test_db_upgrade_stamps_an_audited_runtime_initialized_without_alembic(tmp_path) -> None:  # type: ignore[no-untyped-def]
    runtime = tmp_path / "runtime"
    database = Database.from_path(runtime / "quant.sqlite3")
    database.initialize()
    try:
        assert "alembic_version" not in inspect(database.engine).get_table_names()
    finally:
        database.engine.dispose()

    _upgrade(runtime)

    upgraded = Database.from_path(runtime / "quant.sqlite3")
    try:
        with upgraded.engine.connect() as connection:
            assert connection.scalar(text("SELECT version_num FROM alembic_version")) == (
                CURRENT_SCHEMA_REVISION
            )
        upgraded.initialize()
    finally:
        upgraded.engine.dispose()


def test_db_upgrade_still_builds_a_new_empty_runtime_from_migrations(tmp_path) -> None:  # type: ignore[no-untyped-def]
    runtime = tmp_path / "empty-runtime"

    _upgrade(runtime)

    database = Database.from_path(runtime / "quant.sqlite3")
    try:
        with database.engine.connect() as connection:
            assert connection.scalar(text("SELECT version_num FROM alembic_version")) == (
                CURRENT_SCHEMA_REVISION
            )
        database.initialize()
    finally:
        database.engine.dispose()

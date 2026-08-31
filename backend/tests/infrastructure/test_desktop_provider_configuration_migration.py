from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from alembic import command
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.schema_revision import CURRENT_SCHEMA_REVISION

BACKEND_ROOT = Path(__file__).resolve().parents[2]


def _config(path: Path) -> Config:
    config = Config(str(BACKEND_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{path.resolve()}")
    return config


def test_desktop_configuration_migration_upgrades_0025_and_enforces_unique_keys(tmp_path) -> None:  # type: ignore[no-untyped-def]
    path = tmp_path / "desktop.sqlite3"
    config = _config(path)
    command.upgrade(config, "20260828_0025")
    command.upgrade(config, "head")
    engine = create_engine(f"sqlite:///{path}")
    try:
        inspector = inspect(engine)
        assert {
            "provider_configurations",
            "desktop_settings",
            "onboarding_checkpoints",
        } <= set(inspector.get_table_names())
        with engine.begin() as connection:
            assert connection.scalar(text("SELECT version_num FROM alembic_version")) == (
                CURRENT_SCHEMA_REVISION
            )
            connection.exec_driver_sql(
                "INSERT INTO desktop_settings(setting_key, value_json, updated_at) "
                "VALUES ('currency', '\"USD\"', '2026-08-31 12:00:00')"
            )
            with pytest.raises(IntegrityError):
                connection.exec_driver_sql(
                    "INSERT INTO desktop_settings(setting_key, value_json, updated_at) "
                    "VALUES ('currency', '\"HKD\"', '2026-08-31 12:01:00')"
                )
    finally:
        engine.dispose()

    database = Database.from_path(path)
    try:
        database.initialize()
    finally:
        database.engine.dispose()

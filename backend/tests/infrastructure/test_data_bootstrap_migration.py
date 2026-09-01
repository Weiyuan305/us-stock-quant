from pathlib import Path

from alembic.config import Config
from sqlalchemy import inspect, text

from alembic import command
from us_stock_quant.infrastructure.data_bootstrap_schema_v0023 import TABLES
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.schema_revision import CURRENT_SCHEMA_REVISION

BACKEND_ROOT = Path(__file__).resolve().parents[2]


def _config(path: Path) -> Config:
    config = Config(str(BACKEND_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{path.resolve()}")
    return config


def test_0023_is_head_and_installs_bootstrap_tables_and_triggers(tmp_path: Path) -> None:
    path = tmp_path / "bootstrap.sqlite3"
    command.upgrade(_config(path), "head")
    database = Database.from_path(path)

    assert TABLES <= set(inspect(database.engine).get_table_names())
    with database.engine.connect() as connection:
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == (
            CURRENT_SCHEMA_REVISION
        )
        triggers = {
            row[0]
            for row in connection.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type='trigger'"
            )
        }
        assert {
            "trg_data_source_receipts_update_immutable",
            "trg_data_source_receipts_delete_immutable",
            "trg_data_credit_usage_update_immutable",
            "trg_data_credit_usage_delete_immutable",
        } <= triggers


def test_fresh_initialize_is_idempotent_and_audits_v0023(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "bootstrap.sqlite3")

    database.initialize()
    database.initialize()

    assert TABLES <= set(inspect(database.engine).get_table_names())

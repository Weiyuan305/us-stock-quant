from pathlib import Path

from alembic.config import Config
from sqlalchemy import text

from alembic import command
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.schema_revision import CURRENT_SCHEMA_REVISION

BACKEND_ROOT = Path(__file__).resolve().parents[2]


def _config(path: Path) -> Config:
    config = Config(str(BACKEND_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{path.resolve()}")
    return config


def test_current_head_allows_zero_row_receipts_and_preserves_triggers(tmp_path: Path) -> None:
    path = tmp_path / "empty-receipts.sqlite3"
    command.upgrade(_config(path), "head")
    database = Database.from_path(path)

    with database.engine.connect() as connection:
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == (
            CURRENT_SCHEMA_REVISION
        )
        ddl = connection.scalar(
            text(
                "SELECT sql FROM sqlite_master "
                "WHERE type='table' AND name='data_source_receipts'"
            )
        )
        triggers = {
            row[0]
            for row in connection.exec_driver_sql(
                "SELECT name FROM sqlite_master "
                "WHERE type='trigger' AND tbl_name='data_source_receipts'"
            )
        }
    assert "row_count >= 0" in ddl
    assert triggers == {
        "trg_data_source_receipts_update_immutable",
        "trg_data_source_receipts_delete_immutable",
    }


def test_fresh_database_uses_zero_row_receipt_constraint(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "fresh.sqlite3")
    database.initialize()

    with database.engine.connect() as connection:
        ddl = connection.scalar(
            text(
                "SELECT sql FROM sqlite_master "
                "WHERE type='table' AND name='data_source_receipts'"
            )
        )
    assert "row_count >= 0" in ddl

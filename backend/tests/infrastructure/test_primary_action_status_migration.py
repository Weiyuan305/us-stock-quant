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


def test_current_head_accepts_confirmed_primary_and_keeps_immutable_triggers(
    tmp_path: Path,
) -> None:
    path = tmp_path / "primary-action.sqlite3"
    command.upgrade(_config(path), "head")
    database = Database.from_path(path)

    with database.engine.begin() as connection:
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == (
            CURRENT_SCHEMA_REVISION
        )
        ddl = connection.scalar(
            text(
                "SELECT sql FROM sqlite_master "
                "WHERE type='table' AND name='corporate_action_matches'"
            )
        )
        assert "confirmed_primary" in ddl
        triggers = {
            row[0]
            for row in connection.exec_driver_sql(
                "SELECT name FROM sqlite_master "
                "WHERE type='trigger' AND tbl_name='corporate_action_matches'"
            )
        }
        assert triggers == {
            "trg_corporate_action_matches_update_immutable",
            "trg_corporate_action_matches_delete_immutable",
        }


def test_fresh_database_uses_the_same_confirmed_primary_constraint(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "fresh.sqlite3")
    database.initialize()

    with database.engine.connect() as connection:
        ddl = connection.scalar(
            text(
                "SELECT sql FROM sqlite_master "
                "WHERE type='table' AND name='corporate_action_matches'"
            )
        )
    assert "confirmed_primary" in ddl

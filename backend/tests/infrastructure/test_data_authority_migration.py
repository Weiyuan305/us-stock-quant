from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from alembic import command
from us_stock_quant.infrastructure.data_authority_schema_v0022 import TABLES
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.schema_revision import CURRENT_SCHEMA_REVISION

BACKEND_ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 8, 27, 12, tzinfo=UTC)


def _config(path: Path) -> Config:
    config = Config(str(BACKEND_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{path.resolve()}")
    return config


def test_0022_tables_survive_current_head_and_remain_immutable(tmp_path: Path) -> None:
    path = tmp_path / "authority.sqlite3"
    command.upgrade(_config(path), "head")
    database = Database.from_path(path)

    assert TABLES <= set(inspect(database.engine).get_table_names())
    with database.engine.connect() as connection:
        assert connection.scalar(text("PRAGMA foreign_keys")) == 1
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
            f"trg_{table}_{operation}_immutable"
            for table in TABLES
            for operation in ("update", "delete")
        } <= triggers


def test_0022_rows_reject_update_and_delete(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "authority.sqlite3")
    database.initialize()
    with database.engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO data_license_attestations "
                "(id,provider,usage_scope,terms_url,document_checksum,"
                "private_research_permitted,source,checksum,expires_at,created_at) "
                "VALUES (:id,'alpaca_sip','private_research','https://licenses.example/alpaca',"
                ":document,1,'user_attested',:id,:expiry,:now)"
            ),
            {
                "id": "a" * 64,
                "document": "b" * 64,
                "expiry": datetime(2027, 8, 27, 12, tzinfo=UTC),
                "now": NOW,
            },
        )
        connection.execute(
            text(
                "INSERT INTO data_snapshots "
                "(id,mode,state,latest_session,manifest_json,checksum,active,created_at) "
                "VALUES ('snapshot-1','live','fresh',:session,'{}',:checksum,0,:now)"
            ),
            {"session": date(2026, 8, 27), "checksum": "c" * 64, "now": NOW},
        )
        connection.execute(
            text(
                "INSERT INTO data_usage_authorities "
                "(id,provider,dataset,license_attestation_id,permissions_json,checksum,"
                "created_at) VALUES (:id,'alpaca_sip','us_equity_daily_bars',:license,"
                "'[\"live_decision\"]',:id,:now)"
            ),
            {"id": "d" * 64, "license": "a" * 64, "now": NOW},
        )
        connection.execute(
            text(
                "INSERT INTO data_authority_manifests "
                "(id,snapshot_id,purpose,as_of,universe_checksum,manifest_json,checksum,"
                "created_at) VALUES (:id,'snapshot-1','live_decision',:now,:universe,'{}',"
                ":id,:now)"
            ),
            {"id": "e" * 64, "now": NOW, "universe": "f" * 64},
        )
        connection.execute(
            text(
                "INSERT INTO data_authority_sources "
                "(id,manifest_id,usage_authority_id,provider,dataset,source_json,checksum) "
                "VALUES (:id,:manifest,:authority,'alpaca_sip','us_equity_daily_bars','{}',:id)"
            ),
            {"id": "1" * 64, "manifest": "e" * 64, "authority": "d" * 64},
        )

    for table in sorted(TABLES):
        with pytest.raises(IntegrityError, match=f"{table} is immutable"):
            with database.engine.begin() as connection:
                connection.exec_driver_sql(f"UPDATE {table} SET id=id")
        with pytest.raises(IntegrityError, match=f"{table} is immutable"):
            with database.engine.begin() as connection:
                connection.exec_driver_sql(f"DELETE FROM {table}")

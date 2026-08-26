from __future__ import annotations

from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from alembic import command
from us_stock_quant.infrastructure.database import Database

BACKEND_ROOT = Path(__file__).resolve().parents[2]


def _config(path: Path) -> Config:
    config = Config(str(BACKEND_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{path.resolve()}")
    return config


def test_head_migration_installs_account_readiness_and_execution_authorities(
    tmp_path: Path,
) -> None:
    path = tmp_path / "quant.sqlite3"
    command.upgrade(_config(path), "head")
    database = Database.from_path(path)
    tables = set(inspect(database.engine).get_table_names())

    assert {
        "decision_readiness_assessments",
        "today_decision_readiness_links",
        "investment_accounts",
        "account_transactions",
        "transaction_imports",
        "account_daily_snapshots",
        "execution_profiles",
        "account_active_execution_profiles",
    } <= tables
    with database.engine.connect() as connection:
        assert connection.execute(text("PRAGMA foreign_key_check")).all() == []
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            "20260826_0020"
        )


def test_financial_evidence_tables_are_append_only(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    now = "2026-08-26 00:00:00+00:00"
    with database.engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO investment_accounts "
                "(id,name,currency,portfolio_id,activated_at,created_at) "
                "VALUES ('account-1','Primary','USD',NULL,:now,:now)"
            ),
            {"now": now},
        )
        connection.execute(
            text(
                "INSERT INTO account_transactions "
                "(id,account_id,sequence,occurred_at,type,currency,amount,idempotency_key,"
                "metadata_json,created_at) VALUES "
                "('tx-1','account-1',1,:now,'opening_cash','USD','1000','key-1','{}',:now)"
            ),
            {"now": now},
        )
    with pytest.raises(IntegrityError, match="immutable"):
        with database.engine.begin() as connection:
            connection.execute(
                text("UPDATE account_transactions SET amount='2000' WHERE id='tx-1'")
            )
    with pytest.raises(IntegrityError, match="immutable"):
        with database.engine.begin() as connection:
            connection.execute(text("DELETE FROM account_transactions WHERE id='tx-1'"))


def test_execution_profile_versions_are_immutable_but_active_pointer_can_move(
    tmp_path: Path,
) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    now = "2026-08-26 00:00:00+00:00"
    with database.engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO investment_accounts "
                "(id,name,currency,portfolio_id,activated_at,created_at) "
                "VALUES ('account-1','Primary','USD',NULL,:now,:now)"
            ),
            {"now": now},
        )
        for version in (1, 2):
            connection.execute(
                text(
                    "INSERT INTO execution_profiles "
                    "(id,account_id,version,share_mode,quantity_increment,"
                    "minimum_order_notional,cash_buffer_ratio,rebalance_band_ratio,fee_fixed,"
                    "fee_rate,allow_unsettled_sale_proceeds,checksum,created_at) VALUES "
                    "(:id,'account-1',:version,'whole','1','5','0.05','0.01','0','0',0,"
                    ":checksum,:now)"
                ),
                {
                    "id": f"profile-{version}",
                    "version": version,
                    "checksum": str(version) * 64,
                    "now": now,
                },
            )
        connection.execute(
            text(
                "INSERT INTO account_active_execution_profiles "
                "(account_id,profile_id,updated_at) VALUES ('account-1','profile-1',:now)"
            ),
            {"now": now},
        )
        connection.execute(
            text(
                "UPDATE account_active_execution_profiles SET profile_id='profile-2' "
                "WHERE account_id='account-1'"
            )
        )
    with pytest.raises(IntegrityError, match="immutable"):
        with database.engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE execution_profiles SET minimum_order_notional='10' "
                    "WHERE id='profile-1'"
                )
            )

from __future__ import annotations

from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from alembic import command
from us_stock_quant.infrastructure.database import Database

BACKEND_ROOT = Path(__file__).resolve().parents[2]
PREVIOUS_REVISION = "20260820_0015"
HEAD_REVISION = "20260828_0025"


def _config(path: Path) -> Config:
    result = Config(str(BACKEND_ROOT / "alembic.ini"))
    result.set_main_option("sqlalchemy.url", f"sqlite:///{path.resolve()}")
    return result


def _seed_live_identity(connection) -> None:  # type: ignore[no-untyped-def]
    connection.exec_driver_sql(
        "INSERT INTO data_snapshots "
        "(id,mode,state,latest_session,manifest_json,checksum,active,created_at) "
        "VALUES ('decision-snapshot','live','fresh','2026-08-21','{}','decision-snapshot',"
        "0,'2026-08-21 20:00:00')"
    )
    for suffix, cash in (("a", 100_000), ("b", 200_000)):
        connection.exec_driver_sql(
            "INSERT INTO portfolios "
            "(id,name,mode,cash_balance_cents,created_at,updated_at) VALUES "
            f"('portfolio-{suffix}','Portfolio {suffix.upper()}','live',{cash},"
            "'2026-08-21 20:00:00','2026-08-21 20:00:00')"
        )


def _insert_v2(connection, *, suffix: str) -> None:  # type: ignore[no-untyped-def]
    connection.execute(
        text(
            "INSERT INTO today_decisions "
            "(id,snapshot_id,strategy_version_id,mode,session,decision_json,checksum,created_at,"
            "schema_version,portfolio_id,portfolio_checksum,capital_evidence_checksum) VALUES "
            "(:id,'decision-snapshot','strategy-price-baseline-v2','live','2026-08-21',"
            ":decision_json,:checksum,'2026-08-21 20:05:00',2,:portfolio_id,"
            ":portfolio_checksum,:capital_checksum)"
        ),
        {
            "id": f"today-v2-{suffix}",
            "decision_json": '{"schema_version":2}',
            "checksum": f"{suffix}" * 64,
            "portfolio_id": f"portfolio-{suffix}",
            "portfolio_checksum": chr(ord("c") + ord(suffix) - ord("a")) * 64,
            "capital_checksum": "e" * 64,
        },
    )


def test_0016_preserves_v1_and_accepts_distinct_portfolio_bound_v2_rows(
    tmp_path: Path,
) -> None:
    path = tmp_path / "unified-company.sqlite3"
    migration = _config(path)
    command.upgrade(migration, "head")
    command.downgrade(migration, PREVIOUS_REVISION)
    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
    with engine.begin() as connection:
        _seed_live_identity(connection)
        connection.exec_driver_sql(
            "INSERT INTO today_decisions "
            "(id,snapshot_id,strategy_version_id,mode,session,decision_json,checksum,created_at) "
            "VALUES ('today-v1','decision-snapshot','strategy-price-baseline-v2','live',"
            "'2026-08-21','{\"actions\":[],\"manual_execution\":true}','v1-checksum',"
            "'2026-08-21 20:01:00')"
        )
    engine.dispose()

    command.upgrade(migration, "head")
    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
    assert {column["name"] for column in inspect(engine).get_columns("today_decisions")} >= {
        "schema_version",
        "portfolio_id",
        "portfolio_checksum",
        "capital_evidence_checksum",
    }
    with engine.begin() as connection:
        assert connection.execute(
            text(
                "SELECT schema_version,portfolio_id,portfolio_checksum,"
                "capital_evidence_checksum FROM today_decisions WHERE id='today-v1'"
            )
        ).one() == (1, None, None, None)
        _insert_v2(connection, suffix="a")
        _insert_v2(connection, suffix="b")
        assert (
            connection.execute(
                text("SELECT COUNT(*) FROM today_decisions WHERE schema_version=2")
            ).scalar_one()
            == 2
        )
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            HEAD_REVISION
        )
    engine.dispose()


def test_0016_rejects_partial_v2_identity_and_all_mutation(tmp_path: Path) -> None:
    path = tmp_path / "unified-company-guards.sqlite3"
    command.upgrade(_config(path), "head")
    database = Database.from_path(path)
    database.initialize()
    with database.engine.begin() as connection:
        _seed_live_identity(connection)
        with pytest.raises(IntegrityError):
            connection.exec_driver_sql(
                "INSERT INTO today_decisions "
                "(id,snapshot_id,strategy_version_id,mode,session,decision_json,checksum,"
                "created_at,schema_version,portfolio_id,portfolio_checksum,"
                "capital_evidence_checksum) VALUES "
                "('partial','decision-snapshot','strategy-price-baseline-v2','live',"
                "'2026-08-21','{}','partial','2026-08-21',2,NULL,'c','e')"
            )
        _insert_v2(connection, suffix="a")

    for statement in (
        "UPDATE today_decisions SET session='2026-08-22' WHERE id='today-v2-a'",
        "DELETE FROM today_decisions WHERE id='today-v2-a'",
    ):
        with (
            database.engine.begin() as connection,
            pytest.raises(IntegrityError, match="immutable"),
        ):
            connection.exec_driver_sql(statement)


def test_0016_downgrade_refuses_to_discard_v2_rows(tmp_path: Path) -> None:
    path = tmp_path / "unified-company-downgrade.sqlite3"
    migration = _config(path)
    command.upgrade(migration, "head")
    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
    with engine.begin() as connection:
        _seed_live_identity(connection)
        _insert_v2(connection, suffix="a")
    engine.dispose()

    with pytest.raises(RuntimeError, match="v2 today decisions"):
        command.downgrade(migration, PREVIOUS_REVISION)

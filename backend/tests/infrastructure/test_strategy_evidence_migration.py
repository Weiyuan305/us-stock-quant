from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from alembic import command

BACKEND_ROOT = Path(__file__).resolve().parents[2]
PREVIOUS_REVISION = "20260811_0005"
HEAD_REVISION = "20260818_0013"


def config(path: Path) -> Config:
    result = Config(str(BACKEND_ROOT / "alembic.ini"))
    result.set_main_option("sqlalchemy.url", f"sqlite:///{path.resolve()}")
    return result


def test_strategy_evidence_migration_is_one_to_one_unique_and_immutable(
    tmp_path: Path,
) -> None:
    path = tmp_path / "evidence.sqlite3"
    migration = config(path)
    command.upgrade(migration, "head")
    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)

    inspector = inspect(engine)
    assert inspector.get_pk_constraint("strategy_evidence")["constrained_columns"] == [
        "backtest_id"
    ]
    assert inspector.get_foreign_keys("strategy_evidence")[0]["options"] == {"ondelete": "RESTRICT"}
    assert {item["name"] for item in inspector.get_unique_constraints("strategy_evidence")} == {
        "uq_strategy_evidence_checksum"
    }
    with engine.begin() as connection:
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            HEAD_REVISION
        )
        connection.execute(
            text(
                "INSERT INTO data_snapshots "
                "(id, mode, state, latest_session, manifest_json, checksum, active, created_at) "
                "VALUES ('snapshot', 'demo', 'fresh', '2026-08-05', '{}', 'snapshot-sha', 1, "
                "'2026-08-05 00:00:00')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO backtests "
                "(id, snapshot_id, mode, strategy, parameters_json, metrics_json, checksum, "
                "created_at) VALUES ('backtest', 'snapshot', 'demo', 'price-baseline-v2', "
                "'{}', '{}', 'backtest-sha', '2026-08-05 00:00:00')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO strategy_evidence "
                "(backtest_id, mode, strategy, status, evidence_json, checksum, created_at) "
                "VALUES ('backtest', 'demo', 'price-baseline-v2', 'research_only', '{}', "
                "'evidence-sha', '2026-08-05 00:00:00')"
            )
        )
    with engine.begin() as connection, pytest.raises(IntegrityError, match="immutable"):
        connection.execute(
            text(
                "UPDATE strategy_evidence SET status = 'paper_ready' WHERE backtest_id = 'backtest'"
            )
        )
    with engine.begin() as connection, pytest.raises(IntegrityError, match="immutable"):
        connection.execute(text("DELETE FROM strategy_evidence WHERE backtest_id = 'backtest'"))
    engine.dispose()

    command.downgrade(migration, PREVIOUS_REVISION)
    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
    assert not inspect(engine).has_table("strategy_evidence")
    engine.dispose()
    command.upgrade(migration, "head")
    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
    assert inspect(engine).has_table("strategy_evidence")
    engine.dispose()

from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from alembic import command

BACKEND_ROOT = Path(__file__).resolve().parents[2]
PREVIOUS_REVISION = "20260813_0006"
HEAD_REVISION = "20260813_0007"


def config(path: Path) -> Config:
    result = Config(str(BACKEND_ROOT / "alembic.ini"))
    result.set_main_option("sqlalchemy.url", f"sqlite:///{path.resolve()}")
    return result


def test_signal_outcome_evidence_migrates_existing_rows_and_stays_immutable(
    tmp_path: Path,
) -> None:
    path = tmp_path / "signal-outcomes.sqlite3"
    migration = config(path)
    command.upgrade(migration, PREVIOUS_REVISION)
    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO data_snapshots "
                "(id, mode, state, latest_session, manifest_json, checksum, active, created_at) "
                "VALUES ('snapshot', 'live', 'fresh', '2026-08-05', '{}', 'snapshot-sha', 1, "
                "'2026-08-05 00:00:00')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO signal_batches "
                "(id, batch_key, strategy, session, snapshot_id, mode, parameters_checksum, "
                "created_at) VALUES ('batch', 'key', 'price-baseline-v2', '2026-08-05', "
                "'snapshot', 'live', 'parameters-sha', '2026-08-05 00:00:00')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO signals "
                "(id, batch_id, ticker, rank, score, action, reasons_json) "
                "VALUES ('signal', 'batch', 'AAPL', 1, 90, 'add', '[]')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO signal_outcomes "
                "(id, signal_id, horizon, outcome_session, return_value, created_at) "
                "VALUES ('outcome', 'signal', 1, '2026-08-06', 0.01, "
                "'2026-08-06 00:00:00')"
            )
        )
    engine.dispose()

    command.upgrade(migration, "head")

    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
    inspector = inspect(engine)
    signal_columns = {column["name"] for column in inspector.get_columns("signals")}
    outcome_columns = {column["name"] for column in inspector.get_columns("signal_outcomes")}
    assert "reference_price" in signal_columns
    assert "benchmark_return" in outcome_columns
    assert "snapshot_id" in outcome_columns
    with engine.begin() as connection:
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            HEAD_REVISION
        )
        assert (
            connection.execute(
                text("SELECT reference_price FROM signals WHERE id='signal'")
            ).scalar_one_or_none()
            is None
        )
        assert (
            connection.execute(
                text("SELECT benchmark_return FROM signal_outcomes WHERE id='outcome'")
            ).scalar_one_or_none()
            is None
        )
        connection.execute(
            text(
                "INSERT INTO signals "
                "(id, batch_id, ticker, rank, score, action, reasons_json, reference_price) "
                "VALUES ('signal-2', 'batch', 'MSFT', 2, 80, 'add', '[]', 400.0)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO signal_outcomes "
                "(id, signal_id, horizon, outcome_session, return_value, benchmark_return, "
                "snapshot_id, created_at) VALUES ('outcome-2', 'signal-2', 1, '2026-08-06', "
                "0.02, 0.01, 'snapshot', '2026-08-06 00:00:00')"
            )
        )
    with engine.begin() as connection, pytest.raises(IntegrityError, match="immutable"):
        connection.execute(text("UPDATE signals SET reference_price=401 WHERE id='signal-2'"))
    with engine.begin() as connection, pytest.raises(IntegrityError, match="immutable"):
        connection.execute(
            text("UPDATE signal_outcomes SET benchmark_return=0.02 WHERE id='outcome-2'")
        )
    engine.dispose()

    command.downgrade(migration, PREVIOUS_REVISION)
    downgraded = create_engine(f"sqlite:///{path.resolve()}", future=True)
    assert "reference_price" not in {
        column["name"] for column in inspect(downgraded).get_columns("signals")
    }
    assert "benchmark_return" not in {
        column["name"] for column in inspect(downgraded).get_columns("signal_outcomes")
    }
    assert "snapshot_id" not in {
        column["name"] for column in inspect(downgraded).get_columns("signal_outcomes")
    }
    downgraded.dispose()

    command.upgrade(migration, "head")
    reupgraded = create_engine(f"sqlite:///{path.resolve()}", future=True)
    with reupgraded.connect() as connection:
        assert connection.execute(text("PRAGMA foreign_key_check")).all() == []
    reupgraded.dispose()

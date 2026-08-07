from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from us_stock_quant.domain.models import DataMode, DataState, SnapshotRef
from us_stock_quant.domain.signals import ExperimentManifest
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.repositories import (
    MarketAlertRecord,
    MarketAlertRepository,
    UnitOfWork,
)


def test_experiment_and_signal_tables_reject_update_and_delete(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    manifest = ExperimentManifest.create(
        id="exp-1",
        name="Baseline",
        git_commit="abc123",
        snapshot_id="snapshot-1",
        mode=DataMode.DEMO,
        parameters={"cost_bps": 15},
        metrics={"cagr": 0.1},
        created_at=datetime(2026, 8, 5, 21, tzinfo=UTC),
    )

    with UnitOfWork(database) as unit:
        unit.snapshots.add(
            SnapshotRef("snapshot-1", DataMode.DEMO, date(2026, 8, 5), DataState.FRESH),
            {},
            "checksum",
            active=True,
        )
        unit.research.add_experiment(manifest)
        unit.commit()

    with pytest.raises(IntegrityError, match="immutable"):
        with database.engine.begin() as connection:
            connection.execute(text("UPDATE experiments SET name = 'Changed' WHERE id = 'exp-1'"))

    with pytest.raises(IntegrityError, match="immutable"):
        with database.engine.begin() as connection:
            connection.execute(text("DELETE FROM experiments WHERE id = 'exp-1'"))


def test_signal_outcome_is_unique_per_signal_and_horizon(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    now = datetime(2026, 8, 5, 21, tzinfo=UTC)

    with database.engine.begin() as connection:
        connection.execute(
            text(
                """INSERT INTO data_snapshots
                (id, mode, state, latest_session, manifest_json, checksum, active, created_at)
                VALUES ('snap', 'demo', 'fresh', '2026-08-05', '{}', 'c', 1, :now)"""
            ),
            {"now": now},
        )
        connection.execute(
            text(
                """INSERT INTO signal_batches
                (id, batch_key, strategy, session, snapshot_id, mode,
                 parameters_checksum, created_at)
                VALUES ('b1', 'k1', 's', '2026-08-05', 'snap', 'demo', 'c', :now)"""
            ),
            {"now": now},
        )
        connection.execute(
            text(
                """INSERT INTO signals
                (id, batch_id, ticker, rank, score, action, reasons_json)
                VALUES ('s1', 'b1', 'AAPL', 1, 90, 'add', '[]')"""
            )
        )
        connection.execute(
            text(
                """INSERT INTO signal_outcomes
                (id, signal_id, horizon, outcome_session, return_value, created_at)
                VALUES ('o1', 's1', 5, '2026-08-12', 0.03, :now)"""
            ),
            {"now": now},
        )

    with pytest.raises(IntegrityError):
        with database.engine.begin() as connection:
            connection.execute(
                text(
                    """INSERT INTO signal_outcomes
                    (id, signal_id, horizon, outcome_session, return_value, created_at)
                    VALUES ('o2', 's1', 5, '2026-08-13', 0.04, :now)"""
                ),
                {"now": now},
            )


def test_market_alert_payload_is_append_only_but_may_be_resolved(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    created_at = datetime(2026, 8, 7, 14, 30, tzinfo=UTC)
    repository = MarketAlertRepository(database)
    repository.add(
        MarketAlertRecord(
            id="alert-1",
            ticker="AAPL",
            kind="daily_drop",
            severity="warning",
            message="AAPL crossed the configured daily-drop threshold.",
            threshold={"daily_return_lte": -0.05},
            quote={"price": 190.0},
            provider="alpaca",
            market_timestamp=created_at,
            created_at=created_at,
        )
    )
    repository.resolve("alert-1", created_at)

    with pytest.raises(IntegrityError, match="immutable"):
        with database.engine.begin() as connection:
            connection.execute(
                text("UPDATE market_alerts SET message='changed' WHERE id='alert-1'")
            )

    with pytest.raises(IntegrityError, match="immutable"):
        with database.engine.begin() as connection:
            connection.execute(text("DELETE FROM market_alerts WHERE id='alert-1'"))

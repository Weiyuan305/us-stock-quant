from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from us_stock_quant.domain.errors import ModeMismatchError
from us_stock_quant.domain.models import DataMode, DataState, SnapshotRef
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.repositories import ScreeningRecord, UnitOfWork


def test_snapshot_and_screening_round_trip_is_stable(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    snapshot = SnapshotRef("snapshot-1", DataMode.DEMO, date(2026, 8, 5), DataState.FRESH)
    screening = ScreeningRecord(
        id="screen-1",
        snapshot_id=snapshot.id,
        mode=DataMode.DEMO,
        session=date(2026, 8, 5),
        strategy="current-multifactor-v1",
        payload={"rows": [{"ticker": "AAPL", "rank": 1}]},
        idempotency_key="screen-key-1",
        created_at=datetime(2026, 8, 5, 21, tzinfo=UTC),
    )

    with UnitOfWork(database) as unit:
        unit.snapshots.add(snapshot, {"source": "demo"}, "checksum-1", active=True)
        unit.screenings.add(screening)
        unit.commit()

    with UnitOfWork(database) as unit:
        assert unit.snapshots.get_active(DataMode.DEMO) == snapshot
        assert unit.screenings.get("screen-1") == screening
        assert unit.screenings.list(limit=10) == [screening]


def test_repository_rejects_demo_live_cross_mode_join(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    live_snapshot = SnapshotRef("live-1", DataMode.LIVE, date(2026, 8, 5), DataState.FRESH)
    demo_screening = ScreeningRecord(
        "screen-1",
        live_snapshot.id,
        DataMode.DEMO,
        date(2026, 8, 5),
        "current-multifactor-v1",
        {},
        "key",
        datetime(2026, 8, 5, 21, tzinfo=UTC),
    )

    with UnitOfWork(database) as unit:
        unit.snapshots.add(live_snapshot, {}, "checksum", active=True)
        unit.commit()

    with UnitOfWork(database) as unit, pytest.raises(ModeMismatchError):
        unit.screenings.add(demo_screening)

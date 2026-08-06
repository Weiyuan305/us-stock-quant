from datetime import date
from pathlib import Path

import pytest

from us_stock_quant.application.container import Container
from us_stock_quant.domain.errors import ModeMismatchError, StaleDataError
from us_stock_quant.domain.models import DataMode, DataState, SnapshotRef


def test_demo_seed_and_screening_are_deterministic_and_idempotent(tmp_path: Path) -> None:
    container = Container.for_demo(tmp_path)
    first_snapshot = container.data.ensure_demo()
    second_snapshot = container.data.ensure_demo()
    first_screen = container.screenings.create(DataMode.DEMO)
    second_screen = container.screenings.create(DataMode.DEMO)

    assert first_snapshot == second_snapshot
    assert first_screen["id"] == second_screen["id"]
    assert first_screen["eligible_count"] >= 40
    assert sum(row["status"] == "candidate" for row in first_screen["rows"]) == 20


def test_stale_snapshot_cannot_generate_screening(tmp_path: Path) -> None:
    container = Container.for_demo(tmp_path)
    container.data.ensure_demo()
    with container.unit_of_work() as unit:
        unit.snapshots.add(
            SnapshotRef("stale-1", DataMode.LIVE, date(2026, 7, 31), DataState.STALE),
            {"files": {}},
            "checksum",
            active=True,
        )
        unit.commit()

    with pytest.raises(StaleDataError):
        container.screenings.create(DataMode.LIVE)


def test_service_rejects_mode_mismatch(tmp_path: Path) -> None:
    container = Container.for_demo(tmp_path)
    container.data.ensure_demo()

    with pytest.raises(ModeMismatchError):
        container.data.read_frame("bars", DataMode.LIVE)

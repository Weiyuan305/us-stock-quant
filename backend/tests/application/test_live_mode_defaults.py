from __future__ import annotations

from types import SimpleNamespace

import pytest

from us_stock_quant.application import services
from us_stock_quant.application.services import DataService
from us_stock_quant.domain.models import DataMode, DataState, SnapshotRef


def test_unqualified_snapshot_selection_prefers_live_over_retained_demo(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    live = SnapshotRef("live-current", DataMode.LIVE, "2026-08-08", DataState.FRESH)
    demo = SnapshotRef("demo-retained", DataMode.DEMO, "2026-08-08", DataState.FRESH)
    observed: list[DataMode] = []

    class Snapshots:
        def get_active(self, mode: DataMode) -> SnapshotRef | None:
            observed.append(mode)
            return {DataMode.LIVE: live, DataMode.DEMO: demo}[mode]

    class FakeUnitOfWork:
        def __init__(self, _database: object) -> None:
            self.snapshots = Snapshots()

        def __enter__(self) -> FakeUnitOfWork:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    monkeypatch.setattr(services, "UnitOfWork", FakeUnitOfWork)
    service = object.__new__(DataService)
    service.database = SimpleNamespace()

    assert service.active_snapshot() == live
    assert observed == [DataMode.LIVE]


def test_unqualified_snapshot_selection_never_falls_back_to_demo(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    demo = SnapshotRef("demo-retained", DataMode.DEMO, "2026-08-08", DataState.FRESH)
    observed: list[DataMode] = []

    class Snapshots:
        def get_active(self, mode: DataMode) -> SnapshotRef | None:
            observed.append(mode)
            return demo if mode is DataMode.DEMO else None

    class FakeUnitOfWork:
        def __init__(self, _database: object) -> None:
            self.snapshots = Snapshots()

        def __enter__(self) -> FakeUnitOfWork:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    monkeypatch.setattr(services, "UnitOfWork", FakeUnitOfWork)
    service = object.__new__(DataService)
    service.database = SimpleNamespace()

    with pytest.raises(KeyError, match="^'active_snapshot'$"):
        service.active_snapshot()
    assert observed == [DataMode.LIVE]

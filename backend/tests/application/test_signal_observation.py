from __future__ import annotations

from datetime import date
from pathlib import Path

import exchange_calendars
import numpy as np
import pandas as pd
from sqlalchemy import func, select

from us_stock_quant.application.services import BacktestService
from us_stock_quant.application.signal_observation import (
    LiveResearchRefreshService,
    SignalObservationService,
)
from us_stock_quant.domain.models import DataMode, DataState, SnapshotRef
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.domain.universe_history import membership_frame
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import SignalBatchORM, SignalORM, SignalOutcomeORM
from us_stock_quant.infrastructure.repositories import UnitOfWork


class FrameData:
    def __init__(self, snapshot: SnapshotRef, frames: dict[str, pd.DataFrame]) -> None:
        self.snapshot = snapshot
        self.frames = frames

    def active_snapshot(self, mode: DataMode) -> SnapshotRef:
        assert mode is DataMode.LIVE
        return self.snapshot

    def read_frame(self, name: str, mode: DataMode) -> pd.DataFrame:
        assert mode is DataMode.LIVE
        return self.frames[name].copy()


def _sessions(start: str, end: str) -> list[date]:
    calendar = exchange_calendars.get_calendar("XNYS")
    return [item.date() for item in calendar.sessions_in_range(start, end)]


def _frames(end: str = "2026-07-31") -> dict[str, pd.DataFrame]:
    sessions = _sessions("2025-04-01", end)
    rows: list[dict[str, object]] = []
    for ticker, drift, sector in (("AAPL", 0.001, "Technology"), ("MSFT", 0.0005, "Technology")):
        closes = 100 * np.cumprod(np.full(len(sessions), 1 + drift))
        rows.extend(
            {
                "session": session,
                "ticker": ticker,
                "adjusted_open": float(closes[index] * 0.999),
                "adjusted_close": float(closes[index]),
                "sector": sector,
            }
            for index, session in enumerate(sessions)
        )
    benchmark = 100 * np.cumprod(np.full(len(sessions), 1.0003))
    return {
        "bars": pd.DataFrame(rows),
        "market": pd.DataFrame({"session": sessions, "series": "SPY", "value": benchmark}),
        "universe_history": membership_frame(
            {sessions[0]: {"AAPL", "MSFT"}},
            source="test",
            version="v1",
            checksum=canonical_checksum({"source": "test", "version": "v1"}),
        ),
    }


def _add_snapshot(database: Database, snapshot: SnapshotRef) -> None:
    with UnitOfWork(database) as unit:
        unit.snapshots.add(snapshot, {}, f"checksum-{snapshot.id}", active=True)
        unit.commit()


def test_month_end_baseline_signal_is_immutable_and_idempotent(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    snapshot = SnapshotRef("snapshot-july", DataMode.LIVE, date(2026, 7, 31), DataState.FRESH)
    _add_snapshot(database, snapshot)
    service = SignalObservationService(database, FrameData(snapshot, _frames()), target_size=2)

    first = service.generate(DataMode.LIVE)
    second = service.generate(DataMode.LIVE)

    assert first is not None
    assert second == first
    with database.session_factory() as session:
        batch = session.scalar(select(SignalBatchORM))
        assert batch is not None
        assert batch.strategy == "price-baseline-v2"
        signals = session.scalars(select(SignalORM).order_by(SignalORM.rank)).all()
        assert len(signals) == 2
        assert all(signal.reference_price is not None for signal in signals)


def test_non_month_end_session_does_not_create_baseline_signal(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    snapshot = SnapshotRef("snapshot-midmonth", DataMode.LIVE, date(2026, 8, 12), DataState.FRESH)
    _add_snapshot(database, snapshot)
    service = SignalObservationService(
        database, FrameData(snapshot, _frames("2026-08-12")), target_size=2
    )

    assert service.generate(DataMode.LIVE) is None
    with database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(SignalBatchORM)) == 0


def test_due_outcomes_use_exact_future_sessions_and_settlement_snapshot(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    july = SnapshotRef("snapshot-july", DataMode.LIVE, date(2026, 7, 31), DataState.FRESH)
    _add_snapshot(database, july)
    data = FrameData(july, _frames())
    service = SignalObservationService(database, data, target_size=2)
    assert service.generate(DataMode.LIVE) is not None

    august = SnapshotRef("snapshot-august", DataMode.LIVE, date(2026, 8, 31), DataState.FRESH)
    _add_snapshot(database, august)
    data.snapshot = august
    data.frames = _frames("2026-08-31")

    assert service.settle_due(DataMode.LIVE) == 6
    assert service.settle_due(DataMode.LIVE) == 0
    with database.session_factory() as session:
        outcomes = session.scalars(
            select(SignalOutcomeORM).order_by(SignalOutcomeORM.signal_id, SignalOutcomeORM.horizon)
        ).all()
        assert {item.horizon for item in outcomes} == {1, 5, 20}
        assert all(item.snapshot_id == august.id for item in outcomes)
        assert all(item.benchmark_return is not None for item in outcomes)
        expected_sessions = _sessions("2026-08-03", "2026-08-31")
        assert {item.outcome_session for item in outcomes if item.horizon == 1} == {
            expected_sessions[0]
        }
        assert {item.outcome_session for item in outcomes if item.horizon == 20} == {
            expected_sessions[19]
        }


def test_incomplete_ticker_coverage_does_not_count_as_mature_batch(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    july = SnapshotRef("snapshot-july", DataMode.LIVE, date(2026, 7, 31), DataState.FRESH)
    _add_snapshot(database, july)
    data = FrameData(july, _frames())
    service = SignalObservationService(database, data, target_size=2)
    assert service.generate(DataMode.LIVE) is not None
    august = SnapshotRef("snapshot-august", DataMode.LIVE, date(2026, 8, 31), DataState.FRESH)
    _add_snapshot(database, august)
    data.snapshot = august
    data.frames = _frames("2026-08-31")
    twentieth = _sessions("2026-08-03", "2026-08-31")[19]
    bars = data.frames["bars"]
    data.frames["bars"] = bars[~((bars["ticker"] == "MSFT") & (bars["session"] == twentieth))]

    assert service.settle_due(DataMode.LIVE) == 5
    backtests = BacktestService(database, data)  # type: ignore[arg-type]
    assert backtests._mature_signal_batches(DataMode.LIVE) == 0


def test_live_refresh_runs_screening_settlement_then_signal_generation() -> None:
    calls: list[str] = []
    snapshot = SnapshotRef("snapshot", DataMode.LIVE, date(2026, 8, 31), DataState.FRESH)

    class Data:
        def refresh_live(self, *, years: int) -> SnapshotRef:
            calls.append(f"refresh:{years}")
            return snapshot

    class Screenings:
        def create(self, mode: DataMode) -> None:
            calls.append(f"screen:{mode.value}")

    class Observations:
        def settle_due(self, mode: DataMode) -> int:
            calls.append(f"settle:{mode.value}")
            return 1

        def generate(self, mode: DataMode) -> str:
            calls.append(f"generate:{mode.value}")
            return "signals"

    service = LiveResearchRefreshService(Data(), Screenings(), Observations())

    assert service.run(years=2) == snapshot
    assert calls == ["refresh:2", "screen:live", "settle:live", "generate:live"]

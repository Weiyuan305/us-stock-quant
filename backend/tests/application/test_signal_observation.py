from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

import exchange_calendars
import numpy as np
import pandas as pd
import pytest
from sqlalchemy import func, select

from us_stock_quant.application.services import BacktestService, DataService
from us_stock_quant.application.signal_observation import (
    LiveResearchRefreshService,
    SignalObservationService,
)
from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.models import DataMode, DataState, SnapshotRef
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.domain.universe_history import membership_frame
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.factor_research_schema_v0011 import BASELINE_ID
from us_stock_quant.infrastructure.orm import SignalBatchORM, SignalORM, SignalOutcomeORM
from us_stock_quant.infrastructure.repositories import UnitOfWork
from us_stock_quant.infrastructure.snapshot_store import SnapshotStore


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


def test_production_live_signal_batch_carries_exact_active_strategy_version(
    tmp_path: Path,
) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    snapshot = SnapshotRef("snapshot-versioned", DataMode.LIVE, date(2026, 7, 31), DataState.FRESH)
    _add_snapshot(database, snapshot)
    service = SignalObservationService(database, FrameData(snapshot, _frames()))

    batch_id = service.generate(DataMode.LIVE)

    assert batch_id is not None
    with database.session_factory() as session:
        batch = session.get(SignalBatchORM, batch_id)
        assert batch is not None
        assert batch.strategy == "formal-versioned-v1"
        assert batch.strategy_version_id == BASELINE_ID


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
        assert all(item.reference_price is not None for item in outcomes)
        expected_sessions = _sessions("2026-08-03", "2026-08-31")
        assert {item.outcome_session for item in outcomes if item.horizon == 1} == {
            expected_sessions[0]
        }
        assert {item.outcome_session for item in outcomes if item.horizon == 20} == {
            expected_sessions[19]
        }


def test_missing_exact_exchange_session_never_shifts_a_horizon(tmp_path: Path) -> None:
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
    exact_fifth = _sessions("2026-08-03", "2026-08-31")[4]
    data.frames["bars"] = data.frames["bars"][data.frames["bars"]["session"] != exact_fifth]

    assert service.settle_due(DataMode.LIVE) == 4
    with database.session_factory() as session:
        outcomes = session.scalars(select(SignalOutcomeORM)).all()
        assert {item.horizon for item in outcomes} == {1, 20}
        assert exact_fifth not in {item.outcome_session for item in outcomes}


def test_missing_exact_spy_session_never_shifts_a_horizon(tmp_path: Path) -> None:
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
    exact_twentieth = _sessions("2026-08-03", "2026-08-31")[19]
    market = data.frames["market"]
    data.frames["market"] = market[market["session"] != exact_twentieth]

    assert service.settle_due(DataMode.LIVE) == 4
    with database.session_factory() as session:
        outcomes = session.scalars(select(SignalOutcomeORM)).all()
        assert {item.horizon for item in outcomes} == {1, 5}


def test_settlement_uses_one_snapshot_adjustment_basis_across_a_split(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    july = SnapshotRef("snapshot-july", DataMode.LIVE, date(2026, 7, 31), DataState.FRESH)
    _add_snapshot(database, july)
    data = FrameData(july, _frames())
    service = SignalObservationService(database, data, target_size=2)
    assert service.generate(DataMode.LIVE) is not None
    with database.session_factory() as session:
        original = session.scalar(select(SignalORM).where(SignalORM.ticker == "AAPL"))
        assert original is not None and original.reference_price is not None

    august = SnapshotRef("snapshot-august", DataMode.LIVE, date(2026, 8, 31), DataState.FRESH)
    _add_snapshot(database, august)
    data.snapshot = august
    data.frames = _frames("2026-08-31")
    split_mask = data.frames["bars"]["ticker"] == "AAPL"
    data.frames["bars"].loc[split_mask, "adjusted_close"] *= 0.5

    assert service.settle_due(DataMode.LIVE) == 6
    with database.session_factory() as session:
        outcome = session.scalar(
            select(SignalOutcomeORM)
            .join(SignalORM, SignalOutcomeORM.signal_id == SignalORM.id)
            .where(SignalORM.ticker == "AAPL", SignalOutcomeORM.horizon == 1)
        )
        assert outcome is not None and outcome.reference_price is not None
        exact_future = TradingCalendar().future_sessions(july.latest_session, 1)[0]
        adjusted = data.frames["bars"]
        future_price = float(
            adjusted.loc[
                (adjusted["ticker"] == "AAPL") & (adjusted["session"] == exact_future),
                "adjusted_close",
            ].iloc[0]
        )
        assert outcome.reference_price == pytest.approx(original.reference_price * 0.5)
        assert outcome.return_value == pytest.approx(future_price / outcome.reference_price - 1)


def test_month_end_without_exact_spy_base_does_not_create_signal(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    snapshot = SnapshotRef("snapshot-july", DataMode.LIVE, date(2026, 7, 31), DataState.FRESH)
    _add_snapshot(database, snapshot)
    frames = _frames()
    frames["market"] = frames["market"][frames["market"]["session"] != snapshot.latest_session]
    service = SignalObservationService(database, FrameData(snapshot, frames), target_size=2)

    assert service.generate(DataMode.LIVE) is None


def test_same_month_end_session_reuses_first_snapshot_batch(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    first_snapshot = SnapshotRef(
        "snapshot-first", DataMode.LIVE, date(2026, 7, 31), DataState.FRESH
    )
    _add_snapshot(database, first_snapshot)
    data = FrameData(first_snapshot, _frames())
    service = SignalObservationService(database, data, target_size=2)
    first = service.generate(DataMode.LIVE)

    second_snapshot = SnapshotRef(
        "snapshot-second", DataMode.LIVE, date(2026, 7, 31), DataState.FRESH
    )
    _add_snapshot(database, second_snapshot)
    data.snapshot = second_snapshot
    second = service.generate(DataMode.LIVE)

    assert second == first
    with database.session_factory() as session:
        batches = session.scalars(select(SignalBatchORM)).all()
        assert len(batches) == 1
        assert batches[0].snapshot_id == first_snapshot.id


def test_generation_reconciles_a_concurrent_batch_winner() -> None:
    snapshot = SnapshotRef("snapshot-july", DataMode.LIVE, date(2026, 7, 31), DataState.FRESH)
    service = SignalObservationService(
        SimpleNamespace(), FrameData(snapshot, _frames()), target_size=2
    )

    class ConflictSession:
        scalar_calls = 0
        execute_calls = 0

        def scalar(self, _statement: object) -> object | None:
            self.scalar_calls += 1
            return None if self.scalar_calls == 1 else SimpleNamespace(id="winner-batch")

        def execute(self, _statement: object, _values: object | None = None) -> object:
            self.execute_calls += 1
            return SimpleNamespace(rowcount=0)

    session = ConflictSession()

    assert service.generate(DataMode.LIVE, session=session) == "winner-batch"  # type: ignore[arg-type]
    assert session.execute_calls == 1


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


def test_legacy_unaudited_outcomes_never_count_as_mature(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    snapshot = SnapshotRef("snapshot-july", DataMode.LIVE, date(2026, 7, 31), DataState.FRESH)
    _add_snapshot(database, snapshot)
    data = FrameData(snapshot, _frames())
    service = SignalObservationService(database, data, target_size=2)
    assert service.generate(DataMode.LIVE) is not None
    with database.session_factory.begin() as session:
        signals = session.scalars(select(SignalORM)).all()
        session.add_all(
            SignalOutcomeORM(
                id=f"legacy-{signal.id}",
                signal_id=signal.id,
                horizon=20,
                outcome_session=date(2026, 8, 28),
                return_value=0.05,
                reference_price=None,
                benchmark_return=None,
                snapshot_id=None,
                created_at=datetime.now(UTC),
            )
            for signal in signals
        )

    assert BacktestService(database, data)._mature_signal_batches(DataMode.LIVE) == 0  # type: ignore[arg-type]


def test_live_refresh_runs_screening_settlement_then_signal_generation() -> None:
    calls: list[str] = []
    snapshot = SnapshotRef("snapshot", DataMode.LIVE, date(2026, 8, 31), DataState.FRESH)

    class Data:
        @contextmanager
        def live_refresh_lock(self):  # type: ignore[no-untyped-def]
            calls.append("lock")
            yield

        def active_snapshot(self, mode: DataMode) -> SnapshotRef:
            assert mode is DataMode.LIVE
            return snapshot

        def manifest(self, mode: DataMode) -> dict[str, str]:
            assert mode is DataMode.LIVE
            return {"snapshot_id": snapshot.id}

        def refresh_live(self, *, years: int) -> SnapshotRef:
            calls.append(f"refresh:{years}")
            return snapshot

        def restore_active(
            self,
            mode: DataMode,
            previous: SnapshotRef | None,
            manifest: dict[str, str] | None,
        ) -> None:
            calls.append(f"restore:{mode.value}")

    class Screenings:
        def create(self, mode: DataMode) -> None:
            calls.append(f"screen:{mode.value}")

    class Observations:
        database = SimpleNamespace(session_factory=_SessionFactory())

        def settle_due(self, mode: DataMode, *, session: object | None = None) -> int:
            assert session is not None
            calls.append(f"settle:{mode.value}")
            return 1

        def generate(self, mode: DataMode, *, session: object | None = None) -> str:
            assert session is not None
            calls.append(f"generate:{mode.value}")
            return "signals"

    service = LiveResearchRefreshService(Data(), Screenings(), Observations())

    assert service.run(years=2) == snapshot
    assert calls == ["lock", "refresh:2", "screen:live", "generate:live", "settle:live"]


class _Transaction:
    def __enter__(self) -> object:
        return object()

    def __exit__(self, *_args: object) -> None:
        return None


class _SessionFactory:
    def begin(self) -> _Transaction:
        return _Transaction()


def test_live_refresh_failure_restores_previous_snapshot_without_settlement() -> None:
    previous = SnapshotRef("previous", DataMode.LIVE, date(2026, 7, 31), DataState.FRESH)
    current = SnapshotRef("current", DataMode.LIVE, date(2026, 8, 31), DataState.FRESH)
    calls: list[str] = []

    class Data:
        @contextmanager
        def live_refresh_lock(self):  # type: ignore[no-untyped-def]
            yield

        def active_snapshot(self, _mode: DataMode) -> SnapshotRef:
            return previous

        def manifest(self, _mode: DataMode) -> dict[str, str]:
            return {"snapshot_id": previous.id}

        def refresh_live(self, *, years: int) -> SnapshotRef:
            calls.append(f"refresh:{years}")
            return current

        def restore_active(
            self,
            mode: DataMode,
            snapshot: SnapshotRef | None,
            manifest: dict[str, str] | None,
        ) -> None:
            calls.append(f"restore:{mode.value}:{snapshot.id if snapshot else 'none'}")

    class Screenings:
        def create(self, _mode: DataMode) -> None:
            calls.append("screen")

    class Observations:
        database = SimpleNamespace(session_factory=_SessionFactory())

        def generate(self, _mode: DataMode, *, session: object | None = None) -> str:
            assert session is not None
            calls.append("generate")
            raise RuntimeError("injected generation failure")

        def settle_due(self, _mode: DataMode, *, session: object | None = None) -> int:
            calls.append("settle")
            return 1

    service = LiveResearchRefreshService(Data(), Screenings(), Observations())

    with pytest.raises(RuntimeError, match="injected"):
        service.run(years=2)
    assert calls == ["refresh:2", "screen", "generate", "restore:live:previous"]


def test_concurrent_failed_refresh_cannot_restore_over_a_successful_refresh(
    tmp_path: Path,
) -> None:
    previous = SnapshotRef("previous", DataMode.LIVE, date(2026, 7, 31), DataState.FRESH)
    successful = SnapshotRef("successful", DataMode.LIVE, date(2026, 8, 12), DataState.FRESH)
    failing = SnapshotRef("failing", DataMode.LIVE, date(2026, 8, 13), DataState.FRESH)
    store = SnapshotStore(tmp_path / "snapshots")
    first_refresh_entered = threading.Event()
    allow_first_refresh = threading.Event()
    second_refresh_entered = threading.Event()
    first_run_completed = threading.Event()

    class Data:
        active = previous
        refresh_count = 0
        count_lock = threading.Lock()

        def live_refresh_lock(self):  # type: ignore[no-untyped-def]
            return store.live_refresh_lock()

        def active_snapshot(self, _mode: DataMode) -> SnapshotRef:
            return self.active

        def manifest(self, _mode: DataMode) -> dict[str, str]:
            return {"snapshot_id": self.active.id}

        def refresh_live(self, *, years: int) -> SnapshotRef:
            assert years == 2
            with self.count_lock:
                self.refresh_count += 1
                current_call = self.refresh_count
            if current_call == 1:
                first_refresh_entered.set()
                assert allow_first_refresh.wait(timeout=2)
                self.active = successful
                return successful
            second_refresh_entered.set()
            assert first_run_completed.wait(timeout=2)
            self.active = failing
            return failing

        def restore_active(
            self,
            _mode: DataMode,
            snapshot: SnapshotRef | None,
            _manifest: dict[str, str] | None,
        ) -> None:
            assert snapshot is not None
            self.active = snapshot

    data = Data()

    class Screenings:
        def create(self, _mode: DataMode) -> None:
            return None

    class Observations:
        database = SimpleNamespace(session_factory=_SessionFactory())

        def generate(self, _mode: DataMode, *, session: object | None = None) -> str:
            assert session is not None
            if data.active is failing:
                raise RuntimeError("injected second refresh failure")
            return "signals"

        def settle_due(self, _mode: DataMode, *, session: object | None = None) -> int:
            assert session is not None
            return 0

    service = LiveResearchRefreshService(data, Screenings(), Observations())
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(service.run, years=2)
        assert first_refresh_entered.wait(timeout=2)
        second = executor.submit(service.run, years=2)
        assert not second_refresh_entered.wait(timeout=0.1)
        allow_first_refresh.set()
        assert first.result(timeout=2) == successful
        first_run_completed.set()
        with pytest.raises(RuntimeError, match="second refresh"):
            second.result(timeout=2)

    assert data.active == successful


def test_live_refresh_rolls_back_signal_outcomes_and_restores_real_active_snapshot(
    tmp_path: Path,
) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    store = SnapshotStore(tmp_path / "snapshots")
    previous = SnapshotRef("previous", DataMode.LIVE, date(2026, 7, 31), DataState.FRESH)
    previous_staged = store.stage(
        previous.id,
        DataMode.LIVE,
        {"minimal": pd.DataFrame({"value": [1]})},
        {"latest_session": previous.latest_session},
    )
    previous_manifest = store.promote(previous_staged)
    with UnitOfWork(database) as unit:
        unit.snapshots.add(previous, previous_manifest, "previous-checksum", active=True)
        unit.commit()

    current = SnapshotRef("current", DataMode.LIVE, date(2026, 8, 31), DataState.FRESH)

    class Coordinator:
        def refresh(self, *, years: int) -> SnapshotRef:
            assert years == 2
            staged = store.stage(
                current.id,
                DataMode.LIVE,
                {"minimal": pd.DataFrame({"value": [2]})},
                {"latest_session": current.latest_session},
            )
            manifest = store.promote(staged)
            with UnitOfWork(database) as unit:
                unit.snapshots.add(current, manifest, "current-checksum", active=True)
                unit.commit()
            return current

    data = DataService(database, store, None, Coordinator())  # type: ignore[arg-type]

    class Screenings:
        def create(self, _mode: DataMode) -> None:
            return None

    class Observations:
        def __init__(self) -> None:
            self.database = database

        def generate(self, _mode: DataMode, *, session: object | None = None) -> str:
            assert session is not None
            session.add(  # type: ignore[union-attr]
                SignalBatchORM(
                    id="rolled-back-batch",
                    batch_key="rolled-back-key",
                    strategy="price-baseline-v2",
                    session=current.latest_session,
                    snapshot_id=current.id,
                    mode="live",
                    parameters_checksum="parameters",
                    created_at=datetime.now(UTC),
                )
            )
            session.add(  # type: ignore[union-attr]
                SignalORM(
                    id="rolled-back-signal",
                    batch_id="rolled-back-batch",
                    ticker="AAPL",
                    rank=1,
                    score=1.0,
                    action="add",
                    reasons_json=["test"],
                    reference_price=200.0,
                )
            )
            return "rolled-back-batch"

        def settle_due(self, _mode: DataMode, *, session: object | None = None) -> int:
            assert session is not None
            session.add(  # type: ignore[union-attr]
                SignalOutcomeORM(
                    id="rolled-back-outcome",
                    signal_id="rolled-back-signal",
                    horizon=1,
                    outcome_session=date(2026, 9, 1),
                    return_value=0.01,
                    reference_price=200.0,
                    benchmark_return=0.0,
                    snapshot_id=current.id,
                    created_at=datetime.now(UTC),
                )
            )
            session.flush()  # type: ignore[union-attr]
            raise RuntimeError("injected settlement failure")

    service = LiveResearchRefreshService(data, Screenings(), Observations())

    with pytest.raises(RuntimeError, match="settlement"):
        service.run(years=2)
    assert data.active_snapshot(DataMode.LIVE) == previous
    assert store.active_manifest(DataMode.LIVE)["snapshot_id"] == previous.id  # type: ignore[index]
    store.activate(store.manifest_for(DataMode.LIVE, current.id))
    assert data.manifest(DataMode.LIVE)["snapshot_id"] == previous.id
    with database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(SignalBatchORM)) == 0
        assert session.scalar(select(func.count()).select_from(SignalOutcomeORM)) == 0

from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
import pytest

from us_stock_quant.application.data_coordinator import DailySnapshotCoordinator
from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.models import DataState
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.demo_provider import DemoProvider
from us_stock_quant.infrastructure.snapshot_store import SnapshotStore


class FakeBars:
    fundamentals_called = False

    def prices(self, tickers, _start, _end):  # type: ignore[no-untyped-def]
        latest = TradingCalendar().latest_completed_session(datetime.now(UTC))
        sessions = pd.bdate_range(end=latest, periods=300)
        return pd.DataFrame(
            [
                {
                    "session": session.date(),
                    "ticker": ticker,
                    "open": 100 + index / 10,
                    "high": 102 + index / 10,
                    "low": 99 + index / 10,
                    "close": 101 + index / 10,
                    "adjustment_factor": 0.5,
                    "adjusted_open": 50 + index / 20,
                    "adjusted_high": 51 + index / 20,
                    "adjusted_low": 49.5 + index / 20,
                    "adjusted_close": 101 + index / 10,
                    "volume": 2_000_000,
                }
                for ticker in tickers
                for index, session in enumerate(sessions)
            ]
        )

    def fundamentals(self, tickers):  # type: ignore[no-untyped-def]
        self.fundamentals_called = True
        raise AssertionError("Yahoo fundamentals must not be called")


class FakeUniverse:
    def __init__(self, symbols):  # type: ignore[no-untyped-def]
        self.symbols = symbols

    def current(self):  # type: ignore[no-untyped-def]
        return pd.DataFrame([{"ticker": item["ticker"], "active": True} for item in self.symbols])


class FakeFundamentals:
    def fundamentals(self, tickers, decision_time, latest_prices):  # type: ignore[no-untyped-def]
        return pd.DataFrame(
            [
                {
                    "ticker": ticker,
                    "observed_at": decision_time,
                    "available_at": decision_time,
                    "return_on_equity": 0.2,
                    "net_margin": 0.1,
                    "free_cash_flow_margin": 0.1,
                    "debt_to_equity": 0.5,
                    "earnings_yield": 0.05,
                    "free_cash_flow_yield": 0.04,
                    "factor_coverage": 1.0,
                    "provider": "sec-edgar",
                }
                for ticker in tickers
            ]
        )


class FakeTreasury:
    def rates(self, year):  # type: ignore[no-untyped-def]
        return pd.DataFrame(
            [
                {"observation_date": f"{year}-08-06", "term": "3M", "value": 4.1},
                {"observation_date": f"{year}-08-06", "term": "10Y", "value": 3.9},
            ]
        )


class FakeCloses:
    provider_name = "massive"

    def __init__(self, *, complete: bool = True) -> None:
        self.complete = complete

    def latest_closes(self, tickers):  # type: ignore[no-untyped-def]
        selected = tickers if self.complete else tickers[:1]
        return {ticker: 130.9 for ticker in selected}


def make_coordinator(
    tmp_path: Path,
    *,
    fundamentals: FakeFundamentals | None = None,
    closes: FakeCloses | None = None,
) -> tuple[DailySnapshotCoordinator, FakeBars]:
    seed = DemoProvider(Path(__file__).parents[3] / "data" / "demo" / "universe.json")
    bars = FakeBars()
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    return (
        DailySnapshotCoordinator(
            database,
            SnapshotStore(tmp_path / "snapshots"),
            seed,
            bars,
            FakeUniverse(seed.seed_payload["symbols"]),
            fundamentals,
            FakeTreasury(),
            closes,
        ),
        bars,
    )


def test_coordinator_builds_auditable_multi_source_snapshot(tmp_path: Path) -> None:
    coordinator, bars = make_coordinator(
        tmp_path, fundamentals=FakeFundamentals(), closes=FakeCloses()
    )

    snapshot = coordinator.refresh(years=2)
    manifest = coordinator.store.active_manifest(snapshot.mode)

    assert snapshot.state is DataState.FRESH
    assert manifest is not None
    assert manifest["metadata"]["providers"]["fundamentals"] == "sec-edgar"
    assert manifest["metadata"]["crosscheck_status"] == "passed"
    assert manifest["metadata"]["crosscheck_coverage"] == 1.0
    assert manifest["metadata"]["providers"]["close_check"] == "massive"
    assert bars.fundamentals_called is False

    stored_bars = coordinator.store.read_frame(manifest, "bars")
    assert stored_bars.iloc[0]["adjusted_open"] == pytest.approx(50.0)
    assert stored_bars.iloc[0]["adjusted_open"] != stored_bars.iloc[0]["open"]


def test_incomplete_close_crosscheck_marks_snapshot_partial_and_records_missing(
    tmp_path: Path,
) -> None:
    coordinator, _ = make_coordinator(
        tmp_path,
        fundamentals=FakeFundamentals(),
        closes=FakeCloses(complete=False),
    )

    snapshot = coordinator.refresh(years=2)
    manifest = coordinator.store.active_manifest(snapshot.mode)

    assert manifest is not None
    assert snapshot.state is DataState.PARTIAL
    assert manifest["metadata"]["crosscheck_status"] == "partial"
    assert 0 < manifest["metadata"]["crosscheck_coverage"] < 1
    assert len(manifest["metadata"]["crosscheck_missing_symbols"]) == 59


def test_missing_optional_credentials_create_partial_snapshot(tmp_path: Path) -> None:
    coordinator, bars = make_coordinator(tmp_path)

    snapshot = coordinator.refresh(years=2)
    manifest = coordinator.store.active_manifest(snapshot.mode)
    assert manifest is not None
    fundamentals = coordinator.store.read_frame(manifest, "fundamentals")

    assert snapshot.state is DataState.PARTIAL
    assert fundamentals["provider"].eq("unavailable").all()
    assert fundamentals.filter(like="yield").isna().all().all()
    assert bars.fundamentals_called is False


def test_identical_sources_reuse_snapshot_id(tmp_path: Path) -> None:
    coordinator, _ = make_coordinator(
        tmp_path, fundamentals=FakeFundamentals(), closes=FakeCloses()
    )

    first = coordinator.refresh(years=2)
    second = coordinator.refresh(years=2)

    assert second.id == first.id

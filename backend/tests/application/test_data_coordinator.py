from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd
import pytest
from sqlalchemy import func, select

from us_stock_quant.application.container import Container
from us_stock_quant.application.data_coordinator import DailySnapshotCoordinator
from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.models import DataMode, DataState
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.demo_provider import DemoProvider
from us_stock_quant.infrastructure.orm import DataSnapshotORM
from us_stock_quant.infrastructure.provider_errors import ProviderError
from us_stock_quant.infrastructure.research_universe_provider import (
    ResearchUniverseProvider,
)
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
    calls = 0

    def fundamentals(self, tickers, decision_time, latest_prices):  # type: ignore[no-untyped-def]
        current, _facts = self.fundamentals_with_facts(tickers, decision_time, latest_prices)
        return current

    def fundamentals_with_facts(  # type: ignore[no-untyped-def]
        self, tickers, decision_time, latest_prices
    ):
        self.calls += 1
        current = pd.DataFrame(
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
        facts = pd.DataFrame(
            [
                {
                    "ticker": ticker,
                    "tag": "NetIncomeLoss",
                    "value": 10.0,
                    "unit": "USD",
                    "period_start": date(2025, 1, 1),
                    "period_end": date(2025, 3, 31),
                    "fiscal_year": 2025,
                    "fiscal_period": "Q1",
                    "form": "10-Q",
                    "filing_date": decision_time.date(),
                    "accepted_at": decision_time,
                    "available_at": decision_time,
                    "accession": f"{ticker}-2025-Q1",
                }
                for ticker in tickers
            ]
        )
        return current, facts

    def legacy_fundamentals(self, tickers, decision_time, latest_prices):  # type: ignore[no-untyped-def]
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


class FakeHistoricalUniverse:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail

    def identity(self):  # type: ignore[no-untyped-def]
        return {
            "repository": "https://github.com/example/sp500",
            "git_commit": "b" * 40,
            "file": "sp500.csv",
            "sha256": "c" * 64,
        }

    def historical(self):  # type: ignore[no-untyped-def]
        if self.fail:
            raise ProviderError("fixture unavailable", retryable=True)
        return {
            date(2024, 1, 2): {"AAPL", "MSFT"},
            date(2025, 1, 2): {"AAPL", "NVDA"},
        }


def make_coordinator(
    tmp_path: Path,
    *,
    fundamentals: FakeFundamentals | None = None,
    closes: FakeCloses | None = None,
    historical: FakeHistoricalUniverse | None = None,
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
            historical,
        ),
        bars,
    )


def test_coordinator_builds_auditable_multi_source_snapshot(tmp_path: Path) -> None:
    provider = FakeFundamentals()
    coordinator, bars = make_coordinator(
        tmp_path,
        fundamentals=provider,
        closes=FakeCloses(),
        historical=FakeHistoricalUniverse(),
    )

    candidate = coordinator.stage(years=2)
    snapshot = candidate.snapshot
    assert coordinator.store.active_manifest(DataMode.LIVE) is None
    with coordinator.database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(DataSnapshotORM)) == 0
    manifest = coordinator.store.materialize(candidate.staged)

    assert snapshot.state is DataState.FRESH
    assert manifest["metadata"]["providers"]["fundamentals"] == "sec-edgar"
    assert manifest["metadata"]["crosscheck_status"] == "passed"
    assert manifest["metadata"]["crosscheck_coverage"] == 1.0
    assert manifest["metadata"]["providers"]["close_check"] == "massive"
    assert bars.fundamentals_called is False

    stored_bars = coordinator.store.read_frame(manifest, "bars")
    stored_facts = coordinator.store.read_frame(manifest, "sec_facts")
    assert stored_bars.iloc[0]["adjusted_open"] == pytest.approx(50.0)
    assert stored_bars.iloc[0]["adjusted_open"] != stored_bars.iloc[0]["open"]
    assert stored_facts.columns.tolist() == [
        "ticker",
        "tag",
        "value",
        "unit",
        "period_start",
        "period_end",
        "fiscal_year",
        "fiscal_period",
        "form",
        "filing_date",
        "accepted_at",
        "available_at",
        "accession",
    ]
    assert provider.calls == 1


def test_incomplete_close_crosscheck_marks_snapshot_partial_and_records_missing(
    tmp_path: Path,
) -> None:
    coordinator, _ = make_coordinator(
        tmp_path,
        fundamentals=FakeFundamentals(),
        closes=FakeCloses(complete=False),
    )

    candidate = coordinator.stage(years=2)
    snapshot = candidate.snapshot
    manifest = coordinator.store.materialize(candidate.staged)

    assert snapshot.state is DataState.PARTIAL
    assert manifest["metadata"]["crosscheck_status"] == "partial"
    assert 0 < manifest["metadata"]["crosscheck_coverage"] < 1
    assert len(manifest["metadata"]["crosscheck_missing_symbols"]) == 59


def test_missing_optional_credentials_create_partial_snapshot(tmp_path: Path) -> None:
    coordinator, bars = make_coordinator(tmp_path)

    candidate = coordinator.stage(years=2)
    snapshot = candidate.snapshot
    manifest = coordinator.store.materialize(candidate.staged)
    fundamentals = coordinator.store.read_frame(manifest, "fundamentals")

    assert snapshot.state is DataState.PARTIAL
    assert fundamentals["provider"].eq("unavailable").all()
    assert fundamentals.filter(like="yield").isna().all().all()
    assert bars.fundamentals_called is False


def test_identical_sources_reuse_snapshot_id(tmp_path: Path) -> None:
    coordinator, _ = make_coordinator(
        tmp_path, fundamentals=FakeFundamentals(), closes=FakeCloses()
    )

    first_candidate = coordinator.stage(years=2)
    first = first_candidate.snapshot
    coordinator.store.materialize(first_candidate.staged)
    second_candidate = coordinator.stage(years=2)
    second = second_candidate.snapshot
    coordinator.store.materialize(second_candidate.staged)

    assert second.id == first.id


def test_coordinator_snapshots_pinned_historical_membership(tmp_path: Path) -> None:
    coordinator, _ = make_coordinator(
        tmp_path,
        fundamentals=FakeFundamentals(),
        closes=FakeCloses(),
        historical=FakeHistoricalUniverse(),
    )

    candidate = coordinator.stage(years=2)
    manifest = coordinator.store.materialize(candidate.staged)

    history = coordinator.store.read_frame(manifest, "universe_history")
    assert history["ticker"].tolist() == ["AAPL", "MSFT", "AAPL", "NVDA"]
    assert manifest["metadata"]["historical_universe_state"] == "available"
    assert manifest["metadata"]["historical_universe_version"] == "b" * 40
    assert manifest["metadata"]["historical_universe_checksum"] == "c" * 64


def test_historical_membership_failure_keeps_screening_snapshot_partial(
    tmp_path: Path,
) -> None:
    coordinator, _ = make_coordinator(
        tmp_path,
        fundamentals=FakeFundamentals(),
        closes=FakeCloses(),
        historical=FakeHistoricalUniverse(fail=True),
    )

    candidate = coordinator.stage(years=2)
    snapshot = candidate.snapshot
    manifest = coordinator.store.materialize(candidate.staged)

    assert snapshot.state is DataState.PARTIAL
    assert "universe_history" not in manifest["files"]
    assert manifest["metadata"]["historical_universe_state"] == "unavailable"
    assert "fixture unavailable" not in str(manifest)


def test_container_live_coordinator_uses_the_reference_universe(tmp_path: Path) -> None:
    project_root = Path(__file__).parents[3]
    container = Container.for_demo(tmp_path, project_root=project_root)
    try:
        provider = container.live_publication.coordinator.seed_provider

        assert isinstance(provider, ResearchUniverseProvider)
        assert provider.seed_path == (
            project_root / "data" / "reference" / "research-universe.json"
        )
    finally:
        container.close()

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

from us_stock_quant.application.holding_sync import HoldingSyncService
from us_stock_quant.domain.holding_overlay import HoldingSyncState
from us_stock_quant.domain.models import DataMode, DataState, SnapshotRef
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.holding_data_provider import (
    HoldingDataBundle,
    HoldingIdentity,
)
from us_stock_quant.infrastructure.holding_repositories import HoldingRepository
from us_stock_quant.infrastructure.orm import DataSnapshotORM, PortfolioORM, PositionORM
from us_stock_quant.infrastructure.provider_errors import ProviderError

NOW = datetime(2026, 8, 14, 12, tzinfo=UTC)


def _bars(ticker: str) -> pd.DataFrame:
    sessions = [date(2025, 8, 25) + timedelta(days=index) for index in range(360)]
    sessions = [session for session in sessions if session.weekday() < 5][:253]
    rows = []
    for index, session in enumerate(sessions):
        close = 20 + index * 0.02
        rows.append(
            {
                "session": session,
                "ticker": ticker,
                "open": close - 0.1,
                "high": close + 0.2,
                "low": close - 0.2,
                "close": close,
                "adjustment_factor": 1.0,
                "adjusted_open": close - 0.1,
                "adjusted_high": close + 0.2,
                "adjusted_low": close - 0.2,
                "adjusted_close": close,
                "volume": 25_000_000,
            }
        )
    return pd.DataFrame(rows)


def _reference() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "ticker": ticker,
                "sector": sector,
                "price": 100 + index,
                "median_dollar_volume_20d": 50_000_000,
                "valid_sessions": 253,
                "price_coverage": 1.0,
                "price_state": "fresh",
                "momentum_12_1": 0.05 + index * 0.01,
                "momentum_6_1": 0.03 + index * 0.01,
                "roe": 0.1 + index * 0.01,
                "net_margin": 0.1 + index * 0.01,
                "fcf_margin": 0.08 + index * 0.01,
                "debt_to_equity": 0.4 + index * 0.05,
                "earnings_yield": 0.04 + index * 0.01,
                "fcf_yield": 0.03 + index * 0.01,
                "volatility_63d": 0.2 + index * 0.01,
                "max_drawdown_252d": -0.2 - index * 0.01,
                "beta_252d": 0.9 + index * 0.05,
            }
            for index, (ticker, sector) in enumerate(
                [("AAPL", "Technology"), ("WMT", "Consumer"), ("JPM", "Financials")]
            )
        ]
    )


class FakeData:
    def __init__(self) -> None:
        self.snapshot_id = "base-one"
        bars = _bars("INTC")
        self.market = pd.DataFrame(
            {
                "session": bars["session"],
                "series": "SPY",
                "value": [400 + index * 0.1 for index in range(len(bars))],
            }
        )

    def active_snapshot(self, mode: DataMode) -> SnapshotRef:
        assert mode is DataMode.LIVE
        return SnapshotRef(
            self.snapshot_id,
            DataMode.LIVE,
            date(2026, 8, 13),
            DataState.FRESH,
        )

    def read_frame(self, name: str, mode: DataMode) -> pd.DataFrame:
        assert name == "market"
        assert mode is DataMode.LIVE
        return self.market.copy()


class FakeScreenings:
    def __init__(self) -> None:
        self.frame = _reference()
        self.latest_value = {"id": "screen-base", "rows": ["unchanged"]}

    def reference_frame(self, mode: DataMode) -> pd.DataFrame:
        assert mode is DataMode.LIVE
        return self.frame.copy(deep=True)

    def latest(self, mode: DataMode) -> dict[str, object]:
        assert mode is DataMode.LIVE
        return self.latest_value


class FakePortfolios:
    def __init__(self, current_id: str) -> None:
        self.current_id = current_id

    def default(self, mode: DataMode) -> dict[str, str]:
        assert mode is DataMode.LIVE
        return {"id": self.current_id}


class FakeProvider:
    def __init__(self, data: FakeData) -> None:
        self.data = data
        self.fail_for: set[str] = set()
        self.short_for: set[str] = set()
        self.switch_base = False

    def fetch(
        self, ticker: str, _start: date, _end: date, _decision_time: datetime
    ) -> HoldingDataBundle:
        if ticker in self.fail_for:
            raise ProviderError(
                "Holding ticker is invalid", category="invalid_ticker", retryable=False
            )
        if self.switch_base:
            self.data.snapshot_id = "base-two"
        return HoldingDataBundle(
            identity=HoldingIdentity(
                ticker=ticker,
                name="Intel Corporation",
                exchange="Nasdaq Global Select",
                sector="Technology",
                cik="0000050863",
                listing_state="active",
                source="nasdaq_trader",
                validated_at=NOW,
            ),
            bars=(
                _bars(ticker).iloc[-20:].reset_index(drop=True)
                if ticker in self.short_for
                else _bars(ticker)
            ),
            fundamentals={
                "ticker": ticker,
                "observed_at": NOW,
                "available_at": NOW,
                "return_on_equity": 0.08,
                "net_margin": 0.12,
                "free_cash_flow_margin": 0.10,
                "debt_to_equity": 0.45,
                "earnings_yield": 0.06,
                "free_cash_flow_yield": 0.05,
                "factor_coverage": 1.0,
                "provider": "sec-edgar",
            },
            sources={"history": "yahoo", "fundamentals": "sec-edgar"},
        )


class RecordingRuns:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def submit(self, kind: str, operation, **kwargs: object) -> str:  # type: ignore[no-untyped-def]
        self.calls.append({"kind": kind, "operation": operation, **kwargs})
        return str(kwargs["run_id"])


class RecordingBootstrap:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def enqueue_scope(self, symbols, start, end, **kwargs):  # type: ignore[no-untyped-def]
        self.calls.append(
            {"symbols": tuple(symbols), "start": start, "end": end, **kwargs}
        )
        return ()


@pytest.fixture
def setup(tmp_path: Path):  # type: ignore[no-untyped-def]
    database = Database.from_path(tmp_path / "holding-sync.sqlite3")
    database.initialize()
    with database.session_factory.begin() as session:
        for snapshot_id in ("base-one", "base-two"):
            session.add(
                DataSnapshotORM(
                    id=snapshot_id,
                    mode="live",
                    state="fresh",
                    latest_session=date(2026, 8, 13),
                    manifest_json={},
                    checksum=f"checksum-{snapshot_id}",
                    active=snapshot_id == "base-one",
                    created_at=NOW,
                )
            )
        session.add(
            PortfolioORM(
                id="portfolio-intc",
                name="INTC",
                mode="live",
                cash_balance_cents=None,
                created_at=NOW,
                updated_at=NOW,
            )
        )
        session.add(
            PositionORM(portfolio_id="portfolio-intc", ticker="INTC", shares=10, cost_basis=22)
        )
        session.add(
            PortfolioORM(
                id="portfolio-two",
                name="Two",
                mode="live",
                cash_balance_cents=None,
                created_at=NOW,
                updated_at=NOW,
            )
        )
        session.add_all(
            [
                PositionORM(portfolio_id="portfolio-two", ticker="INTC", shares=10, cost_basis=22),
                PositionORM(portfolio_id="portfolio-two", ticker="BROKEN", shares=1, cost_basis=1),
            ]
        )
    data = FakeData()
    provider = FakeProvider(data)
    repository = HoldingRepository(database)
    screenings = FakeScreenings()
    return database, data, provider, repository, screenings


def _service(setup, portfolio_id: str = "portfolio-intc", **kwargs):  # type: ignore[no-untyped-def]
    database, data, provider, repository, screenings = setup
    callbacks: list[str] = []
    service = HoldingSyncService(
        repository,
        provider,
        data,
        screenings,
        FakePortfolios(portfolio_id),
        runs=kwargs.get("runs"),
        bootstrap=kwargs.get("bootstrap"),
        clock=lambda: NOW,
        on_portfolio_ready=callbacks.append,
    )
    return service, callbacks


def test_sync_commits_intc_scores_against_unchanged_base(setup) -> None:  # type: ignore[no-untyped-def]
    _, _, _, repository, screenings = setup
    before = screenings.latest(DataMode.LIVE).copy()
    service, callbacks = _service(setup)

    result_id = service.sync("portfolio-intc", run_id="run-direct")

    assert result_id == "portfolio-intc"
    assert repository.latest_ticker_snapshot("INTC") is not None
    evidence = repository.latest_factor_snapshot("INTC")
    assert evidence is not None
    assert evidence.base_snapshot_id == "base-one"
    assert screenings.latest(DataMode.LIVE) == before
    assert callbacks == ["portfolio-intc"]
    assert repository.sync_item("portfolio-intc", "INTC").state is HoldingSyncState.READY


def test_one_failed_ticker_does_not_roll_back_ready_ticker(setup) -> None:  # type: ignore[no-untyped-def]
    _, _, provider, repository, _ = setup
    provider.fail_for.add("BROKEN")
    service, callbacks = _service(setup, "portfolio-two")

    service.sync("portfolio-two", run_id="run-two")

    assert repository.sync_item("portfolio-two", "INTC").state is HoldingSyncState.READY
    assert repository.sync_item("portfolio-two", "BROKEN").state is HoldingSyncState.FAILED
    assert repository.sync_status("portfolio-two").state is HoldingSyncState.PARTIAL
    assert callbacks == ["portfolio-two"]


def test_base_snapshot_change_uses_new_factor_evidence_key(setup) -> None:  # type: ignore[no-untyped-def]
    _, data, provider, repository, _ = setup
    provider.switch_base = True
    service, _ = _service(setup)

    service.sync("portfolio-intc", run_id="run-switch")

    evidence = repository.latest_factor_snapshot("INTC")
    assert evidence is not None
    assert data.snapshot_id == evidence.base_snapshot_id == "base-two"


def test_insufficient_history_never_replaces_last_good_holding_snapshot(setup) -> None:  # type: ignore[no-untyped-def]
    _, _, provider, repository, _ = setup
    provider.short_for.add("INTC")
    service, callbacks = _service(setup)

    service.sync("portfolio-intc", run_id="run-short")

    assert repository.latest_ticker_snapshot("INTC") is None
    item = repository.sync_item("portfolio-intc", "INTC")
    assert item.state is HoldingSyncState.FAILED
    assert item.safe_error is not None
    assert item.safe_error.code == "history_insufficient"
    assert callbacks == []


def test_duplicate_submit_returns_existing_queued_run(setup) -> None:  # type: ignore[no-untyped-def]
    runs = RecordingRuns()
    service, _ = _service(setup, runs=runs)

    first = service.submit("portfolio-intc")
    second = service.submit("portfolio-intc")

    assert second == first
    assert len(runs.calls) == 1
    assert runs.calls[0]["kind"] == "holding_sync"


def test_submit_enqueues_pool_out_holding_before_scheduling_sync(setup) -> None:  # type: ignore[no-untyped-def]
    runs = RecordingRuns()
    bootstrap = RecordingBootstrap()
    service, _ = _service(setup, runs=runs, bootstrap=bootstrap)

    service.submit("portfolio-intc")

    assert bootstrap.calls == [
        {
            "symbols": ("INTC",),
            "start": NOW.date() - timedelta(days=800),
            "end": NOW.date(),
            "holding_symbols": ("INTC",),
        }
    ]
    assert len(runs.calls) == 1


def test_restart_marks_orphan_running_rows_retryable(setup) -> None:  # type: ignore[no-untyped-def]
    _, _, _, repository, _ = setup
    repository.queue_portfolio("portfolio-intc", ("INTC",), run_id="run-dead", now=NOW)
    repository.mark_stage(
        "portfolio-intc",
        "INTC",
        stage=repository.sync_item("portfolio-intc", "INTC").stage,
        state=HoldingSyncState.RUNNING,
        now=NOW,
    )
    service, _ = _service(setup)

    assert service.recover_interrupted() == 1

    item = repository.sync_item("portfolio-intc", "INTC")
    assert item.state is HoldingSyncState.FAILED
    assert item.safe_error is not None
    assert item.safe_error.code == "sync_interrupted"
    assert item.safe_error.retryable is True


def test_old_portfolio_does_not_trigger_current_portfolio_callbacks(setup) -> None:  # type: ignore[no-untyped-def]
    service, callbacks = _service(setup, "some-newer-portfolio")

    service.sync("portfolio-intc", run_id="run-old")

    assert callbacks == []

from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from us_stock_quant.application.container import Container
from us_stock_quant.application.data_coordinator import DailySnapshotCoordinator
from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.models import DataMode


class FakeYahooProvider:
    def prices(self, tickers, _start, _end):  # type: ignore[no-untyped-def]
        latest = TradingCalendar().latest_completed_session(datetime.now(UTC))
        sessions = pd.bdate_range(end=latest, periods=300)
        rows = []
        for offset, ticker in enumerate(tickers):
            for index, session in enumerate(sessions):
                price = 100 + offset * 5 + index * 0.1
                rows.append(
                    {
                        "session": session.date(),
                        "ticker": ticker,
                        "open": price,
                        "high": price + 1,
                        "low": price - 1,
                        "close": price + 0.2,
                        "adjusted_close": price + 0.2,
                        "volume": 2_000_000,
                    }
                )
        return pd.DataFrame(rows)

    def fundamentals(self, tickers):  # type: ignore[no-untyped-def]
        raise AssertionError("Yahoo fundamentals must not be called")


class FakeUniverseProvider:
    def __init__(self, symbols):  # type: ignore[no-untyped-def]
        self.symbols = symbols

    def current(self):  # type: ignore[no-untyped-def]
        return pd.DataFrame(
            [{"ticker": item["ticker"], "active": True} for item in self.symbols]
        )


class FakeFundamentalProvider:
    def fundamentals(self, tickers, decision_time, latest_prices):  # type: ignore[no-untyped-def]
        return pd.DataFrame(
            [
                {
                    "ticker": ticker,
                    "observed_at": decision_time,
                    "available_at": decision_time,
                    "return_on_equity": 0.24,
                    "net_margin": 0.18,
                    "free_cash_flow_margin": 0.12,
                    "debt_to_equity": 0.7,
                    "earnings_yield": 0.075,
                    "free_cash_flow_yield": 0.06,
                    "factor_coverage": 1.0,
                    "provider": "sec-edgar",
                }
                for ticker in tickers
            ]
        )


class FakeTreasuryProvider:
    def rates(self, year):  # type: ignore[no-untyped-def]
        return pd.DataFrame(
            [
                {"observation_date": f"{year}-08-06", "term": "3M", "value": 4.1},
                {"observation_date": f"{year}-08-06", "term": "10Y", "value": 3.9},
            ]
        )


class FakeCloseValidator:
    def latest_closes(self, tickers):  # type: ignore[no-untyped-def]
        return {}


def test_free_live_refresh_promotes_an_isolated_usable_snapshot(tmp_path: Path) -> None:
    container = Container.for_demo(tmp_path)
    seed = container.data.demo_provider
    container.data.live_coordinator = DailySnapshotCoordinator(
        container.database,
        container.data.store,
        seed,
        FakeYahooProvider(),
        FakeUniverseProvider(seed.seed_payload["symbols"]),
        FakeFundamentalProvider(),
        FakeTreasuryProvider(),
        FakeCloseValidator(),
    )
    try:
        snapshot = container.data.refresh_live(years=2)
        status = container.data.status(DataMode.LIVE)
        bars = container.data.read_frame("bars", DataMode.LIVE)
        fundamentals = container.data.read_frame("fundamentals", DataMode.LIVE)

        assert snapshot.mode is DataMode.LIVE
        assert status["provider"] == "multi-source-free"
        assert status["providers"]["fundamentals"] == "sec-edgar"
        assert len(bars["ticker"].unique()) == 60
        assert fundamentals["free_cash_flow_margin"].notna().all()
        assert container.screenings.create(DataMode.LIVE)["eligible_count"] >= 40
    finally:
        container.close()

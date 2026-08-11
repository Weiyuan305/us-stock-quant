from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from us_stock_quant.application.alerts import RiskAlertService
from us_stock_quant.application.quote_hub import QuoteHub
from us_stock_quant.domain.market_data import (
    MarketSession,
    MonitoringPlan,
    NormalizedQuote,
    QuoteLatency,
)
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.repositories import LatestQuoteRepository

NOW = datetime(2026, 8, 7, 14, 30, tzinfo=UTC)


def quote(
    price: float,
    market_time: datetime,
    *,
    provider: str = "alpaca",
    session: MarketSession = MarketSession.REGULAR,
) -> NormalizedQuote:
    return NormalizedQuote(
        ticker="AAPL",
        price=price,
        bid=price - 0.01,
        ask=price + 0.01,
        last_size=100,
        market_timestamp=market_time,
        received_at=NOW,
        provider=provider,
        feed="iex" if provider == "alpaca" else "rest-quote",
        latency_state=(QuoteLatency.REALTIME if market_time == NOW else QuoteLatency.STALE),
        market_session=session,
    )


class DisconnectingPrimary:
    def __init__(self, quotes: list[NormalizedQuote]) -> None:
        self.quotes = quotes
        self.connection_attempts = 0

    async def stream(self, tickers):  # type: ignore[no-untyped-def]
        self.connection_attempts += 1
        for item in self.quotes:
            yield item


class FakeFallback:
    def __init__(self, quotes: list[NormalizedQuote]) -> None:
        self.quotes = quotes
        self.requests: list[list[str]] = []

    def latest_quotes(self, tickers: list[str]) -> list[NormalizedQuote]:
        self.requests.append(tickers)
        return [item for item in self.quotes if item.ticker in tickers]


@pytest.mark.asyncio
async def test_quote_hub_connects_once_and_falls_back_for_stale_symbol(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    primary = DisconnectingPrimary([quote(200, NOW - timedelta(seconds=20))])
    fallback = FakeFallback([quote(201, NOW, provider="twelve-data")])
    hub = QuoteHub(
        primary,
        fallback,
        LatestQuoteRepository(database),
        RiskAlertService(clock=lambda: NOW),
        clock=lambda: NOW,
    )
    hub.set_monitoring_plan(MonitoringPlan(("AAPL",), ()))

    await hub.run_cycle()

    latest = hub.latest()
    assert len(latest) == 1
    assert latest[0].price == 201
    assert latest[0].provider == "twelve-data"
    assert fallback.requests == [["AAPL"]]
    assert primary.connection_attempts == 1


@pytest.mark.asyncio
async def test_fallback_poll_keeps_current_closed_quote_and_only_fetches_missing_symbol(
    tmp_path: Path,
) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    repository = LatestQuoteRepository(database)
    repository.upsert(
        quote(
            200,
            datetime(2026, 8, 6, 20, 0, tzinfo=UTC),
            provider="twelve-data",
            session=MarketSession.CLOSED,
        )
    )
    fallback = FakeFallback([])
    hub = QuoteHub(
        None,
        fallback,
        repository,
        RiskAlertService(clock=lambda: NOW),
        clock=lambda: datetime(2026, 8, 7, 12, 0, tzinfo=UTC),
    )
    hub.set_monitoring_plan(MonitoringPlan(("AAPL", "MSFT"), ()))

    await hub.poll_fallback_once()

    assert fallback.requests == [["MSFT"]]


@pytest.mark.asyncio
async def test_subscriber_receives_snapshot_before_later_quotes(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    hub = QuoteHub(
        DisconnectingPrimary([quote(200, NOW)]),
        FakeFallback([]),
        LatestQuoteRepository(database),
        RiskAlertService(clock=lambda: NOW),
        clock=lambda: NOW,
    )
    hub.set_monitoring_plan(MonitoringPlan(("AAPL",), ()))
    subscription = hub.subscribe()

    initial = await anext(subscription)
    await hub.run_cycle()
    update = await anext(subscription)
    await subscription.aclose()

    assert initial == {"type": "snapshot", "quotes": []}
    assert update["type"] == "quote"
    assert update["quote"]["ticker"] == "AAPL"

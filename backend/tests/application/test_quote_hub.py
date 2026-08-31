import asyncio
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
from us_stock_quant.infrastructure.provider_errors import ProviderError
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


class FailingStream:
    async def stream(self, _tickers):  # type: ignore[no-untyped-def]
        if False:
            yield
        raise ProviderError(
            "fixed authentication failure",
            category="authentication",
            retryable=False,
        )


class WaitingStream:
    def __init__(self, item: NormalizedQuote) -> None:
        self.item = item
        self.cancelled = False

    async def stream(self, _tickers):  # type: ignore[no-untyped-def]
        try:
            yield self.item
            await asyncio.Future()
        finally:
            self.cancelled = True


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


def test_quote_hub_assigns_sixty_symbols_without_overlap(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    hub = QuoteHub(
        DisconnectingPrimary([]),
        FakeFallback([]),
        LatestQuoteRepository(database),
        RiskAlertService(clock=lambda: NOW),
        secondary=DisconnectingPrimary([]),
        clock=lambda: NOW,
    )
    symbols = tuple(f"S{index:02d}" for index in range(60))
    hub.set_monitoring_plan(MonitoringPlan(symbols[:30], symbols[30:]))

    assignments = hub.provider_assignments()

    assert assignments["alpaca"] == symbols[:30]
    assert assignments["finnhub"] == symbols[30:]
    assert assignments["twelve-data"] == ()
    assert set(assignments["alpaca"]).isdisjoint(assignments["finnhub"])


def test_quote_hub_without_fallback_never_assigns_rest_polling(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    hub = QuoteHub(
        None,
        None,
        LatestQuoteRepository(database),
        RiskAlertService(clock=lambda: NOW),
        clock=lambda: NOW,
    )
    symbols = tuple(f"S{index:02d}" for index in range(60))
    hub.set_monitoring_plan(MonitoringPlan(symbols[:30], symbols[30:]))

    assignments = hub.provider_assignments()

    assert assignments == {"alpaca": (), "finnhub": (), "twelve-data": ()}


@pytest.mark.parametrize(
    ("primary", "secondary", "expected_primary", "expected_secondary", "expected_rest"),
    [
        (None, DisconnectingPrimary([]), 0, 50, 10),
        (DisconnectingPrimary([]), None, 30, 0, 30),
        (None, None, 0, 0, 60),
    ],
)
def test_quote_hub_allocates_overflow_to_rest_fallback(
    tmp_path: Path,
    primary,  # type: ignore[no-untyped-def]
    secondary,  # type: ignore[no-untyped-def]
    expected_primary: int,
    expected_secondary: int,
    expected_rest: int,
) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    hub = QuoteHub(
        primary,
        FakeFallback([]),
        LatestQuoteRepository(database),
        RiskAlertService(clock=lambda: NOW),
        secondary=secondary,
        clock=lambda: NOW,
    )
    symbols = tuple(f"S{index:02d}" for index in range(60))
    hub.set_monitoring_plan(MonitoringPlan(symbols[:30], symbols[30:]))

    assignments = hub.provider_assignments()

    assert len(assignments["alpaca"]) == expected_primary
    assert len(assignments["finnhub"]) == expected_secondary
    assert len(assignments["twelve-data"]) == expected_rest


@pytest.mark.asyncio
async def test_primary_failure_does_not_stop_secondary_stream(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    secondary = WaitingStream(quote(205, NOW, provider="finnhub"))
    hub = QuoteHub(
        FailingStream(),
        None,
        LatestQuoteRepository(database),
        RiskAlertService(clock=lambda: NOW),
        secondary=secondary,
        clock=lambda: NOW,
    )
    primary_symbols = tuple(f"S{index:02d}" for index in range(30))
    hub.set_monitoring_plan(MonitoringPlan(primary_symbols, ("AAPL",)))
    subscription = hub.subscribe()
    await anext(subscription)

    await hub.start()
    event = None
    for _ in range(5):
        candidate = await asyncio.wait_for(anext(subscription), timeout=1)
        if candidate["type"] == "quote":
            event = candidate
            break
    await hub.stop()
    await subscription.aclose()

    assert event is not None
    assert event["quote"]["provider"] == "finnhub"
    assert secondary.cancelled is True

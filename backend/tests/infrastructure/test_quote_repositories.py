from datetime import UTC, datetime, timedelta
from pathlib import Path

from us_stock_quant.domain.market_data import (
    MarketSession,
    NormalizedQuote,
    QuoteLatency,
)
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.repositories import (
    LatestQuoteRepository,
    MarketAlertRecord,
    MarketAlertRepository,
)

MARKET_TIME = datetime(2026, 8, 7, 14, 30, tzinfo=UTC)


def quote(
    ticker: str,
    price: float,
    market_time: datetime,
    *,
    provider: str = "alpaca",
) -> NormalizedQuote:
    return NormalizedQuote(
        ticker=ticker,
        price=price,
        bid=price - 0.01,
        ask=price + 0.01,
        last_size=100,
        market_timestamp=market_time,
        received_at=market_time + timedelta(milliseconds=50),
        provider=provider,
        feed="iex" if provider == "alpaca" else "rest-quote",
        latency_state=QuoteLatency.REALTIME,
        market_session=MarketSession.REGULAR,
    )


def make_database(tmp_path: Path) -> Database:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    return database


def test_latest_quote_upsert_replaces_only_when_market_time_is_newer(tmp_path: Path) -> None:
    repository = LatestQuoteRepository(make_database(tmp_path))
    repository.upsert(quote("AAPL", 200, MARKET_TIME))
    repository.upsert(quote("AAPL", 199, MARKET_TIME - timedelta(seconds=1)))

    stored = repository.get("AAPL")

    assert stored is not None
    assert stored.price == 200
    assert repository.list(["AAPL", "MSFT"]) == [stored]


def test_equal_market_time_keeps_higher_priority_provider(tmp_path: Path) -> None:
    repository = LatestQuoteRepository(make_database(tmp_path))
    repository.upsert(quote("AAPL", 201, MARKET_TIME, provider="finnhub"))
    repository.upsert(quote("AAPL", 199, MARKET_TIME, provider="twelve-data"))

    stored = repository.get("AAPL")

    assert stored is not None
    assert stored.price == 201
    assert stored.provider == "finnhub"


def test_equal_market_time_upgrades_to_higher_priority_provider(tmp_path: Path) -> None:
    repository = LatestQuoteRepository(make_database(tmp_path))
    repository.upsert(quote("AAPL", 199, MARKET_TIME, provider="twelve-data"))
    repository.upsert(quote("AAPL", 201, MARKET_TIME, provider="finnhub"))

    stored = repository.get("AAPL")

    assert stored is not None
    assert stored.price == 201
    assert stored.provider == "finnhub"


def test_market_alert_can_be_listed_and_resolved(tmp_path: Path) -> None:
    database = make_database(tmp_path)
    repository = MarketAlertRepository(database)
    alert = MarketAlertRecord(
        id="alert-1",
        ticker="AAPL",
        kind="daily_drop",
        severity="warning",
        message="AAPL is down more than 5% today.",
        threshold={"daily_return_lte": -0.05},
        quote={"price": 190.0, "reference_price": 200.0},
        provider="alpaca",
        market_timestamp=MARKET_TIME,
        created_at=MARKET_TIME + timedelta(seconds=1),
    )

    repository.add(alert)
    assert repository.list(active_only=True) == [alert]

    resolved_at = MARKET_TIME + timedelta(minutes=1)
    repository.resolve(alert.id, resolved_at)
    resolved = repository.list(active_only=False)[0]

    assert resolved.resolved_at == resolved_at
    assert repository.list(active_only=True) == []

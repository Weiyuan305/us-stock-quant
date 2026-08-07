from datetime import UTC, datetime
from pathlib import Path

from us_stock_quant.application.alerts import (
    DAILY_DROP,
    VOLATILITY_MULTIPLE,
    WEIGHT_DRIFT,
    RiskAlertService,
)
from us_stock_quant.domain.market_data import (
    MarketSession,
    NormalizedQuote,
    QuoteLatency,
)
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.repositories import MarketAlertRepository

NOW = datetime(2026, 8, 7, 14, 30, tzinfo=UTC)


def quote(price: float, *, session: MarketSession = MarketSession.REGULAR) -> NormalizedQuote:
    return NormalizedQuote(
        ticker="AAPL",
        price=price,
        bid=price - 0.01,
        ask=price + 0.01,
        last_size=100,
        market_timestamp=NOW,
        received_at=NOW,
        provider="alpaca",
        feed="iex",
        latency_state=QuoteLatency.REALTIME,
        market_session=session,
    )


def test_alerts_use_named_thresholds_and_ignore_non_regular_sessions() -> None:
    service = RiskAlertService(clock=lambda: NOW)

    alerts = service.evaluate(
        quote(94),
        previous_close=100,
        daily_volatility=0.02,
        target_weight=0.10,
        live_weight=0.13,
    )

    assert {item.kind for item in alerts} == {
        "daily_drop",
        "volatility_deviation",
        "weight_drift",
    }
    assert {item.kind: item.threshold for item in alerts} == {
        "daily_drop": {"daily_return_lte": DAILY_DROP},
        "volatility_deviation": {"volatility_multiple_gte": VOLATILITY_MULTIPLE},
        "weight_drift": {"absolute_weight_drift_gte": WEIGHT_DRIFT},
    }
    assert (
        service.evaluate(
            quote(94, session=MarketSession.POST),
            previous_close=100,
            daily_volatility=0.02,
            target_weight=0.10,
            live_weight=0.13,
        )
        == []
    )


def test_alerts_are_deduplicated_and_resolved_when_condition_clears(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    repository = MarketAlertRepository(database)
    service = RiskAlertService(repository, clock=lambda: NOW)

    first = service.evaluate(
        quote(94),
        previous_close=100,
        daily_volatility=0.02,
        target_weight=0.10,
        live_weight=0.13,
    )
    second = service.evaluate(
        quote(94),
        previous_close=100,
        daily_volatility=0.02,
        target_weight=0.10,
        live_weight=0.13,
    )

    assert len(first) == 3
    assert second == []
    assert len(repository.list(active_only=True)) == 3

    service.evaluate(
        quote(100),
        previous_close=100,
        daily_volatility=0.02,
        target_weight=0.10,
        live_weight=0.10,
    )
    assert repository.list(active_only=True) == []

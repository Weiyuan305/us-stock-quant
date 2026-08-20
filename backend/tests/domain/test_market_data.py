from datetime import UTC, datetime, timedelta

from us_stock_quant.domain.market_data import (
    MarketSession,
    NormalizedQuote,
    QuoteLatency,
    classify_quote_latency,
    reconcile_close,
    select_monitoring_symbols,
)


def quote_at(now: datetime, *, age: timedelta, session: MarketSession) -> NormalizedQuote:
    return NormalizedQuote(
        ticker="AAPL",
        price=220.0,
        bid=219.9,
        ask=220.1,
        last_size=10,
        market_timestamp=now - age,
        received_at=now,
        provider="alpaca",
        feed="iex",
        latency_state=QuoteLatency.REALTIME,
        market_session=session,
    )


def test_monitoring_plan_prioritizes_weighted_positions_then_ranked_candidates() -> None:
    plan = select_monitoring_symbols(
        {"MSFT": 0.30, "aapl": 0.50, "NVDA": 0.20},
        ["NVDA", "META", "AMZN", "meta"],
        stream_limit=4,
    )

    assert plan.streaming == ("AAPL", "MSFT", "NVDA", "META")
    assert plan.polling == ("AMZN",)


def test_quote_latency_uses_age_and_regular_session_boundaries() -> None:
    now = datetime(2026, 8, 7, 15, 0, tzinfo=UTC)

    assert (
        classify_quote_latency(
            quote_at(now, age=timedelta(seconds=15), session=MarketSession.REGULAR), now
        )
        is QuoteLatency.REALTIME
    )
    assert (
        classify_quote_latency(
            quote_at(now, age=timedelta(minutes=15), session=MarketSession.REGULAR), now
        )
        is QuoteLatency.DELAYED
    )
    assert (
        classify_quote_latency(
            quote_at(now, age=timedelta(minutes=16), session=MarketSession.REGULAR), now
        )
        is QuoteLatency.STALE
    )
    assert (
        classify_quote_latency(
            quote_at(now, age=timedelta(seconds=1), session=MarketSession.CLOSED), now
        )
        is QuoteLatency.DELAYED
    )


def test_close_reconciliation_uses_half_percent_or_five_cent_floor() -> None:
    assert reconcile_close(100.0, 100.49).accepted is True
    assert reconcile_close(100.0, 100.60).accepted is False
    assert reconcile_close(1.0, 1.04).accepted is True
    assert reconcile_close(1.0, 1.06).accepted is False

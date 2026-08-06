import numpy as np
import pandas as pd
import pytest

from us_stock_quant.domain.backtest import run_price_baseline_backtest


def make_bars(periods: int = 330) -> pd.DataFrame:
    sessions = pd.bdate_range("2024-01-02", periods=periods)
    rows: list[dict[str, object]] = []
    for ticker, drift, sector in [("A", 0.0010, "Tech"), ("B", 0.0002, "Health")]:
        close = 100 * np.cumprod(np.full(periods, 1 + drift))
        for index, session in enumerate(sessions):
            rows.append(
                {
                    "session": session.date(),
                    "ticker": ticker,
                    "adjusted_open": close[index] * 0.999,
                    "adjusted_close": close[index],
                    "sector": sector,
                }
            )
    return pd.DataFrame(rows)


def test_backtest_signals_at_close_and_fills_next_session_open_with_costs() -> None:
    bars = make_bars()
    result = run_price_baseline_backtest(bars, initial_cash=100_000, cost_bps=15)

    assert result.signals
    assert result.trades
    first_signal = result.signals[0]
    first_trade = result.trades[0]
    sessions = sorted(bars["session"].unique())
    expected_fill = sessions[sessions.index(first_signal.session) + 1]
    expected_open = bars[
        (bars["session"] == expected_fill) & (bars["ticker"] == first_trade.ticker)
    ].iloc[0]["adjusted_open"]

    assert first_trade.signal_session == first_signal.session
    assert first_trade.session == expected_fill
    assert first_trade.price == pytest.approx(expected_open)
    assert first_trade.cost == pytest.approx(abs(first_trade.notional) * 0.0015)
    assert all(trade.shares_after >= 0 for trade in result.trades)


def test_backtest_accounting_reconciles_every_session() -> None:
    result = run_price_baseline_backtest(make_bars(), initial_cash=100_000)

    for point in result.daily:
        assert abs(point.nav - (point.cash + point.market_value)) <= 1e-8
        assert point.cash >= -1e-8
        assert abs(sum(point.weights.values()) + point.cash_weight - 1.0) <= 1e-8
        assert all(weight >= 0 for weight in point.weights.values())

from datetime import date

import numpy as np
import pandas as pd
import pytest

from us_stock_quant.domain.backtest import (
    HistoricalUniverseRequiredError,
    price_baseline_candidates,
    run_price_baseline_backtest,
)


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


def make_benchmark(bars: pd.DataFrame) -> pd.Series:
    sessions = sorted(bars["session"].unique())
    values = 100 * np.cumprod(1 + 0.0003 + np.sin(np.arange(len(sessions))) * 0.0002)
    return pd.Series(values, index=sessions, name="SPY")


def make_universe(bars: pd.DataFrame) -> dict[date, set[str]]:
    return {min(bars["session"]): set(map(str, bars["ticker"].unique()))}


def test_price_backtest_requires_historical_membership() -> None:
    bars = make_bars()

    with pytest.raises(HistoricalUniverseRequiredError):
        run_price_baseline_backtest(bars, make_benchmark(bars), universe_by_session={})


def test_backtest_signals_at_close_and_fills_next_session_open_with_costs() -> None:
    bars = make_bars()
    result = run_price_baseline_backtest(
        bars,
        make_benchmark(bars),
        universe_by_session=make_universe(bars),
        initial_cash=100_000,
        cost_bps=15,
    )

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
    bars = make_bars()
    result = run_price_baseline_backtest(
        bars,
        make_benchmark(bars),
        universe_by_session=make_universe(bars),
        initial_cash=100_000,
    )

    for point in result.daily:
        assert abs(point.nav - (point.cash + point.market_value)) <= 1e-8
        assert point.cash >= -1e-8
        assert abs(sum(point.weights.values()) + point.cash_weight - 1.0) <= 1e-8
        assert all(weight >= 0 for weight in point.weights.values())


def test_price_baseline_candidates_use_only_as_of_prices_and_exact_reference_close() -> None:
    bars = make_bars()
    sessions = sorted(bars["session"].unique())
    signal_session = sessions[-20]
    benchmark = make_benchmark(bars)

    before_future_mutation = price_baseline_candidates(
        bars,
        benchmark,
        universe={"A", "B"},
        session=signal_session,
        target_size=2,
    )
    changed = bars.copy()
    changed.loc[changed["session"] > signal_session, "adjusted_close"] *= 100
    after_future_mutation = price_baseline_candidates(
        changed,
        benchmark,
        universe={"A", "B"},
        session=signal_session,
        target_size=2,
    )

    assert before_future_mutation == after_future_mutation
    assert before_future_mutation
    for candidate in before_future_mutation:
        expected = bars.loc[
            (bars["ticker"] == candidate.ticker) & (bars["session"] == signal_session),
            "adjusted_close",
        ].iloc[0]
        assert candidate.reference_price == pytest.approx(expected)


def test_missing_top_reference_close_is_replaced_by_next_valid_candidate() -> None:
    bars = make_bars()
    c_rows = bars[bars["ticker"] == "B"].copy()
    c_rows["ticker"] = "C"
    c_rows["sector"] = "Utilities"
    c_rows["adjusted_close"] *= 0.99
    bars = pd.concat([bars, c_rows], ignore_index=True)
    signal_session = max(bars["session"])
    bars = bars[~((bars["ticker"] == "A") & (bars["session"] == signal_session))]

    candidates = price_baseline_candidates(
        bars,
        make_benchmark(bars),
        universe={"A", "B", "C"},
        session=signal_session,
        target_size=2,
    )

    assert len(candidates) == 2
    assert {candidate.ticker for candidate in candidates} == {"B", "C"}


def test_legacy_backtest_uses_only_split_adjusted_execution_and_mark_fields() -> None:
    bars = make_bars()
    changed = bars.copy()
    changed["open"] = 1.0
    changed["close"] = 1.0

    original = run_price_baseline_backtest(
        bars, make_benchmark(bars), universe_by_session=make_universe(bars)
    )
    with_unadjusted_noise = run_price_baseline_backtest(
        changed, make_benchmark(bars), universe_by_session=make_universe(bars)
    )

    assert original == with_unadjusted_noise

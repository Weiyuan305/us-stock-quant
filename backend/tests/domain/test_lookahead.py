from datetime import date

from tests.domain.test_backtest import make_bars, make_benchmark, make_universe
from us_stock_quant.domain.backtest import run_price_baseline_backtest


def test_mutating_future_prices_cannot_change_prior_signals_or_fills() -> None:
    bars = make_bars(360)
    cutoff = sorted(bars["session"].unique())[320]
    benchmark = make_benchmark(bars)
    universe = make_universe(bars)
    original = run_price_baseline_backtest(bars, benchmark, universe_by_session=universe)
    mutated = bars.copy()
    future = mutated["session"] > cutoff
    mutated.loc[future, ["adjusted_open", "adjusted_close"]] *= 10
    mutated_benchmark = benchmark.copy()
    mutated_benchmark.loc[mutated_benchmark.index > cutoff] *= 10
    next_session = sorted(bars["session"].unique())[321]
    mutated_universe = {**universe, next_session: {"A"}}
    rerun = run_price_baseline_backtest(
        mutated,
        mutated_benchmark,
        universe_by_session=mutated_universe,
    )

    assert [signal for signal in original.signals if signal.session <= cutoff] == [
        signal for signal in rerun.signals if signal.session <= cutoff
    ]
    assert [trade for trade in original.trades if trade.session <= cutoff] == [
        trade for trade in rerun.trades if trade.session <= cutoff
    ]


def test_historical_membership_blocks_future_constituents() -> None:
    bars = make_bars(360)
    sessions = sorted(bars["session"].unique())
    admission = sessions[320]
    universe = {
        date(2024, 1, 2): {"A"},
        admission: {"A", "B"},
    }

    result = run_price_baseline_backtest(
        bars,
        make_benchmark(bars),
        universe_by_session=universe,
    )

    assert all(
        "B" not in signal.ranked_tickers for signal in result.signals if signal.session < admission
    )

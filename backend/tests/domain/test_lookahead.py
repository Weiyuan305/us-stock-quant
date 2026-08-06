from datetime import date

from tests.domain.test_backtest import make_bars
from us_stock_quant.domain.backtest import run_price_baseline_backtest


def test_mutating_future_prices_cannot_change_prior_signals_or_fills() -> None:
    bars = make_bars(360)
    cutoff = sorted(bars["session"].unique())[320]
    original = run_price_baseline_backtest(bars)
    mutated = bars.copy()
    future = mutated["session"] > cutoff
    mutated.loc[future, ["adjusted_open", "adjusted_close"]] *= 10
    rerun = run_price_baseline_backtest(mutated)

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

    result = run_price_baseline_backtest(bars, universe_by_session=universe)

    assert all(
        "B" not in signal.ranked_tickers for signal in result.signals if signal.session < admission
    )

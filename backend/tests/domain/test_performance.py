from datetime import date

import numpy as np
import pandas as pd
import pytest

from us_stock_quant.domain.performance import build_equal_weight_benchmark, compute_performance


def test_performance_report_contains_strategy_benchmark_and_period_splits() -> None:
    index = pd.date_range("2020-01-01", periods=1_000, freq="B")
    nav = pd.Series(100 * np.cumprod(np.full(len(index), 1.0005)), index=index)
    benchmark = pd.Series(100 * np.cumprod(np.full(len(index), 1.0003)), index=index)

    report = compute_performance(
        nav,
        benchmark,
        turnover=1.2,
        costs=240.0,
        development_end=date(2021, 12, 31),
    )

    assert report.full.cagr > report.benchmark.cagr > 0
    assert report.full.maximum_drawdown == pytest.approx(0.0)
    assert report.full.turnover == pytest.approx(1.2)
    assert report.full.costs == pytest.approx(240.0)
    assert report.development is not None
    assert report.holdout is not None
    assert report.excess_return > 0


def test_performance_edge_cases_return_unavailable_instead_of_infinity() -> None:
    index = pd.date_range("2026-01-01", periods=3, freq="B")
    flat = pd.Series([100.0, 100.0, 100.0], index=index)

    report = compute_performance(flat, flat)

    assert report.full.sharpe is None
    assert report.full.sortino is None
    assert report.full.recovery_date is None
    assert report.full.beta is None


def test_equal_weight_benchmark_uses_effective_historical_membership() -> None:
    sessions = [date(2024, 1, 2), date(2024, 1, 3), date(2024, 1, 4)]
    bars = pd.DataFrame(
        [
            {"session": sessions[0], "ticker": "A", "adjusted_close": 100.0},
            {"session": sessions[1], "ticker": "A", "adjusted_close": 110.0},
            {"session": sessions[2], "ticker": "A", "adjusted_close": 121.0},
            {"session": sessions[0], "ticker": "B", "adjusted_close": 100.0},
            {"session": sessions[1], "ticker": "B", "adjusted_close": 90.0},
            {"session": sessions[2], "ticker": "B", "adjusted_close": 99.0},
        ]
    )
    universe = {sessions[0]: {"A"}, sessions[2]: {"A", "B"}}

    benchmark = build_equal_weight_benchmark(bars, universe, sessions, 100.0)

    assert benchmark.loc[pd.Timestamp(sessions[1])] == pytest.approx(110.0)
    assert benchmark.loc[pd.Timestamp(sessions[2])] == pytest.approx(121.0)

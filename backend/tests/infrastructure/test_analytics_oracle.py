from __future__ import annotations

import pandas as pd

from us_stock_quant.infrastructure.analytics_oracle import (
    compare_quantstats,
    compare_skfolio_portfolio,
)


def test_quantstats_and_northstar_metrics_match_fixed_returns() -> None:
    report = compare_quantstats(pd.Series([0.01, -0.02, 0.03, 0.0], dtype=float))

    assert report.versions == {"quantstats": "0.0.81"}
    assert report.sharpe_difference <= 1e-10
    assert report.drawdown_difference <= 1e-10


def test_skfolio_portfolio_matches_fixed_weights_without_reordering_time() -> None:
    sessions = pd.date_range("2026-01-02", periods=5, freq="B", tz="UTC")
    returns = pd.DataFrame(
        {
            "AAA": [0.01, -0.02, 0.00, 0.03, 0.01],
            "BBB": [-0.01, 0.01, 0.02, -0.01, 0.00],
            "CCC": [0.00, 0.01, -0.01, 0.02, -0.02],
        },
        index=sessions,
        dtype=float,
    )
    weights = pd.Series({"AAA": 0.5, "BBB": 0.3, "CCC": 0.2}, dtype=float)

    report = compare_skfolio_portfolio(returns, weights)

    assert report.versions == {"skfolio": "1.0.0"}
    assert report.maximum_return_difference <= 1e-12
    assert report.maximum_weight_difference <= 1e-12
    assert report.time_order_preserved is True


def test_oracles_reject_missing_or_nonfinite_inputs() -> None:
    try:
        compare_quantstats(pd.Series([0.01, float("nan")], dtype=float))
    except ValueError as exc:
        assert str(exc) == "returns must be finite and contain at least two observations"
    else:  # pragma: no cover - regression guard
        raise AssertionError("non-finite returns must be rejected")

    try:
        compare_skfolio_portfolio(
            pd.DataFrame({"AAA": [0.01, 0.02], "BBB": [0.0, 0.01]}),
            pd.Series({"AAA": 1.0}),
        )
    except ValueError as exc:
        assert str(exc) == "weights must exactly match return columns"
    else:  # pragma: no cover - regression guard
        raise AssertionError("misaligned weights must be rejected")

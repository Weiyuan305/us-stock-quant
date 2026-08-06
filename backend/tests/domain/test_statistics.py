import numpy as np
import pandas as pd
import pytest

from us_stock_quant.domain.errors import InsufficientDataError
from us_stock_quant.domain.statistics import (
    annualized_volatility,
    beta,
    maximum_drawdown,
    percentile_score,
    weighted_available_score,
    winsorize_series,
)


def test_winsorization_clips_outliers_and_keeps_missing_values() -> None:
    values = pd.Series([0.0, 1.0, 2.0, 3.0, 1_000.0, np.nan])
    clipped = winsorize_series(values, lower=0.2, upper=0.8)

    assert clipped.iloc[0] == pytest.approx(0.8)
    assert clipped.iloc[4] == pytest.approx(202.4)
    assert pd.isna(clipped.iloc[5])


def test_percentile_score_is_bounded_and_uses_midrank_for_ties() -> None:
    scores = percentile_score(pd.Series([1.0, 2.0, 2.0, 4.0, np.nan]))

    assert scores.dropna().between(0, 100).all()
    assert scores.iloc[1] == scores.iloc[2]
    assert scores.iloc[0] == 0
    assert scores.iloc[3] == 100


def test_weighted_score_reweights_available_values_and_reports_coverage() -> None:
    score, coverage = weighted_available_score(
        {"a": 80.0, "b": None, "c": 20.0},
        {"a": 0.5, "b": 0.25, "c": 0.25},
    )

    assert score == pytest.approx((80 * 0.5 + 20 * 0.25) / 0.75)
    assert coverage == pytest.approx(0.75)


def test_risk_statistics_match_hand_calculations() -> None:
    returns = pd.Series([0.01, -0.02, 0.03, 0.01])
    benchmark = pd.Series([0.005, -0.01, 0.015, 0.005])
    prices = pd.Series([100.0, 120.0, 90.0, 108.0])

    assert annualized_volatility(returns) == pytest.approx(returns.std(ddof=1) * np.sqrt(252))
    assert maximum_drawdown(prices) == pytest.approx(0.25)
    assert beta(returns, benchmark) == pytest.approx(2.0)

    with pytest.raises(InsufficientDataError):
        beta(pd.Series([0.1]), pd.Series([0.1]))

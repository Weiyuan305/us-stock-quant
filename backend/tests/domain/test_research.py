from datetime import date

import numpy as np
import pandas as pd
import pytest

from us_stock_quant.domain.errors import DomainValidationError
from us_stock_quant.domain.research import analyze_factor, factor_correlation


def make_factor_frame() -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    for date_index, as_of in enumerate([date(2026, 1, 30), date(2026, 2, 27), date(2026, 3, 31)]):
        for ticker_index in range(10):
            factor = ticker_index + date_index * 0.1
            rows.append(
                {
                    "as_of": as_of,
                    "ticker": f"T{ticker_index}",
                    "factor": factor,
                    "feature_observed_at": as_of,
                    "future_return_1d": factor * 0.001,
                    "future_return_5d": factor * 0.005,
                    "future_return_20d": factor * 0.02,
                }
            )
    return pd.DataFrame(rows)


def test_factor_study_computes_ic_quintiles_coverage_turnover_and_stability() -> None:
    result = analyze_factor(make_factor_frame())

    assert result.ic[1] == pytest.approx(1.0)
    assert result.rank_ic[5] == pytest.approx(1.0)
    assert result.icir[20] is None  # zero time-series dispersion is explicitly unavailable
    assert result.quintile_returns[20][5] > result.quintile_returns[20][1]
    assert result.spread[20] > 0
    assert result.coverage == pytest.approx(1.0)
    assert result.turnover == pytest.approx(0.0)
    assert result.stability == pytest.approx(1.0)


def test_factor_study_rejects_features_observed_after_as_of() -> None:
    frame = make_factor_frame()
    frame.loc[0, "feature_observed_at"] = date(2026, 2, 1)

    with pytest.raises(DomainValidationError, match="lookahead"):
        analyze_factor(frame)


def test_factor_correlation_uses_aligned_cross_section() -> None:
    frame = pd.DataFrame(
        {
            "ticker": ["A", "B", "C"],
            "momentum": [1.0, 2.0, 3.0],
            "quality": [3.0, 2.0, 1.0],
            "noise": [1.0, np.nan, 1.0],
        }
    )

    result = factor_correlation(frame, ["momentum", "quality"])
    assert result.loc["momentum", "quality"] == pytest.approx(-1.0)

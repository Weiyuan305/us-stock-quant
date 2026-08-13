from datetime import UTC

import numpy as np
import pandas as pd
import pytest

from us_stock_quant.domain.factors import (
    compute_price_factors,
    normalize_factor_groups,
    score_price_strategy,
)


def test_price_factors_exclude_the_latest_21_sessions() -> None:
    prices = pd.Series(np.linspace(50.0, 150.0, 300))
    benchmark = pd.Series(np.linspace(100.0, 140.0, 300))

    result = compute_price_factors(prices, benchmark)

    assert result.momentum_12_1 == pytest.approx(prices.iloc[-22] / prices.iloc[-253] - 1)
    assert result.momentum_6_1 == pytest.approx(prices.iloc[-22] / prices.iloc[-127] - 1)
    assert result.momentum == pytest.approx(result.momentum_12_1 * 0.6 + result.momentum_6_1 * 0.4)
    assert result.observed_at.tzinfo is UTC


def test_group_scores_use_exact_subweights_and_negative_value_is_lowest() -> None:
    frame = pd.DataFrame(
        [
            {
                "ticker": "A",
                "momentum_12_1": 0.3,
                "momentum_6_1": 0.2,
                "roe": 0.3,
                "net_margin": 0.25,
                "fcf_margin": 0.2,
                "debt_to_equity": 0.2,
                "earnings_yield": 0.08,
                "fcf_yield": 0.07,
                "volatility_63d": 0.15,
                "max_drawdown_252d": 0.12,
                "beta_252d": 0.8,
            },
            {
                "ticker": "B",
                "momentum_12_1": 0.2,
                "momentum_6_1": 0.1,
                "roe": 0.2,
                "net_margin": 0.15,
                "fcf_margin": 0.1,
                "debt_to_equity": 0.8,
                "earnings_yield": -0.01,
                "fcf_yield": -0.02,
                "volatility_63d": 0.25,
                "max_drawdown_252d": 0.3,
                "beta_252d": 1.4,
            },
            {
                "ticker": "C",
                "momentum_12_1": 0.1,
                "momentum_6_1": 0.0,
                "roe": 0.1,
                "net_margin": 0.05,
                "fcf_margin": 0.02,
                "debt_to_equity": 1.5,
                "earnings_yield": 0.03,
                "fcf_yield": 0.02,
                "volatility_63d": 0.4,
                "max_drawdown_252d": 0.5,
                "beta_252d": 2.0,
            },
        ]
    )

    scored = normalize_factor_groups(frame).set_index("ticker")

    assert scored.loc["A", "momentum_score"] == pytest.approx(100.0)
    assert scored.loc["A", "quality_score"] == pytest.approx(100.0)
    assert scored.loc["B", "value_score"] == pytest.approx(0.0)
    assert scored.loc["A", "risk_score"] == pytest.approx(100.0)
    assert scored.loc["A", "total_score"] == pytest.approx(100.0)
    assert scored.loc["A", "factor_coverage"] == pytest.approx(1.0)


def test_missing_subfactor_reweights_without_crossing_group_boundaries() -> None:
    frame = pd.DataFrame(
        [
            {
                "ticker": "A",
                "momentum_12_1": 0.3,
                "momentum_6_1": np.nan,
                "roe": 0.3,
                "net_margin": 0.25,
                "fcf_margin": 0.2,
                "debt_to_equity": 0.2,
                "earnings_yield": 0.08,
                "fcf_yield": 0.07,
                "volatility_63d": 0.15,
                "max_drawdown_252d": 0.12,
                "beta_252d": 0.8,
            },
            {
                "ticker": "B",
                "momentum_12_1": 0.1,
                "momentum_6_1": 0.0,
                "roe": 0.1,
                "net_margin": 0.05,
                "fcf_margin": 0.02,
                "debt_to_equity": 1.5,
                "earnings_yield": 0.03,
                "fcf_yield": 0.02,
                "volatility_63d": 0.4,
                "max_drawdown_252d": 0.5,
                "beta_252d": 2.0,
            },
        ]
    )

    scored = normalize_factor_groups(frame).set_index("ticker")

    assert scored.loc["A", "momentum_score"] == pytest.approx(100.0)
    assert scored.loc["A", "factor_coverage"] == pytest.approx(0.86)
    assert scored.loc["A", "total_score"] > scored.loc["B", "total_score"]


def test_price_strategy_uses_shared_momentum_and_risk_weights() -> None:
    frame = pd.DataFrame(
        [
            {
                "ticker": "A",
                "sector": "Tech",
                "momentum_12_1": 0.30,
                "momentum_6_1": 0.20,
                "volatility_63d": 0.15,
                "max_drawdown_252d": 0.10,
                "beta_252d": 0.8,
            },
            {
                "ticker": "B",
                "sector": "Health",
                "momentum_12_1": 0.10,
                "momentum_6_1": 0.05,
                "volatility_63d": 0.30,
                "max_drawdown_252d": 0.25,
                "beta_252d": 1.4,
            },
        ]
    )

    scored = score_price_strategy(frame)
    expected = scored["momentum_score"] * 0.65 + scored["risk_score"] * 0.35

    assert scored["score"].tolist() == pytest.approx(expected.tolist())
    assert scored["ticker"].tolist() == ["A", "B"]

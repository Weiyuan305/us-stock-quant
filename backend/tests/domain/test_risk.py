import numpy as np
import pandas as pd
import pytest

from us_stock_quant.domain.risk import analyze_return_risk


def test_portfolio_risk_contributions_reconcile_to_volatility() -> None:
    returns = pd.DataFrame(
        {
            "A": [0.01, -0.02, 0.015, 0.005, -0.004, 0.012],
            "B": [0.005, -0.01, 0.02, -0.002, 0.003, 0.008],
            "C": [-0.002, 0.004, 0.006, -0.003, 0.01, 0.001],
        }
    )
    benchmark = pd.Series([0.006, -0.012, 0.014, 0.001, 0.002, 0.009])
    weights = {"A": 0.5, "B": 0.3, "C": 0.2}
    sectors = {"A": "Tech", "B": "Tech", "C": "Health"}

    result = analyze_return_risk(weights, returns, benchmark, sectors)
    covariance = returns.cov().to_numpy() * 252
    vector = np.array([0.5, 0.3, 0.2])
    expected_volatility = float(np.sqrt(vector @ covariance @ vector))

    assert result.volatility == pytest.approx(expected_volatility)
    assert result.beta > 0
    assert result.position_concentration == pytest.approx(0.5**2 + 0.3**2 + 0.2**2)
    assert result.sector_weights == {"Health": pytest.approx(0.2), "Tech": pytest.approx(0.8)}
    assert sum(result.risk_contributions.values()) == pytest.approx(result.volatility)
    assert result.correlation.loc["A", "A"] == pytest.approx(1.0)
    assert 0 <= result.maximum_drawdown <= 1


def test_risk_analysis_normalizes_weights_and_reports_turnover() -> None:
    returns = pd.DataFrame({"A": [0.01, 0.02, -0.01], "B": [0.0, -0.01, 0.02]})
    benchmark = pd.Series([0.005, 0.0, 0.01])

    result = analyze_return_risk(
        {"A": 60, "B": 40},
        returns,
        benchmark,
        {"A": "Tech", "B": "Health"},
        target_weights={"A": 0.5, "B": 0.5},
    )

    assert result.weights == {"A": pytest.approx(0.6), "B": pytest.approx(0.4)}
    assert result.turnover == pytest.approx(0.1)

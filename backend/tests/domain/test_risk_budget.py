from __future__ import annotations

import numpy as np
import pytest

from us_stock_quant.domain.risk_budget import shrinkage_inverse_volatility_weights


def test_shrinkage_inverse_volatility_is_bounded_and_deterministic() -> None:
    returns = np.array(
        [
            [0.01, 0.004, -0.002],
            [-0.005, 0.003, 0.001],
            [0.006, -0.002, 0.004],
            [0.002, 0.001, -0.003],
        ]
        * 20,
        dtype=float,
    )
    first = shrinkage_inverse_volatility_weights(
        returns, symbols=("A", "B", "C"), maximum_weight=0.50
    )
    second = shrinkage_inverse_volatility_weights(
        returns, symbols=("A", "B", "C"), maximum_weight=0.50
    )

    assert first.weights == second.weights
    assert sum(first.weights.values()) == pytest.approx(1.0)
    assert max(first.weights.values()) <= 0.50
    assert 0.0 <= first.shrinkage <= 1.0
    assert first.observations == 80


def test_risk_budget_rejects_insufficient_or_nonfinite_history() -> None:
    with pytest.raises(ValueError, match="observations"):
        shrinkage_inverse_volatility_weights(
            np.ones((10, 2)), symbols=("A", "B"), maximum_weight=0.60
        )
    values = np.ones((60, 2))
    values[5, 1] = np.nan
    with pytest.raises(ValueError, match="finite"):
        shrinkage_inverse_volatility_weights(values, symbols=("A", "B"), maximum_weight=0.60)


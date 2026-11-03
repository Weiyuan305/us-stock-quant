from __future__ import annotations

import math

import pytest

from us_stock_quant.application.factor_blend import (
    FactorBlendCandidate,
    FactorFamilyEqualCompiler,
)


def _candidate(
    factor_id: str,
    family: str,
    lower_bound: float,
    returns: tuple[float, ...],
) -> FactorBlendCandidate:
    return FactorBlendCandidate(
        factor_version_id=factor_id,
        evaluation_id=f"evaluation-{factor_id}",
        family=family,
        robustness_lower_bound=lower_bound,
        development_oos_returns=returns,
    )


def test_family_equal_blend_deduplicates_without_return_optimization() -> None:
    result = FactorFamilyEqualCompiler().compile(
        (
            _candidate("mom-a", "momentum", 0.2, (0.01, 0.02, -0.01, 0.03)),
            _candidate("mom-b", "momentum", 0.1, (0.011, 0.021, -0.009, 0.031)),
            _candidate("rev", "reversal", 0.1, (-0.01, 0.03, 0.02, -0.01)),
            _candidate("quality", "quality", 0.3, (0.02, -0.01, 0.01, 0.02)),
            _candidate("value-a", "value", 0.4, (0.03, 0.0, -0.02, 0.01)),
            _candidate("value-b", "value", 0.2, (-0.02, 0.01, 0.03, 0.0)),
        )
    )

    assert result.state == "created"
    assert result.included_factor_ids == ("mom-a", "rev", "quality", "value-a", "value-b")
    assert result.excluded == {"mom-b": "correlated_lower_robustness"}
    assert math.isclose(sum(result.weights.values()), 1.0)
    assert result.weights["mom-a"] == pytest.approx(0.25)
    assert result.weights["value-a"] == pytest.approx(0.125)
    assert result.weights["value-b"] == pytest.approx(0.125)


def test_family_equal_blend_blocks_below_three_distinct_families() -> None:
    result = FactorFamilyEqualCompiler().compile(
        (
            _candidate("mom", "momentum", 0.2, (0.01, 0.02, -0.01)),
            _candidate("value", "value", 0.2, (-0.01, 0.02, 0.01)),
        )
    )

    assert result.state == "blocked_insufficient_families"
    assert result.weights == {}
    assert result.included_factor_ids == ()

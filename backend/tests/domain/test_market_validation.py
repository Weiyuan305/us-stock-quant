from __future__ import annotations

import numpy as np

from us_stock_quant.domain.market_validation import (
    calibrate_execution_model,
    evaluate_regime_stress,
)


def test_execution_calibration_requires_thirty_real_observations() -> None:
    evidence = calibrate_execution_model([0.0016] * 29, expected_cost_bps=15.0)

    assert evidence.status == "unavailable"
    assert evidence.reason == "insufficient_execution_observations"
    assert evidence.passed is False


def test_execution_calibration_uses_error_to_model_not_raw_slippage() -> None:
    evidence = calibrate_execution_model(
        [0.0014, 0.0015, 0.0016] * 10,
        expected_cost_bps=15.0,
    )

    assert evidence.status == "completed"
    assert evidence.passed is True
    assert evidence.rmse is not None and evidence.rmse < 0.0001
    assert evidence.p95_absolute_error is not None


def test_execution_calibration_rejects_material_model_error() -> None:
    evidence = calibrate_execution_model([0.006] * 30, expected_cost_bps=15.0)

    assert evidence.status == "completed"
    assert evidence.passed is False


def test_regime_stress_requires_bear_high_volatility_and_normal_samples() -> None:
    candidate = np.full(252, 0.0003)
    benchmark = np.full(252, 0.0002)

    evidence = evaluate_regime_stress(candidate, benchmark)

    assert evidence.status == "unavailable"
    assert evidence.reason == "insufficient_regime_samples"


def test_regime_stress_is_fail_closed_when_bear_drawdown_is_too_large() -> None:
    benchmark = np.concatenate(
        [np.full(80, 0.001), np.full(80, -0.004), np.resize(np.array([0.02, -0.019]), 100)]
    )
    candidate = benchmark.copy()
    candidate[80:160] = -0.008

    evidence = evaluate_regime_stress(candidate, benchmark, minimum_regime_sessions=10)

    assert evidence.status == "completed"
    assert evidence.passed is False
    assert evidence.worst_regime_drawdown is not None


def test_regime_stress_passes_bounded_candidate_across_all_regimes() -> None:
    benchmark = np.concatenate(
        [np.full(80, 0.001), np.full(80, -0.003), np.resize(np.array([0.018, -0.017]), 100)]
    )
    candidate = benchmark * 0.55

    evidence = evaluate_regime_stress(candidate, benchmark, minimum_regime_sessions=10)

    assert evidence.status == "completed"
    assert evidence.passed is True
    assert {item.name for item in evidence.regimes} == {"bear", "high_volatility", "normal"}

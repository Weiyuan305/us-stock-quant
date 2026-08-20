from __future__ import annotations

import math

import pytest

from us_stock_quant.domain.capital_readiness import (
    CAPITAL_REFERENCE_POLICY_V1,
    CapitalReferenceInputs,
    assess_capital_readiness,
    deflated_sharpe_ratio,
    probability_of_backtest_overfitting,
)


def _returns(scale: float = 1.0) -> tuple[float, ...]:
    return tuple(
        scale * value
        for value in (
            0.004,
            -0.002,
            0.003,
            0.001,
            -0.001,
            0.005,
            -0.003,
            0.002,
        )
        * 40
    )


def test_deflated_sharpe_uses_return_moments_and_every_durable_trial() -> None:
    evidence = deflated_sharpe_ratio(
        _returns(),
        completed_trial_sharpes=(0.35, 0.62, -0.10),
        durable_trial_count=6,
    )

    assert evidence.formula == "bailey-lopez-de-prado-dsr-v1"
    assert evidence.observations == 320
    assert evidence.durable_trial_count == 6
    assert evidence.completed_trial_count == 4
    assert evidence.missing_trial_count == 2
    assert evidence.annualized_sharpe is not None
    assert evidence.skewness is not None
    assert evidence.kurtosis is not None
    assert evidence.reference_sharpe is not None
    assert evidence.probability is not None
    assert evidence.trial_sharpe_dispersion is not None
    assert evidence.trial_sharpe_dispersion >= evidence.policy_dispersion_floor
    assert evidence.reference_sharpe >= evidence.policy_penalty_floor
    assert 0.0 <= evidence.probability <= 1.0
    assert evidence.to_json()["missing_trial_count"] == 2


def test_abandoned_attempts_cannot_reduce_the_dsr_penalty() -> None:
    two_attempts = deflated_sharpe_ratio(
        _returns(), completed_trial_sharpes=(), durable_trial_count=2
    )
    one_hundred_attempts = deflated_sharpe_ratio(
        _returns(), completed_trial_sharpes=(), durable_trial_count=100
    )

    assert two_attempts.reference_sharpe is not None
    assert one_hundred_attempts.reference_sharpe is not None
    assert one_hundred_attempts.reference_sharpe >= two_attempts.reference_sharpe


def test_deflated_sharpe_is_unavailable_for_short_or_constant_returns() -> None:
    short = deflated_sharpe_ratio(
        (0.01,) * 20,
        completed_trial_sharpes=(),
        durable_trial_count=1,
    )
    constant = deflated_sharpe_ratio(
        (0.01,) * 80,
        completed_trial_sharpes=(),
        durable_trial_count=1,
    )

    assert short.status == "unavailable"
    assert short.reason == "insufficient_return_observations"
    assert constant.status == "unavailable"
    assert constant.reason == "zero_return_variance"


def test_dsr_rejects_nan_boolean_and_omitted_trials() -> None:
    with pytest.raises(ValueError, match="returns"):
        deflated_sharpe_ratio((0.01, math.nan) * 40, (), durable_trial_count=1)
    with pytest.raises(ValueError, match="trial"):
        deflated_sharpe_ratio(_returns(), (True,), durable_trial_count=2)
    with pytest.raises(ValueError, match="durable trial"):
        deflated_sharpe_ratio(_returns(), (0.2, 0.3), durable_trial_count=1)


def _candidate_blocks() -> tuple[tuple[float, ...], ...]:
    return (
        (1.2, 1.1, 1.0, 0.9, 1.3, -0.4, -0.5, -0.6, -0.3, -0.2),
        (0.5, 0.4, 0.6, 0.3, 0.5, 0.4, 0.6, 0.5, 0.3, 0.4),
        (0.2, 0.1, 0.3, 0.2, 0.1, 0.3, 0.2, 0.1, 0.2, 0.3),
        (-0.1, 0.0, -0.2, 0.1, 0.0, -0.1, 0.0, -0.2, 0.1, 0.0),
    )


def test_pbo_uses_symmetric_combinatorial_cross_validation() -> None:
    evidence = probability_of_backtest_overfitting(_candidate_blocks())

    assert evidence.formula == "cscv-pbo-v1"
    assert evidence.status == "completed"
    assert evidence.candidate_count == 4
    assert evidence.block_count == 10
    assert evidence.combinations == 252
    assert evidence.probability is not None
    assert 0.0 < evidence.probability <= 1.0
    assert len(evidence.logits) == 252


def test_pbo_fails_closed_for_too_few_candidates_or_blocks() -> None:
    too_few = probability_of_backtest_overfitting(_candidate_blocks()[:2])
    assert too_few.status == "unavailable"
    assert too_few.reason == "insufficient_candidate_history"

    with pytest.raises(ValueError, match="block"):
        probability_of_backtest_overfitting(((0.1,) * 7,) * 4)


def _inputs(**updates: object) -> CapitalReferenceInputs:
    values: dict[str, object] = {
        "mode": "live",
        "historical_promotion_passed": True,
        "authoritative_data_complete": True,
        "qlib_baselines_completed": True,
        "qlib_incremental_rank_ic": 0.012,
        "qlib_seed_runs": 20,
        "dsr_probability": 0.97,
        "pbo_probability": 0.08,
        "execution_calibration_complete": True,
        "stress_tests_passed": True,
        "rebalance_rule": "monthly",
        "shadow_observations": 20,
        "shadow_sessions": 420,
        "shadow_tracking_error": 0.015,
        "unresolved_warnings": (),
    }
    values.update(updates)
    return CapitalReferenceInputs(**values)  # type: ignore[arg-type]


def test_capital_reference_ready_requires_every_non_agent_gate() -> None:
    assessment = assess_capital_readiness(_inputs())

    assert assessment.policy_version == "capital-reference-v1"
    assert assessment.state == "capital_reference_ready"
    assert assessment.ready is True
    assert all(gate.passed for gate in assessment.gates)
    assert CAPITAL_REFERENCE_POLICY_V1.minimum_qlib_seed_runs == 20


@pytest.mark.parametrize(
    ("updates", "code", "state"),
    (
        ({"mode": "demo"}, "live_only", "blocked"),
        ({"authoritative_data_complete": False}, "authoritative_data", "blocked"),
        ({"qlib_baselines_completed": False}, "qlib_baselines", "historically_qualified"),
        ({"qlib_seed_runs": 19}, "qlib_seed_stability", "historically_qualified"),
        ({"dsr_probability": 0.949}, "deflated_sharpe", "historically_qualified"),
        ({"pbo_probability": 0.21}, "backtest_overfitting", "historically_qualified"),
        (
            {"execution_calibration_complete": False},
            "execution_calibration",
            "historically_qualified",
        ),
        ({"shadow_observations": 19}, "shadow_observations", "shadow_observing"),
        ({"shadow_sessions": 419}, "shadow_duration", "shadow_observing"),
        ({"shadow_tracking_error": 0.051}, "shadow_tracking_error", "shadow_observing"),
        ({"unresolved_warnings": ("missing_delisted_prices",)}, "unresolved_warnings", "blocked"),
    ),
)
def test_capital_readiness_never_promotes_missing_or_demo_evidence(
    updates: dict[str, object], code: str, state: str
) -> None:
    assessment = assess_capital_readiness(_inputs(**updates))

    assert assessment.ready is False
    assert assessment.state == state
    assert next(gate for gate in assessment.gates if gate.code == code).passed is False


def test_capital_readiness_rejects_nonfinite_and_unknown_warning_payloads() -> None:
    with pytest.raises(ValueError, match="finite"):
        _inputs(pbo_probability=math.nan)
    with pytest.raises(ValueError, match="warning"):
        _inputs(unresolved_warnings=("provider raw payload",))

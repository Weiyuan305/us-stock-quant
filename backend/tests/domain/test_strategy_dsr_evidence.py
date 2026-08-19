from __future__ import annotations

import math

import pytest

from us_stock_quant.domain.strategy_trials import StrategyDsrEvidence


def test_completed_strategy_dsr_is_exact_recomputed_and_discriminated() -> None:
    evidence = StrategyDsrEvidence.completed((1.2, 1.0, 0.9, 1.1, 1.3), trial_count=7)

    assert evidence.status == "completed"
    assert StrategyDsrEvidence.from_json(evidence.to_json()) == evidence
    assert set(evidence.to_json()) == {
        "formula",
        "status",
        "fold_sharpes",
        "trial_count",
        "mean_sharpe",
        "dispersion",
        "standard_error",
        "penalty",
        "probability",
    }


@pytest.mark.parametrize(
    "mutation",
    (
        {"probability": 0.99},
        {"mean_sharpe": 99.0},
        {"fold_sharpes": [1.2, 1.0, 0.9, 1.1]},
        {"extra": "forged"},
        {"probability": math.nan},
    ),
)
def test_completed_strategy_dsr_rejects_forged_missing_extra_and_nonfinite_fields(
    mutation: dict[str, object],
) -> None:
    payload = StrategyDsrEvidence.completed((1.2, 1.0, 0.9, 1.1, 1.3), trial_count=7).to_json()
    payload.update(mutation)

    with pytest.raises(ValueError, match="DSR"):
        StrategyDsrEvidence.from_json(payload)


def test_unavailable_strategy_dsr_has_only_exact_safe_fields() -> None:
    evidence = StrategyDsrEvidence.unavailable(trial_count=4)

    assert evidence.to_json() == {
        "formula": "strategy-dsr-v1",
        "status": "unavailable",
        "trial_count": 4,
    }
    assert StrategyDsrEvidence.from_json(evidence.to_json()) == evidence
    with pytest.raises(ValueError, match="DSR"):
        StrategyDsrEvidence.from_json({**evidence.to_json(), "probability": 0.0})

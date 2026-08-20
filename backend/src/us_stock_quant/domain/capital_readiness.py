from __future__ import annotations

import itertools
import math
from collections.abc import Sequence
from dataclasses import dataclass
from statistics import NormalDist
from typing import Literal

import numpy as np

_ANNUALIZATION = math.sqrt(252.0)
_EULER_MASCHERONI = 0.5772156649015329
_DSR_ANNUALIZED_DISPERSION_FLOOR = 0.25
_DSR_ANNUALIZED_PENALTY_FLOOR = 0.10
_SAFE_WARNINGS = frozenset(
    {
        "missing_delisted_prices",
        "missing_corporate_actions",
        "missing_authoritative_vwap",
        "insufficient_shadow_history",
        "execution_model_uncalibrated",
        "provider_license_unverified",
    }
)


def _finite_float(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be finite")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{field} must be finite")
    return result


def _ratio(value: object, field: str) -> float:
    result = _finite_float(value, field)
    if not 0.0 <= result <= 1.0:
        raise ValueError(f"{field} must be between zero and one")
    return result


@dataclass(frozen=True, slots=True)
class DeflatedSharpeEvidence:
    status: Literal["completed", "unavailable"]
    durable_trial_count: int
    completed_trial_count: int
    missing_trial_count: int
    observations: int
    annualized_sharpe: float | None
    skewness: float | None
    kurtosis: float | None
    reference_sharpe: float | None
    probability: float | None
    reason: str | None
    trial_sharpe_dispersion: float | None = None
    policy_dispersion_floor: float = _DSR_ANNUALIZED_DISPERSION_FLOOR
    policy_penalty_floor: float = _DSR_ANNUALIZED_PENALTY_FLOOR
    formula: str = "bailey-lopez-de-prado-dsr-v1"

    def to_json(self) -> dict[str, object]:
        return {
            "formula": self.formula,
            "status": self.status,
            "durable_trial_count": self.durable_trial_count,
            "completed_trial_count": self.completed_trial_count,
            "missing_trial_count": self.missing_trial_count,
            "observations": self.observations,
            "annualized_sharpe": self.annualized_sharpe,
            "skewness": self.skewness,
            "kurtosis": self.kurtosis,
            "reference_sharpe": self.reference_sharpe,
            "probability": self.probability,
            "reason": self.reason,
            "trial_sharpe_dispersion": self.trial_sharpe_dispersion,
            "policy_dispersion_floor": self.policy_dispersion_floor,
            "policy_penalty_floor": self.policy_penalty_floor,
        }


def deflated_sharpe_ratio(
    returns: Sequence[float],
    completed_trial_sharpes: Sequence[float],
    *,
    durable_trial_count: int,
) -> DeflatedSharpeEvidence:
    if type(durable_trial_count) is not int or durable_trial_count < 1:
        raise ValueError("durable trial count is invalid")
    values = np.asarray([_finite_float(value, "returns") for value in returns], dtype=float)
    prior = tuple(_finite_float(value, "trial Sharpe") for value in completed_trial_sharpes)
    if len(prior) + 1 > durable_trial_count:
        raise ValueError("completed trials exceed durable trial count")
    completed_count = len(prior) + 1
    missing_count = durable_trial_count - completed_count
    if len(values) < 60:
        return DeflatedSharpeEvidence(
            "unavailable",
            durable_trial_count,
            completed_count,
            missing_count,
            len(values),
            None,
            None,
            None,
            None,
            None,
            "insufficient_return_observations",
        )
    sample_std = float(np.std(values, ddof=1))
    if sample_std <= np.finfo(float).eps:
        return DeflatedSharpeEvidence(
            "unavailable",
            durable_trial_count,
            completed_count,
            missing_count,
            len(values),
            None,
            None,
            None,
            None,
            None,
            "zero_return_variance",
        )
    average = float(np.mean(values))
    centered = values - average
    population_std = float(np.std(values, ddof=0))
    skewness = float(np.mean(centered**3) / population_std**3)
    kurtosis = float(np.mean(centered**4) / population_std**4)
    daily_sharpe = average / sample_std
    annualized_sharpe = daily_sharpe * _ANNUALIZATION

    # Every durable attempt determines N, including failed and abandoned work. Unknown
    # results must not be inserted as zeros: doing so makes dispersion shrink as more
    # attempts are abandoned and can *reduce* the multiple-testing penalty. Estimate
    # dispersion only from completed outcomes and apply the immutable policy floors.
    completed_sharpes = (*prior, annualized_sharpe)
    observed_dispersion = (
        float(np.std(np.asarray(completed_sharpes, dtype=float), ddof=1))
        if len(completed_sharpes) > 1
        else 0.0
    )
    trial_dispersion = (
        0.0
        if durable_trial_count == 1
        else max(observed_dispersion, _DSR_ANNUALIZED_DISPERSION_FLOOR)
    )
    if durable_trial_count == 1:
        reference_annualized = 0.0
    else:
        normal = NormalDist()
        first = normal.inv_cdf(1.0 - 1.0 / durable_trial_count)
        second = normal.inv_cdf(1.0 - 1.0 / (durable_trial_count * math.e))
        reference_annualized = max(
            _DSR_ANNUALIZED_PENALTY_FLOOR,
            trial_dispersion * ((1.0 - _EULER_MASCHERONI) * first + _EULER_MASCHERONI * second),
        )
    reference_daily = reference_annualized / _ANNUALIZATION
    denominator_term = (
        1.0 - skewness * daily_sharpe + ((kurtosis - 1.0) / 4.0) * daily_sharpe * daily_sharpe
    )
    if denominator_term <= 0.0:
        return DeflatedSharpeEvidence(
            "unavailable",
            durable_trial_count,
            completed_count,
            missing_count,
            len(values),
            annualized_sharpe,
            skewness,
            kurtosis,
            reference_annualized,
            None,
            "invalid_return_moments",
        )
    statistic = (
        (daily_sharpe - reference_daily)
        * math.sqrt(len(values) - 1.0)
        / math.sqrt(denominator_term)
    )
    probability = float(NormalDist().cdf(statistic))
    return DeflatedSharpeEvidence(
        "completed",
        durable_trial_count,
        completed_count,
        missing_count,
        len(values),
        annualized_sharpe,
        skewness,
        kurtosis,
        reference_annualized,
        probability,
        None,
        trial_dispersion,
    )


@dataclass(frozen=True, slots=True)
class PboEvidence:
    status: Literal["completed", "unavailable"]
    candidate_count: int
    block_count: int
    combinations: int
    probability: float | None
    logits: tuple[float, ...]
    reason: str | None
    formula: str = "cscv-pbo-v1"

    def to_json(self) -> dict[str, object]:
        return {
            "formula": self.formula,
            "status": self.status,
            "candidate_count": self.candidate_count,
            "block_count": self.block_count,
            "combinations": self.combinations,
            "probability": self.probability,
            "logits": list(self.logits),
            "reason": self.reason,
        }


def probability_of_backtest_overfitting(
    candidate_block_sharpes: Sequence[Sequence[float]],
) -> PboEvidence:
    candidates = tuple(
        tuple(_finite_float(value, "PBO block Sharpe") for value in candidate)
        for candidate in candidate_block_sharpes
    )
    if not candidates:
        return PboEvidence("unavailable", 0, 0, 0, None, (), "insufficient_candidate_history")
    block_count = len(candidates[0])
    if block_count < 6 or block_count % 2:
        raise ValueError("PBO block count must be an even integer of at least six")
    if any(len(candidate) != block_count for candidate in candidates):
        raise ValueError("PBO block histories must have equal length")
    if len(candidates) < 4:
        return PboEvidence(
            "unavailable",
            len(candidates),
            block_count,
            0,
            None,
            (),
            "insufficient_candidate_history",
        )
    matrix = np.asarray(candidates, dtype=float)
    half = block_count // 2
    logits: list[float] = []
    for train_indexes in itertools.combinations(range(block_count), half):
        train_set = set(train_indexes)
        test_indexes = tuple(index for index in range(block_count) if index not in train_set)
        train_scores = matrix[:, train_indexes].mean(axis=1)
        selected = int(np.argmax(train_scores))
        test_scores = matrix[:, test_indexes].mean(axis=1)
        selected_score = float(test_scores[selected])
        # Mid-rank makes tied candidates deterministic and avoids zero/one logits.
        less = int(np.sum(test_scores < selected_score))
        equal = int(np.sum(test_scores == selected_score))
        percentile = (less + 0.5 * equal) / len(candidates)
        percentile = min(1.0 - 1e-12, max(1e-12, percentile))
        logits.append(float(math.log(percentile / (1.0 - percentile))))
    probability = float(sum(value <= 0.0 for value in logits) / len(logits))
    return PboEvidence(
        "completed",
        len(candidates),
        block_count,
        len(logits),
        probability,
        tuple(logits),
        None,
    )


@dataclass(frozen=True, slots=True)
class CapitalReferencePolicy:
    version: str = "capital-reference-v1"
    minimum_qlib_incremental_rank_ic: float = 0.01
    minimum_qlib_seed_runs: int = 20
    minimum_dsr_probability: float = 0.95
    maximum_pbo_probability: float = 0.20
    maximum_shadow_tracking_error: float = 0.05


CAPITAL_REFERENCE_POLICY_V1 = CapitalReferencePolicy()


@dataclass(frozen=True, slots=True)
class CapitalReferenceInputs:
    mode: Literal["live", "demo"]
    historical_promotion_passed: bool
    authoritative_data_complete: bool
    qlib_baselines_completed: bool
    qlib_incremental_rank_ic: float | None
    qlib_seed_runs: int
    dsr_probability: float | None
    pbo_probability: float | None
    execution_calibration_complete: bool
    stress_tests_passed: bool
    rebalance_rule: Literal["weekly", "biweekly", "monthly"]
    shadow_observations: int
    shadow_sessions: int
    shadow_tracking_error: float | None
    unresolved_warnings: tuple[str, ...]

    def __post_init__(self) -> None:
        if self.mode not in {"live", "demo"}:
            raise ValueError("capital readiness mode is invalid")
        if self.rebalance_rule not in {"weekly", "biweekly", "monthly"}:
            raise ValueError("capital readiness rebalance rule is invalid")
        for field in (
            "historical_promotion_passed",
            "authoritative_data_complete",
            "qlib_baselines_completed",
            "execution_calibration_complete",
            "stress_tests_passed",
        ):
            if type(getattr(self, field)) is not bool:
                raise ValueError(f"{field} must be boolean")
        for field in ("qlib_seed_runs", "shadow_observations", "shadow_sessions"):
            value = getattr(self, field)
            if type(value) is not int or value < 0:
                raise ValueError(f"{field} must be a non-negative integer")
        if self.qlib_incremental_rank_ic is not None:
            _finite_float(self.qlib_incremental_rank_ic, "qlib incremental rank IC")
        if self.dsr_probability is not None:
            _ratio(self.dsr_probability, "DSR probability")
        if self.pbo_probability is not None:
            _ratio(self.pbo_probability, "PBO probability")
        if self.shadow_tracking_error is not None:
            _ratio(self.shadow_tracking_error, "shadow tracking error")
        if (
            not isinstance(self.unresolved_warnings, tuple)
            or len(set(self.unresolved_warnings)) != len(self.unresolved_warnings)
            or any(warning not in _SAFE_WARNINGS for warning in self.unresolved_warnings)
        ):
            raise ValueError("capital readiness warning is invalid")

    def to_json(self) -> dict[str, object]:
        return {
            "mode": self.mode,
            "historical_promotion_passed": self.historical_promotion_passed,
            "authoritative_data_complete": self.authoritative_data_complete,
            "qlib_baselines_completed": self.qlib_baselines_completed,
            "qlib_incremental_rank_ic": self.qlib_incremental_rank_ic,
            "qlib_seed_runs": self.qlib_seed_runs,
            "dsr_probability": self.dsr_probability,
            "pbo_probability": self.pbo_probability,
            "execution_calibration_complete": self.execution_calibration_complete,
            "stress_tests_passed": self.stress_tests_passed,
            "rebalance_rule": self.rebalance_rule,
            "shadow_observations": self.shadow_observations,
            "shadow_sessions": self.shadow_sessions,
            "shadow_tracking_error": self.shadow_tracking_error,
            "unresolved_warnings": list(self.unresolved_warnings),
        }


@dataclass(frozen=True, slots=True)
class CapitalReadinessGate:
    code: str
    passed: bool
    actual: object
    required: object

    def to_json(self) -> dict[str, object]:
        return {
            "code": self.code,
            "passed": self.passed,
            "actual": self.actual,
            "required": self.required,
        }


@dataclass(frozen=True, slots=True)
class CapitalReadinessAssessment:
    policy_version: str
    state: Literal[
        "blocked", "historically_qualified", "shadow_observing", "capital_reference_ready"
    ]
    ready: bool
    gates: tuple[CapitalReadinessGate, ...]

    def to_json(self) -> dict[str, object]:
        return {
            "policy_version": self.policy_version,
            "state": self.state,
            "ready": self.ready,
            "gates": [gate.to_json() for gate in self.gates],
        }


def assess_capital_readiness(
    inputs: CapitalReferenceInputs,
    policy: CapitalReferencePolicy = CAPITAL_REFERENCE_POLICY_V1,
) -> CapitalReadinessAssessment:
    shadow_requirements = {
        "weekly": (52, 252),
        "biweekly": (30, 300),
        "monthly": (20, 420),
    }
    required_observations, required_sessions = shadow_requirements[inputs.rebalance_rule]
    gates = (
        CapitalReadinessGate("live_only", inputs.mode == "live", inputs.mode, "live"),
        CapitalReadinessGate(
            "historical_promotion",
            inputs.historical_promotion_passed,
            inputs.historical_promotion_passed,
            True,
        ),
        CapitalReadinessGate(
            "authoritative_data",
            inputs.authoritative_data_complete,
            inputs.authoritative_data_complete,
            True,
        ),
        CapitalReadinessGate(
            "qlib_baselines",
            inputs.qlib_baselines_completed,
            inputs.qlib_baselines_completed,
            True,
        ),
        CapitalReadinessGate(
            "qlib_incremental_rank_ic",
            inputs.qlib_incremental_rank_ic is not None
            and inputs.qlib_incremental_rank_ic >= policy.minimum_qlib_incremental_rank_ic,
            inputs.qlib_incremental_rank_ic,
            policy.minimum_qlib_incremental_rank_ic,
        ),
        CapitalReadinessGate(
            "qlib_seed_stability",
            inputs.qlib_seed_runs >= policy.minimum_qlib_seed_runs,
            inputs.qlib_seed_runs,
            policy.minimum_qlib_seed_runs,
        ),
        CapitalReadinessGate(
            "deflated_sharpe",
            inputs.dsr_probability is not None
            and inputs.dsr_probability >= policy.minimum_dsr_probability,
            inputs.dsr_probability,
            policy.minimum_dsr_probability,
        ),
        CapitalReadinessGate(
            "backtest_overfitting",
            inputs.pbo_probability is not None
            and inputs.pbo_probability <= policy.maximum_pbo_probability,
            inputs.pbo_probability,
            policy.maximum_pbo_probability,
        ),
        CapitalReadinessGate(
            "execution_calibration",
            inputs.execution_calibration_complete,
            inputs.execution_calibration_complete,
            True,
        ),
        CapitalReadinessGate(
            "stress_tests",
            inputs.stress_tests_passed,
            inputs.stress_tests_passed,
            True,
        ),
        CapitalReadinessGate(
            "shadow_observations",
            inputs.shadow_observations >= required_observations,
            inputs.shadow_observations,
            required_observations,
        ),
        CapitalReadinessGate(
            "shadow_duration",
            inputs.shadow_sessions >= required_sessions,
            inputs.shadow_sessions,
            required_sessions,
        ),
        CapitalReadinessGate(
            "shadow_tracking_error",
            inputs.shadow_tracking_error is not None
            and inputs.shadow_tracking_error <= policy.maximum_shadow_tracking_error,
            inputs.shadow_tracking_error,
            policy.maximum_shadow_tracking_error,
        ),
        CapitalReadinessGate(
            "unresolved_warnings",
            not inputs.unresolved_warnings,
            inputs.unresolved_warnings,
            (),
        ),
    )
    by_code = {gate.code: gate for gate in gates}
    if (
        not by_code["live_only"].passed
        or not by_code["authoritative_data"].passed
        or not by_code["unresolved_warnings"].passed
    ):
        state = "blocked"
    elif not inputs.historical_promotion_passed or any(
        not by_code[code].passed
        for code in (
            "qlib_baselines",
            "qlib_incremental_rank_ic",
            "qlib_seed_stability",
            "deflated_sharpe",
            "backtest_overfitting",
            "execution_calibration",
            "stress_tests",
        )
    ):
        state = "historically_qualified"
    elif any(
        not by_code[code].passed
        for code in ("shadow_observations", "shadow_duration", "shadow_tracking_error")
    ):
        state = "shadow_observing"
    else:
        state = "capital_reference_ready"
    return CapitalReadinessAssessment(
        policy_version=policy.version,
        state=state,
        ready=state == "capital_reference_ready",
        gates=gates,
    )


__all__ = [
    "CAPITAL_REFERENCE_POLICY_V1",
    "CapitalReadinessAssessment",
    "CapitalReadinessGate",
    "CapitalReferenceInputs",
    "CapitalReferencePolicy",
    "DeflatedSharpeEvidence",
    "PboEvidence",
    "assess_capital_readiness",
    "deflated_sharpe_ratio",
    "probability_of_backtest_overfitting",
]

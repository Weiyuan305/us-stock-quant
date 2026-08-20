from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

import numpy as np
import pandas as pd


def _finite(values: Sequence[float], field: str) -> np.ndarray:
    result = np.asarray(values, dtype=float)
    if result.ndim != 1 or not np.isfinite(result).all():
        raise ValueError(f"{field} must be a finite one-dimensional series")
    return result


@dataclass(frozen=True, slots=True)
class ExecutionCalibrationEvidence:
    status: Literal["completed", "unavailable"]
    sample_count: int
    expected_cost_bps: float
    mean_realized_cost: float | None
    rmse: float | None
    p95_absolute_error: float | None
    passed: bool
    reason: str | None
    formula: str = "manual-fill-execution-calibration-v1"

    def to_json(self) -> dict[str, object]:
        return {
            "formula": self.formula,
            "status": self.status,
            "sample_count": self.sample_count,
            "expected_cost_bps": self.expected_cost_bps,
            "mean_realized_cost": self.mean_realized_cost,
            "rmse": self.rmse,
            "p95_absolute_error": self.p95_absolute_error,
            "passed": self.passed,
            "reason": self.reason,
        }


def calibrate_execution_model(
    realized_costs: Sequence[float],
    *,
    expected_cost_bps: float,
    minimum_observations: int = 30,
    maximum_rmse: float = 0.001,
    maximum_p95_error: float = 0.0025,
) -> ExecutionCalibrationEvidence:
    values = _finite(realized_costs, "execution costs")
    if (
        isinstance(expected_cost_bps, bool)
        or not math.isfinite(float(expected_cost_bps))
        or expected_cost_bps < 0
    ):
        raise ValueError("expected execution cost is invalid")
    if type(minimum_observations) is not int or minimum_observations < 10:
        raise ValueError("minimum execution observations are invalid")
    if len(values) < minimum_observations:
        return ExecutionCalibrationEvidence(
            "unavailable",
            len(values),
            float(expected_cost_bps),
            None,
            None,
            None,
            False,
            "insufficient_execution_observations",
        )
    expected = float(expected_cost_bps) / 10_000.0
    errors = values - expected
    rmse = float(np.sqrt(np.mean(errors**2)))
    p95 = float(np.quantile(np.abs(errors), 0.95, method="linear"))
    return ExecutionCalibrationEvidence(
        "completed",
        len(values),
        float(expected_cost_bps),
        float(np.mean(values)),
        rmse,
        p95,
        rmse <= maximum_rmse and p95 <= maximum_p95_error,
        None,
    )


@dataclass(frozen=True, slots=True)
class RegimeResult:
    name: Literal["bear", "high_volatility", "normal"]
    sessions: int
    annualized_return: float
    benchmark_annualized_return: float
    maximum_drawdown: float
    passed: bool

    def to_json(self) -> dict[str, object]:
        return {
            "name": self.name,
            "sessions": self.sessions,
            "annualized_return": self.annualized_return,
            "benchmark_annualized_return": self.benchmark_annualized_return,
            "maximum_drawdown": self.maximum_drawdown,
            "passed": self.passed,
        }


@dataclass(frozen=True, slots=True)
class RegimeStressEvidence:
    status: Literal["completed", "unavailable"]
    observations: int
    regimes: tuple[RegimeResult, ...]
    worst_regime_drawdown: float | None
    passed: bool
    reason: str | None
    formula: str = "xnys-regime-stress-v1"

    def to_json(self) -> dict[str, object]:
        return {
            "formula": self.formula,
            "status": self.status,
            "observations": self.observations,
            "regimes": [item.to_json() for item in self.regimes],
            "worst_regime_drawdown": self.worst_regime_drawdown,
            "passed": self.passed,
            "reason": self.reason,
        }


def _annualized(values: np.ndarray) -> float:
    if len(values) == 0 or np.any(values <= -1.0):
        raise ValueError("regime returns are invalid")
    return float(np.prod(1.0 + values) ** (252.0 / len(values)) - 1.0)


def _maximum_drawdown(values: np.ndarray) -> float:
    levels = np.cumprod(1.0 + values)
    peaks = np.maximum.accumulate(np.concatenate(([1.0], levels)))
    drawdowns = 1.0 - np.concatenate(([1.0], levels)) / peaks
    return float(np.max(drawdowns))


def evaluate_regime_stress(
    candidate_returns: Sequence[float],
    benchmark_returns: Sequence[float],
    *,
    minimum_regime_sessions: int = 20,
    maximum_regime_drawdown: float = 0.25,
    maximum_annualized_underperformance: float = 0.15,
) -> RegimeStressEvidence:
    candidate = _finite(candidate_returns, "candidate regime returns")
    benchmark = _finite(benchmark_returns, "benchmark regime returns")
    if len(candidate) != len(benchmark) or len(candidate) < 126:
        raise ValueError("regime return histories are invalid")
    if np.any(candidate <= -1.0) or np.any(benchmark <= -1.0):
        raise ValueError("regime returns are invalid")
    if type(minimum_regime_sessions) is not int or minimum_regime_sessions < 5:
        raise ValueError("minimum regime sessions are invalid")
    benchmark_series = pd.Series(benchmark)
    levels = (1.0 + benchmark_series).cumprod()
    drawdown = levels.div(levels.cummax()).sub(1.0)
    volatility = benchmark_series.rolling(20, min_periods=20).std(ddof=1)
    finite_volatility = volatility.dropna()
    threshold = float(finite_volatility.quantile(0.75))
    # Regimes are mutually exclusive.  Volatility takes precedence because a
    # prolonged drawdown often remains below its peak after the acute stress
    # has passed; classifying every later observation as ``bear`` would erase
    # the distinct high-volatility sample that this test is meant to audit.
    high_volatility = volatility.ge(threshold).fillna(False).to_numpy()
    bear = drawdown.le(-0.10).to_numpy() & ~high_volatility
    normal = ~(bear | high_volatility)
    masks = (
        ("bear", bear),
        ("high_volatility", high_volatility),
        ("normal", normal),
    )
    if any(int(mask.sum()) < minimum_regime_sessions for _, mask in masks):
        return RegimeStressEvidence(
            "unavailable",
            len(candidate),
            (),
            None,
            False,
            "insufficient_regime_samples",
        )
    results: list[RegimeResult] = []
    for name, mask in masks:
        scoped_candidate = candidate[mask]
        scoped_benchmark = benchmark[mask]
        candidate_annualized = _annualized(scoped_candidate)
        benchmark_annualized = _annualized(scoped_benchmark)
        maximum_drawdown = _maximum_drawdown(scoped_candidate)
        passed = (
            maximum_drawdown <= maximum_regime_drawdown
            and candidate_annualized >= benchmark_annualized - maximum_annualized_underperformance
        )
        results.append(
            RegimeResult(
                name=name,  # type: ignore[arg-type]
                sessions=int(mask.sum()),
                annualized_return=candidate_annualized,
                benchmark_annualized_return=benchmark_annualized,
                maximum_drawdown=maximum_drawdown,
                passed=passed,
            )
        )
    worst = max(item.maximum_drawdown for item in results)
    return RegimeStressEvidence(
        "completed",
        len(candidate),
        tuple(results),
        worst,
        all(item.passed for item in results),
        None,
    )


__all__ = [
    "ExecutionCalibrationEvidence",
    "RegimeResult",
    "RegimeStressEvidence",
    "calibrate_execution_model",
    "evaluate_regime_stress",
]

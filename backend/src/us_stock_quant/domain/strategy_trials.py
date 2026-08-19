from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from statistics import NormalDist, mean, stdev
from typing import Literal


def _finite(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"strategy DSR {field} must be finite")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"strategy DSR {field} must be finite")
    return result


@dataclass(frozen=True, slots=True)
class StrategyDsrEvidence:
    status: Literal["completed", "unavailable"]
    trial_count: int
    fold_sharpes: tuple[float, ...] = ()
    mean_sharpe: float | None = None
    dispersion: float | None = None
    standard_error: float | None = None
    penalty: float | None = None
    probability: float | None = None
    formula: str = "strategy-dsr-v1"

    def __post_init__(self) -> None:
        if self.formula != "strategy-dsr-v1":
            raise ValueError("strategy DSR formula is invalid")
        if type(self.trial_count) is not int or self.trial_count < 1:
            raise ValueError("strategy DSR trial count is invalid")
        if self.status == "unavailable":
            if self.fold_sharpes or any(
                value is not None
                for value in (
                    self.mean_sharpe,
                    self.dispersion,
                    self.standard_error,
                    self.penalty,
                    self.probability,
                )
            ):
                raise ValueError("unavailable strategy DSR contains completed evidence")
            return
        if self.status != "completed" or len(self.fold_sharpes) != 5:
            raise ValueError("completed strategy DSR requires five fold Sharpes")
        recomputed = self._compute(self.fold_sharpes, self.trial_count)
        for field, expected in recomputed.items():
            actual = _finite(getattr(self, field), field.replace("_", " "))
            if not math.isclose(actual, expected, rel_tol=1e-12, abs_tol=1e-15):
                raise ValueError(f"strategy DSR {field} is not canonical")

    @staticmethod
    def _compute(values: Sequence[float], trial_count: int) -> dict[str, float]:
        folds = tuple(_finite(value, "fold Sharpe") for value in values)
        if len(folds) != 5:
            raise ValueError("completed strategy DSR requires five fold Sharpes")
        average = float(mean(folds))
        dispersion = float(stdev(folds))
        effective_dispersion = max(dispersion, 0.25)
        standard_error = effective_dispersion / math.sqrt(len(folds))
        penalty = (
            0.0
            if trial_count == 1
            else effective_dispersion * math.sqrt(2.0 * math.log(float(trial_count)))
        )
        probability = float(NormalDist().cdf((average - penalty) / standard_error))
        return {
            "mean_sharpe": average,
            "dispersion": dispersion,
            "standard_error": standard_error,
            "penalty": penalty,
            "probability": probability,
        }

    @classmethod
    def completed(cls, fold_sharpes: Sequence[float], *, trial_count: int) -> StrategyDsrEvidence:
        if type(trial_count) is not int or trial_count < 1:
            raise ValueError("strategy DSR trial count is invalid")
        folds = tuple(_finite(value, "fold Sharpe") for value in fold_sharpes)
        computed = cls._compute(folds, trial_count)
        return cls(
            status="completed",
            trial_count=trial_count,
            fold_sharpes=folds,
            **computed,
        )

    @classmethod
    def unavailable(cls, *, trial_count: int) -> StrategyDsrEvidence:
        return cls(status="unavailable", trial_count=trial_count)

    @classmethod
    def from_json(cls, value: Mapping[str, object]) -> StrategyDsrEvidence:
        if not isinstance(value, Mapping):
            raise ValueError("strategy DSR evidence must be an object")
        status = value.get("status")
        if status == "unavailable":
            if set(value) != {"formula", "status", "trial_count"}:
                raise ValueError("unavailable strategy DSR keys are invalid")
            return cls(
                formula=value.get("formula"),  # type: ignore[arg-type]
                status="unavailable",
                trial_count=value.get("trial_count"),  # type: ignore[arg-type]
            )
        expected = {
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
        if status != "completed" or set(value) != expected:
            raise ValueError("completed strategy DSR keys are invalid")
        folds = value["fold_sharpes"]
        if not isinstance(folds, (tuple, list)):
            raise ValueError("strategy DSR fold Sharpes are invalid")
        return cls(
            formula=value["formula"],  # type: ignore[arg-type]
            status="completed",
            trial_count=value["trial_count"],  # type: ignore[arg-type]
            fold_sharpes=tuple(folds),  # type: ignore[arg-type]
            mean_sharpe=value["mean_sharpe"],  # type: ignore[arg-type]
            dispersion=value["dispersion"],  # type: ignore[arg-type]
            standard_error=value["standard_error"],  # type: ignore[arg-type]
            penalty=value["penalty"],  # type: ignore[arg-type]
            probability=value["probability"],  # type: ignore[arg-type]
        )

    def to_json(self) -> dict[str, object]:
        if self.status == "unavailable":
            return {
                "formula": self.formula,
                "status": self.status,
                "trial_count": self.trial_count,
            }
        return {
            "formula": self.formula,
            "status": self.status,
            "fold_sharpes": list(self.fold_sharpes),
            "trial_count": self.trial_count,
            "mean_sharpe": self.mean_sharpe,
            "dispersion": self.dispersion,
            "standard_error": self.standard_error,
            "penalty": self.penalty,
            "probability": self.probability,
        }


__all__ = ["StrategyDsrEvidence"]

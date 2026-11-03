from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

import pandas as pd

from us_stock_quant.domain.signals import canonical_checksum


@dataclass(frozen=True, slots=True)
class FactorBlendCandidate:
    factor_version_id: str
    evaluation_id: str
    family: str
    robustness_lower_bound: float
    development_oos_returns: tuple[float, ...]

    def __post_init__(self) -> None:
        returns = tuple(self.development_oos_returns)
        if (
            not self.factor_version_id
            or not self.evaluation_id
            or not self.family
            or not math.isfinite(self.robustness_lower_bound)
            or len(returns) < 3
            or any(not math.isfinite(item) for item in returns)
        ):
            raise ValueError("factor blend candidate evidence is invalid")
        object.__setattr__(self, "development_oos_returns", returns)


@dataclass(frozen=True, slots=True)
class FactorBlendResult:
    state: str
    included_factor_ids: tuple[str, ...]
    weights: Mapping[str, float]
    excluded: Mapping[str, str]
    correlation_evidence_checksum: str
    checksum: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "weights", MappingProxyType(dict(self.weights)))
        object.__setattr__(self, "excluded", MappingProxyType(dict(self.excluded)))


class FactorFamilyEqualCompiler:
    """Predeclared family-equal blend; it never searches return-maximizing weights."""

    maximum_rank_correlation = 0.85
    minimum_families = 3

    def compile(self, candidates: tuple[FactorBlendCandidate, ...]) -> FactorBlendResult:
        if not isinstance(candidates, tuple) or len(
            {item.factor_version_id for item in candidates}
        ) != len(candidates):
            raise ValueError("factor blend candidates must be a unique tuple")
        selected: list[FactorBlendCandidate] = []
        excluded: dict[str, str] = {}
        correlations: list[dict[str, object]] = []
        for candidate in candidates:
            correlated = None
            correlated_value = 0.0
            for existing in selected:
                if existing.family != candidate.family:
                    continue
                correlation = self._rank_correlation(
                    existing.development_oos_returns,
                    candidate.development_oos_returns,
                )
                correlations.append(
                    {
                        "left": existing.factor_version_id,
                        "right": candidate.factor_version_id,
                        "rank_correlation": correlation,
                    }
                )
                if correlation > self.maximum_rank_correlation:
                    correlated = existing
                    correlated_value = correlation
                    break
            if correlated is None:
                selected.append(candidate)
                continue
            if candidate.robustness_lower_bound > correlated.robustness_lower_bound:
                selected[selected.index(correlated)] = candidate
                excluded[correlated.factor_version_id] = "correlated_lower_robustness"
            else:
                excluded[candidate.factor_version_id] = "correlated_lower_robustness"
            correlations[-1]["decision_threshold"] = self.maximum_rank_correlation
            correlations[-1]["observed"] = correlated_value
        families = tuple(dict.fromkeys(item.family for item in selected))
        correlation_checksum = canonical_checksum(
            {
                "authority": "northstar-factor-family-correlation-v1",
                "threshold": self.maximum_rank_correlation,
                "pairs": correlations,
            }
        )
        if len(families) < self.minimum_families:
            return self._result(
                "blocked_insufficient_families",
                (),
                {},
                excluded,
                correlation_checksum,
            )
        family_weight = 1.0 / len(families)
        weights: dict[str, float] = {}
        for family in families:
            members = tuple(item for item in selected if item.family == family)
            for member in members:
                weights[member.factor_version_id] = family_weight / len(members)
        return self._result(
            "created",
            tuple(item.factor_version_id for item in selected),
            weights,
            excluded,
            correlation_checksum,
        )

    @staticmethod
    def _rank_correlation(left: tuple[float, ...], right: tuple[float, ...]) -> float:
        if len(left) != len(right):
            raise ValueError("factor blend correlation axes do not match")
        result = (
            pd.Series(left).rank(method="average").corr(pd.Series(right).rank(method="average"))
        )
        return 0.0 if pd.isna(result) else float(result)

    @staticmethod
    def _result(
        state: str,
        included: tuple[str, ...],
        weights: Mapping[str, float],
        excluded: Mapping[str, str],
        correlation_checksum: str,
    ) -> FactorBlendResult:
        payload = {
            "authority": "northstar-factor-family-equal-v1",
            "state": state,
            "included_factor_ids": list(included),
            "weights": dict(weights),
            "excluded": dict(excluded),
            "correlation_evidence_checksum": correlation_checksum,
        }
        return FactorBlendResult(
            state,
            included,
            weights,
            excluded,
            correlation_checksum,
            canonical_checksum(payload),
        )


__all__ = [
    "FactorBlendCandidate",
    "FactorBlendResult",
    "FactorFamilyEqualCompiler",
]

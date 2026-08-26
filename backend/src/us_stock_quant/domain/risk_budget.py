from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType

import numpy as np


@dataclass(frozen=True, slots=True)
class RiskBudgetWeights:
    weights: Mapping[str, float]
    shrinkage: float
    observations: int
    formula: str = "ledoit-wolf-shrinkage-inverse-vol-v1"


def shrinkage_inverse_volatility_weights(
    returns: np.ndarray,
    *,
    symbols: Sequence[str],
    maximum_weight: float,
) -> RiskBudgetWeights:
    values = np.asarray(returns, dtype=float)
    if values.ndim != 2 or values.shape[1] != len(symbols):
        raise ValueError("return matrix and symbols are inconsistent")
    if values.shape[0] < 60:
        raise ValueError("at least 60 observations are required")
    if not np.isfinite(values).all():
        raise ValueError("returns must be finite")
    if not 0 < maximum_weight <= 1 or maximum_weight * len(symbols) < 1:
        raise ValueError("maximum weight cannot produce a fully invested portfolio")
    centered = values - values.mean(axis=0)
    observations, assets = centered.shape
    covariance = centered.T @ centered / observations
    mean_variance = float(np.trace(covariance)) / assets
    target = mean_variance * np.eye(assets)
    delta = float(np.square(covariance - target).sum()) / assets
    squared = np.square(centered)
    beta_estimate = (
        float((squared.T @ squared / observations - np.square(covariance)).sum())
        / (assets * observations)
    )
    beta = min(max(beta_estimate, 0.0), delta)
    shrinkage = 0.0 if delta <= np.finfo(float).eps else beta / delta
    shrunk = (1.0 - shrinkage) * covariance + shrinkage * target
    variances = np.diag(shrunk)
    if np.any(variances <= np.finfo(float).eps):
        raise ValueError("return variance is insufficient")
    raw = 1.0 / np.sqrt(np.diag(shrunk))
    raw /= raw.sum()
    weights = raw.copy()
    free = np.ones(len(weights), dtype=bool)
    while np.any(weights > maximum_weight + 1e-12):
        capped = free & (weights > maximum_weight)
        weights[capped] = maximum_weight
        free[capped] = False
        remaining = 1.0 - float(weights[~free].sum())
        if not np.any(free):
            break
        free_raw = raw[free]
        weights[free] = remaining * free_raw / free_raw.sum()
    weights /= weights.sum()
    return RiskBudgetWeights(
        MappingProxyType({symbol: float(weights[index]) for index, symbol in enumerate(symbols)}),
        shrinkage,
        values.shape[0],
    )

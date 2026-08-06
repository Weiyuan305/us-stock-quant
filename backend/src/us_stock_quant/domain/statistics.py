from __future__ import annotations

import math

import numpy as np
import pandas as pd

from us_stock_quant.domain.errors import InsufficientDataError


def winsorize_series(values: pd.Series, *, lower: float = 0.025, upper: float = 0.975) -> pd.Series:
    usable = pd.to_numeric(values, errors="coerce").dropna()
    if usable.empty:
        return pd.Series(np.nan, index=values.index, dtype=float)
    low, high = usable.quantile([lower, upper])
    return pd.to_numeric(values, errors="coerce").clip(lower=low, upper=high)


def percentile_score(values: pd.Series, *, higher_is_better: bool = True) -> pd.Series:
    numeric = pd.to_numeric(values, errors="coerce")
    usable_count = int(numeric.notna().sum())
    if usable_count == 0:
        return pd.Series(np.nan, index=values.index, dtype=float)
    if usable_count == 1:
        return pd.Series(np.where(numeric.notna(), 50.0, np.nan), index=values.index)
    ranks = numeric.rank(method="average", ascending=higher_is_better, na_option="keep")
    return (ranks - 1.0) / (usable_count - 1.0) * 100.0


def weighted_available_score(
    values: dict[str, float | None], weights: dict[str, float]
) -> tuple[float | None, float]:
    total_weight = sum(weights.values())
    available = {
        key: float(value)
        for key, value in values.items()
        if key in weights and value is not None and math.isfinite(float(value))
    }
    available_weight = sum(weights[key] for key in available)
    coverage = available_weight / total_weight if total_weight else 0.0
    if available_weight == 0:
        return None, coverage
    score = sum(available[key] * weights[key] for key in available) / available_weight
    return score, coverage


def annualized_volatility(returns: pd.Series, *, periods: int = 252) -> float:
    usable = pd.to_numeric(returns, errors="coerce").dropna()
    if len(usable) < 2:
        raise InsufficientDataError("at least two returns are required")
    return float(usable.std(ddof=1) * np.sqrt(periods))


def maximum_drawdown(prices: pd.Series) -> float:
    usable = pd.to_numeric(prices, errors="coerce").dropna()
    if usable.empty:
        raise InsufficientDataError("at least one price is required")
    if (usable <= 0).any():
        raise ValueError("prices must be positive")
    drawdowns = usable / usable.cummax() - 1.0
    return float(-drawdowns.min())


def beta(returns: pd.Series, benchmark_returns: pd.Series) -> float:
    aligned = pd.concat(
        [
            pd.to_numeric(returns, errors="coerce").rename("asset"),
            pd.to_numeric(benchmark_returns, errors="coerce").rename("benchmark"),
        ],
        axis=1,
        join="inner",
    ).dropna()
    if len(aligned) < 2:
        raise InsufficientDataError("at least two aligned returns are required")
    variance = float(aligned["benchmark"].var(ddof=1))
    if variance <= 0:
        raise InsufficientDataError("benchmark variance must be positive")
    return float(aligned.cov(ddof=1).loc["asset", "benchmark"] / variance)

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from importlib.metadata import version

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class QuantstatsParityReport:
    versions: Mapping[str, str]
    northstar_sharpe: float
    quantstats_sharpe: float
    sharpe_difference: float
    northstar_maximum_drawdown: float
    quantstats_maximum_drawdown: float
    drawdown_difference: float


@dataclass(frozen=True)
class SkfolioParityReport:
    versions: Mapping[str, str]
    northstar_returns: tuple[float, ...]
    skfolio_returns: tuple[float, ...]
    northstar_weights: tuple[float, ...]
    skfolio_weights: tuple[float, ...]
    maximum_return_difference: float
    maximum_weight_difference: float
    time_order_preserved: bool


def compare_quantstats(returns: pd.Series) -> QuantstatsParityReport:
    """Compare the deterministic Northstar metrics with pinned QuantStats.

    This adapter is intentionally isolated from the product runtime. It accepts
    local values only and never invokes plotting, downloads, or pandas monkey
    patches.
    """

    values = _validated_returns(returns)

    import quantstats as qs

    northstar_sharpe = float(values.mean() / values.std(ddof=1) * math.sqrt(252.0))
    quantstats_sharpe = float(
        qs.stats.sharpe(values, rf=0.0, periods=252, annualize=True, smart=False)
    )

    prices = pd.concat(
        (
            pd.Series([1.0], index=[values.index[0] - pd.Timedelta(days=1)]),
            (1.0 + values).cumprod(),
        )
    )
    northstar_drawdown = float(abs(prices.div(prices.cummax()).sub(1.0).min()))
    quantstats_drawdown = float(abs(qs.stats.max_drawdown(prices)))

    return QuantstatsParityReport(
        versions={"quantstats": version("quantstats")},
        northstar_sharpe=northstar_sharpe,
        quantstats_sharpe=quantstats_sharpe,
        sharpe_difference=abs(northstar_sharpe - quantstats_sharpe),
        northstar_maximum_drawdown=northstar_drawdown,
        quantstats_maximum_drawdown=quantstats_drawdown,
        drawdown_difference=abs(northstar_drawdown - quantstats_drawdown),
    )


def compare_skfolio_portfolio(
    returns: pd.DataFrame,
    weights: pd.Series,
) -> SkfolioParityReport:
    """Cross-check fixed-weight portfolio arithmetic without reordering sessions."""

    frame, aligned_weights = _validated_portfolio_inputs(returns, weights)

    from skfolio import Portfolio

    northstar_returns = frame.to_numpy(dtype=float) @ aligned_weights.to_numpy(dtype=float)
    portfolio = Portfolio(X=frame, weights=aligned_weights)
    skfolio_returns = np.asarray(portfolio.returns, dtype=float)
    skfolio_weights = np.asarray(portfolio.weights, dtype=float)
    northstar_weights = aligned_weights.to_numpy(dtype=float)

    if skfolio_returns.shape != northstar_returns.shape:
        raise ValueError("skfolio returned an unexpected number of observations")
    if skfolio_weights.shape != northstar_weights.shape:
        raise ValueError("skfolio returned an unexpected number of weights")

    return SkfolioParityReport(
        versions={"skfolio": version("skfolio")},
        northstar_returns=tuple(float(item) for item in northstar_returns),
        skfolio_returns=tuple(float(item) for item in skfolio_returns),
        northstar_weights=tuple(float(item) for item in northstar_weights),
        skfolio_weights=tuple(float(item) for item in skfolio_weights),
        maximum_return_difference=float(np.max(np.abs(northstar_returns - skfolio_returns))),
        maximum_weight_difference=float(np.max(np.abs(northstar_weights - skfolio_weights))),
        time_order_preserved=bool(
            frame.index.is_monotonic_increasing
            and frame.index.is_unique
            and np.array_equal(skfolio_returns, northstar_returns)
        ),
    )


def _validated_returns(returns: pd.Series) -> pd.Series:
    if not isinstance(returns, pd.Series):
        raise TypeError("returns must be a pandas Series")
    values = returns.astype(float, copy=True)
    if len(values) < 2 or not np.isfinite(values.to_numpy()).all():
        raise ValueError("returns must be finite and contain at least two observations")
    if float(values.std(ddof=1)) <= 0:
        raise ValueError("returns must have non-zero sample volatility")
    if not isinstance(values.index, pd.DatetimeIndex):
        values.index = pd.date_range("2000-01-03", periods=len(values), freq="B")
    if not values.index.is_monotonic_increasing or not values.index.is_unique:
        raise ValueError("return sessions must be unique and increasing")
    return values


def _validated_portfolio_inputs(
    returns: pd.DataFrame,
    weights: pd.Series,
) -> tuple[pd.DataFrame, pd.Series]:
    if not isinstance(returns, pd.DataFrame) or not isinstance(weights, pd.Series):
        raise TypeError("returns and weights must be pandas objects")
    if returns.empty or len(returns) < 2:
        raise ValueError("returns must contain at least two observations")
    if tuple(weights.index) != tuple(returns.columns):
        raise ValueError("weights must exactly match return columns")
    frame = returns.astype(float, copy=True)
    aligned_weights = weights.astype(float, copy=True)
    if not np.isfinite(frame.to_numpy()).all() or not np.isfinite(aligned_weights.to_numpy()).all():
        raise ValueError("returns and weights must be finite")
    if not frame.index.is_monotonic_increasing or not frame.index.is_unique:
        raise ValueError("return sessions must be unique and increasing")
    if not math.isclose(float(aligned_weights.sum()), 1.0, rel_tol=0.0, abs_tol=1e-12):
        raise ValueError("weights must sum to one")
    return frame, aligned_weights

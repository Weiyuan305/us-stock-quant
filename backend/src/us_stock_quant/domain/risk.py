from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from us_stock_quant.domain.errors import DomainValidationError, InsufficientDataError
from us_stock_quant.domain.statistics import beta, maximum_drawdown


@dataclass(frozen=True)
class PortfolioRisk:
    weights: dict[str, float]
    volatility: float
    beta: float
    maximum_drawdown: float
    position_concentration: float
    sector_weights: dict[str, float]
    correlation: pd.DataFrame
    risk_contributions: dict[str, float]
    turnover: float


def _normalize_weights(weights: dict[str, float]) -> dict[str, float]:
    if not weights or any(value < 0 for value in weights.values()):
        raise DomainValidationError("portfolio weights must be nonnegative and nonempty")
    total = sum(weights.values())
    if total <= 0:
        raise DomainValidationError("portfolio weight total must be positive")
    return {ticker: value / total for ticker, value in weights.items()}


def analyze_return_risk(
    weights: dict[str, float],
    returns: pd.DataFrame,
    benchmark_returns: pd.Series,
    sectors: dict[str, str],
    *,
    target_weights: dict[str, float] | None = None,
) -> PortfolioRisk:
    normalized = _normalize_weights(weights)
    tickers = sorted(normalized)
    missing = sorted(set(tickers).difference(returns.columns))
    if missing:
        raise InsufficientDataError(
            "return history is missing portfolio symbols", details={"tickers": missing}
        )
    aligned = returns[tickers].apply(pd.to_numeric, errors="coerce").dropna(how="any")
    benchmark = pd.to_numeric(benchmark_returns, errors="coerce").reindex(aligned.index)
    combined = pd.concat([aligned, benchmark.rename("_benchmark")], axis=1).dropna()
    if len(combined) < 2:
        raise InsufficientDataError("at least two aligned portfolio observations are required")
    aligned = combined[tickers]
    benchmark = combined["_benchmark"]

    vector = np.array([normalized[ticker] for ticker in tickers], dtype=float)
    covariance = aligned.cov().to_numpy(dtype=float) * 252.0
    variance = float(vector @ covariance @ vector)
    volatility = float(np.sqrt(max(variance, 0.0)))
    portfolio_returns = pd.Series(aligned.to_numpy() @ vector, index=aligned.index)
    portfolio_beta = beta(portfolio_returns, benchmark)
    wealth = (1.0 + portfolio_returns).cumprod()

    if volatility > 0:
        contributions = vector * (covariance @ vector) / volatility
    else:
        contributions = np.zeros_like(vector)
    risk_contributions = {
        ticker: float(contribution)
        for ticker, contribution in zip(tickers, contributions, strict=True)
    }

    sector_weights: dict[str, float] = {}
    for ticker, weight in normalized.items():
        sector = sectors.get(ticker, "Unknown")
        sector_weights[sector] = sector_weights.get(sector, 0.0) + weight
    sector_weights = dict(sorted(sector_weights.items()))

    turnover = 0.0
    if target_weights is not None:
        target = _normalize_weights(target_weights)
        all_tickers = set(normalized) | set(target)
        turnover = 0.5 * sum(
            abs(normalized.get(ticker, 0.0) - target.get(ticker, 0.0)) for ticker in all_tickers
        )

    return PortfolioRisk(
        weights=normalized,
        volatility=volatility,
        beta=portfolio_beta,
        maximum_drawdown=maximum_drawdown(wealth),
        position_concentration=sum(weight**2 for weight in normalized.values()),
        sector_weights=sector_weights,
        correlation=aligned.corr(),
        risk_contributions=risk_contributions,
        turnover=turnover,
    )

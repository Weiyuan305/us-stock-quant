from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date

import numpy as np
import pandas as pd


@dataclass(frozen=True, slots=True)
class PerformanceMetrics:
    cagr: float
    annualized_volatility: float
    sharpe: float | None
    sortino: float | None
    maximum_drawdown: float
    recovery_date: date | None
    beta: float | None
    information_ratio: float | None
    monthly_win_rate: float | None
    turnover: float
    costs: float


@dataclass(frozen=True, slots=True)
class PerformanceReport:
    full: PerformanceMetrics
    benchmark: PerformanceMetrics
    development: PerformanceMetrics | None
    holdout: PerformanceMetrics | None
    excess_return: float


def _metrics(
    nav: pd.Series,
    benchmark: pd.Series | None = None,
    *,
    turnover: float = 0.0,
    costs: float = 0.0,
) -> PerformanceMetrics:
    clean = pd.to_numeric(nav, errors="coerce").dropna().sort_index()
    if len(clean) < 2 or clean.iloc[0] <= 0:
        return PerformanceMetrics(
            0.0, 0.0, None, None, 0.0, None, None, None, None, turnover, costs
        )
    returns = clean.pct_change(fill_method=None).dropna()
    elapsed_days = max(1, (pd.Timestamp(clean.index[-1]) - pd.Timestamp(clean.index[0])).days)
    cagr = float((clean.iloc[-1] / clean.iloc[0]) ** (365.25 / elapsed_days) - 1.0)
    volatility = float(returns.std(ddof=1) * np.sqrt(252)) if len(returns) > 1 else 0.0
    sharpe = (
        float(returns.mean() / returns.std(ddof=1) * np.sqrt(252))
        if returns.std(ddof=1) > 1e-12
        else None
    )
    downside = returns[returns < 0]
    sortino = (
        float(returns.mean() / downside.std(ddof=1) * np.sqrt(252))
        if len(downside) > 1 and downside.std(ddof=1) > 1e-12
        else None
    )
    drawdown = clean / clean.cummax() - 1.0
    maximum_drawdown = float(-drawdown.min())
    recovery_date: date | None = None
    if maximum_drawdown > 0:
        trough = drawdown.idxmin()
        prior_peak = clean.loc[:trough].max()
        recovered = clean.loc[trough:][clean.loc[trough:] >= prior_peak]
        if not recovered.empty:
            recovery_date = pd.Timestamp(recovered.index[0]).date()

    metric_beta: float | None = None
    information_ratio: float | None = None
    if benchmark is not None:
        benchmark_returns = pd.to_numeric(benchmark, errors="coerce").pct_change(fill_method=None)
        aligned = pd.concat(
            [returns.rename("asset"), benchmark_returns.rename("benchmark")], axis=1
        ).dropna()
        if len(aligned) > 1:
            variance = float(aligned["benchmark"].var(ddof=1))
            if variance > 1e-12:
                metric_beta = float(aligned.cov().loc["asset", "benchmark"] / variance)
            excess = aligned["asset"] - aligned["benchmark"]
            if excess.std(ddof=1) > 1e-12:
                information_ratio = float(excess.mean() / excess.std(ddof=1) * np.sqrt(252))

    monthly = clean.resample("ME").last().pct_change(fill_method=None).dropna()
    monthly_win_rate = float((monthly > 0).mean()) if not monthly.empty else None
    return PerformanceMetrics(
        cagr,
        volatility,
        sharpe,
        sortino,
        maximum_drawdown,
        recovery_date,
        metric_beta,
        information_ratio,
        monthly_win_rate,
        turnover,
        costs,
    )


def compute_performance(
    nav: pd.Series,
    benchmark_nav: pd.Series,
    *,
    turnover: float = 0.0,
    costs: float = 0.0,
    development_end: date = date(2021, 12, 31),
) -> PerformanceReport:
    clean = pd.to_numeric(nav, errors="coerce").dropna().sort_index()
    benchmark = pd.to_numeric(benchmark_nav, errors="coerce").dropna().sort_index()
    full = _metrics(clean, benchmark, turnover=turnover, costs=costs)
    benchmark_metrics = _metrics(benchmark)
    cutoff = pd.Timestamp(development_end)
    development_nav = clean[clean.index <= cutoff]
    holdout_nav = clean[clean.index > cutoff]
    development = _metrics(development_nav, benchmark) if len(development_nav) >= 2 else None
    holdout = _metrics(holdout_nav, benchmark) if len(holdout_nav) >= 2 else None
    if development is not None:
        development = replace(development, turnover=turnover, costs=costs)
    if holdout is not None:
        holdout = replace(holdout, turnover=turnover, costs=costs)
    return PerformanceReport(
        full=full,
        benchmark=benchmark_metrics,
        development=development,
        holdout=holdout,
        excess_return=full.cagr - benchmark_metrics.cagr,
    )

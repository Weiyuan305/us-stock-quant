from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING

import pandas as pd

from us_stock_quant.domain.errors import InsufficientDataError
from us_stock_quant.domain.factor_judge import evaluate_expression
from us_stock_quant.domain.statistics import (
    annualized_volatility,
    beta,
    maximum_drawdown,
    percentile_score,
    weighted_available_score,
    winsorize_series,
)

if TYPE_CHECKING:
    from us_stock_quant.application.active_strategy import ResolvedStrategy

MOMENTUM_WEIGHTS = {"momentum_12_1": 0.60, "momentum_6_1": 0.40}
QUALITY_WEIGHTS = {
    "roe": 0.30,
    "net_margin": 0.25,
    "fcf_margin": 0.25,
    "debt_to_equity": 0.20,
}
VALUE_WEIGHTS = {"earnings_yield": 0.50, "fcf_yield": 0.50}
RISK_WEIGHTS = {"volatility_63d": 0.40, "max_drawdown_252d": 0.35, "beta_252d": 0.25}
GROUP_WEIGHTS = {"momentum": 0.35, "quality": 0.25, "value": 0.15, "risk": 0.25}


@dataclass(frozen=True, slots=True)
class PriceFactors:
    momentum_12_1: float
    momentum_6_1: float
    momentum: float
    volatility_63d: float
    max_drawdown_252d: float
    beta_252d: float
    observed_at: datetime


def compute_price_factors(
    adjusted_close: pd.Series,
    benchmark_adjusted_close: pd.Series,
    *,
    observed_at: datetime | None = None,
) -> PriceFactors:
    prices = pd.to_numeric(adjusted_close, errors="coerce").dropna()
    benchmark = pd.to_numeric(benchmark_adjusted_close, errors="coerce").dropna()
    if len(prices) < 253:
        raise InsufficientDataError("253 sessions are required for 12-1 momentum")

    momentum_12_1 = float(prices.iloc[-22] / prices.iloc[-253] - 1.0)
    momentum_6_1 = float(prices.iloc[-22] / prices.iloc[-127] - 1.0)
    asset_returns = prices.pct_change(fill_method=None).dropna()
    benchmark_returns = benchmark.pct_change(fill_method=None).dropna()
    return PriceFactors(
        momentum_12_1=momentum_12_1,
        momentum_6_1=momentum_6_1,
        momentum=momentum_12_1 * 0.6 + momentum_6_1 * 0.4,
        volatility_63d=annualized_volatility(asset_returns.iloc[-63:]),
        max_drawdown_252d=maximum_drawdown(prices.iloc[-252:]),
        beta_252d=beta(asset_returns.iloc[-252:], benchmark_returns.iloc[-252:]),
        observed_at=observed_at or datetime.now(UTC),
    )


def _score_column(values: pd.Series, *, higher_is_better: bool = True) -> pd.Series:
    return percentile_score(winsorize_series(values), higher_is_better=higher_is_better)


def _value_score_input(values: pd.Series) -> pd.Series:
    numeric = pd.to_numeric(values, errors="coerce")
    positive = numeric[numeric > 0]
    if positive.empty:
        return numeric.where(numeric > 0)
    floor = float(positive.min()) - max(abs(float(positive.min())) * 0.01, 1e-12)
    return numeric.where(numeric > 0, floor)


def score_price_strategy(frame: pd.DataFrame) -> pd.DataFrame:
    required = {
        "ticker",
        "sector",
        *MOMENTUM_WEIGHTS,
        *RISK_WEIGHTS,
    }
    missing = sorted(required.difference(frame.columns))
    if missing:
        raise ValueError(f"missing price factor columns: {', '.join(missing)}")
    result = frame.copy()
    for factor in MOMENTUM_WEIGHTS:
        result[f"{factor}_score"] = _score_column(result[factor])
    result["volatility_63d_score"] = _score_column(result["volatility_63d"], higher_is_better=False)
    result["max_drawdown_252d_score"] = _score_column(
        result["max_drawdown_252d"], higher_is_better=False
    )
    beta_preference = 1.0 / (1.0 + pd.to_numeric(result["beta_252d"], errors="coerce").abs())
    result["beta_252d_score"] = _score_column(beta_preference)

    momentum_scores: list[float | None] = []
    risk_scores: list[float | None] = []
    final_scores: list[float | None] = []
    for index in result.index:
        momentum, _ = weighted_available_score(
            {
                factor: (
                    None
                    if pd.isna(result.loc[index, f"{factor}_score"])
                    else float(result.loc[index, f"{factor}_score"])
                )
                for factor in MOMENTUM_WEIGHTS
            },
            MOMENTUM_WEIGHTS,
        )
        risk, _ = weighted_available_score(
            {
                factor: (
                    None
                    if pd.isna(result.loc[index, f"{factor}_score"])
                    else float(result.loc[index, f"{factor}_score"])
                )
                for factor in RISK_WEIGHTS
            },
            RISK_WEIGHTS,
        )
        momentum_scores.append(momentum)
        risk_scores.append(risk)
        final_scores.append(
            None if momentum is None or risk is None else momentum * 0.65 + risk * 0.35
        )
    result["momentum_score"] = momentum_scores
    result["risk_score"] = risk_scores
    result["score"] = final_scores
    return result.sort_values(["score", "ticker"], ascending=[False, True]).reset_index(drop=True)


def score_strategy(frame: pd.DataFrame, resolved_strategy: ResolvedStrategy) -> pd.DataFrame:
    from us_stock_quant.application.active_strategy import ResolvedStrategy

    if not isinstance(resolved_strategy, ResolvedStrategy):
        raise ValueError("resolved strategy is required")
    required = {"ticker", "sector"}
    missing = sorted(required.difference(frame.columns))
    if missing:
        raise ValueError(f"missing strategy score columns: {', '.join(missing)}")
    if frame.empty:
        return frame.copy()
    if frame["ticker"].duplicated().any():
        raise ValueError("strategy score tickers must be unique")
    if resolved_strategy.version_id == "strategy-price-baseline-v2":
        result = score_price_strategy(frame)
        result["rank"] = range(1, len(result) + 1)
        return result

    result = frame.copy(deep=True)
    features = result.copy(deep=True)
    if "session" not in features:
        features["session"] = date(1970, 1, 1)
    contributions: list[pd.Series] = []
    available_weight = pd.Series(0.0, index=result.index, dtype=float)
    recipes = {item.version_id: item.recipe for item in resolved_strategy.factors}
    for link in resolved_strategy.recipe.factors:
        values = evaluate_expression(recipes[link.factor_version_id].expression, features)
        result[link.factor_version_id] = values
        usable = values.notna()
        available_weight = available_weight.add(usable.astype(float) * link.weight)
        contributions.append(values.mul(link.weight * link.direction))
    result["factor_coverage"] = available_weight
    result["score"] = pd.concat(contributions, axis=1).sum(axis=1, min_count=len(contributions))
    result.loc[available_weight < 1.0 - 1e-12, "score"] = pd.NA
    result = result.sort_values(["score", "ticker"], ascending=[False, True], na_position="last")
    result = result.reset_index(drop=True)
    result["rank"] = result["score"].notna().cumsum().where(result["score"].notna())
    return result


def normalize_factor_groups(frame: pd.DataFrame) -> pd.DataFrame:
    result = frame.copy()
    normalized: dict[str, pd.Series] = {}
    for column in MOMENTUM_WEIGHTS:
        normalized[column] = _score_column(result[column])
    for column in QUALITY_WEIGHTS:
        normalized[column] = _score_column(
            result[column], higher_is_better=column != "debt_to_equity"
        )
    for column in VALUE_WEIGHTS:
        normalized[column] = _score_column(_value_score_input(result[column]))
    normalized["volatility_63d"] = _score_column(result["volatility_63d"], higher_is_better=False)
    normalized["max_drawdown_252d"] = _score_column(
        result["max_drawdown_252d"], higher_is_better=False
    )
    beta_preference = 1.0 / (1.0 + pd.to_numeric(result["beta_252d"], errors="coerce").abs())
    normalized["beta_252d"] = _score_column(beta_preference)

    for factor, values in normalized.items():
        result[f"{factor}_score"] = values

    group_specs = {
        "momentum": MOMENTUM_WEIGHTS,
        "quality": QUALITY_WEIGHTS,
        "value": VALUE_WEIGHTS,
        "risk": RISK_WEIGHTS,
    }
    group_scores: dict[str, list[float | None]] = {group: [] for group in group_specs}
    group_coverages: dict[str, list[float]] = {group: [] for group in group_specs}
    total_scores: list[float | None] = []
    factor_coverages: list[float] = []

    for index in result.index:
        scores_for_total: dict[str, float | None] = {}
        coverage_total = 0.0
        for group, weights in group_specs.items():
            values = {
                factor: (
                    None
                    if pd.isna(result.loc[index, f"{factor}_score"])
                    else float(result.loc[index, f"{factor}_score"])
                )
                for factor in weights
            }
            group_score, group_coverage = weighted_available_score(values, weights)
            group_scores[group].append(group_score)
            group_coverages[group].append(group_coverage)
            scores_for_total[group] = group_score
            coverage_total += GROUP_WEIGHTS[group] * group_coverage
        total_score, _ = weighted_available_score(scores_for_total, GROUP_WEIGHTS)
        total_scores.append(total_score if coverage_total >= 0.70 else None)
        factor_coverages.append(coverage_total)

    for group in group_specs:
        result[f"{group}_score"] = group_scores[group]
        result[f"{group}_coverage"] = group_coverages[group]
    result["total_score"] = total_scores
    result["factor_coverage"] = factor_coverages
    return result

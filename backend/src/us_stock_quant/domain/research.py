from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from us_stock_quant.domain.errors import DomainValidationError


@dataclass(frozen=True, slots=True)
class FactorStudy:
    ic: dict[int, float | None]
    rank_ic: dict[int, float | None]
    icir: dict[int, float | None]
    quintile_returns: dict[int, dict[int, float]]
    spread: dict[int, float | None]
    coverage: float
    turnover: float | None
    stability: float | None


def _safe_mean(values: list[float]) -> float | None:
    return float(np.mean(values)) if values else None


def analyze_factor(frame: pd.DataFrame, *, horizons: tuple[int, ...] = (1, 5, 20)) -> FactorStudy:
    required = {"as_of", "ticker", "factor", "feature_observed_at"} | {
        f"future_return_{horizon}d" for horizon in horizons
    }
    missing = sorted(required.difference(frame.columns))
    if missing:
        raise DomainValidationError(
            "factor study columns are missing", details={"columns": missing}
        )
    working = frame.copy()
    working["as_of"] = pd.to_datetime(working["as_of"])
    working["feature_observed_at"] = pd.to_datetime(working["feature_observed_at"])
    if (working["feature_observed_at"] > working["as_of"]).any():
        raise DomainValidationError("lookahead detected: feature observed after as-of date")

    ic: dict[int, float | None] = {}
    rank_ic: dict[int, float | None] = {}
    icir: dict[int, float | None] = {}
    quintiles: dict[int, dict[int, float]] = {}
    spreads: dict[int, float | None] = {}
    all_ic_values: list[float] = []

    for horizon in horizons:
        future_column = f"future_return_{horizon}d"
        pearson_by_date: list[float] = []
        rank_by_date: list[float] = []
        quintile_rows: list[pd.DataFrame] = []
        for _, cross_section in working.groupby("as_of", sort=True):
            usable = (
                cross_section[["factor", future_column]]
                .apply(pd.to_numeric, errors="coerce")
                .dropna()
            )
            if len(usable) < 3 or usable["factor"].nunique() < 2:
                continue
            pearson = float(usable["factor"].corr(usable[future_column], method="pearson"))
            rank_value = float(
                usable["factor"]
                .rank(method="average")
                .corr(usable[future_column].rank(method="average"), method="pearson")
            )
            if np.isfinite(pearson):
                pearson_by_date.append(pearson)
                all_ic_values.append(pearson)
            if np.isfinite(rank_value):
                rank_by_date.append(rank_value)
            bucket_count = min(5, len(usable))
            bucketed = usable.copy()
            bucketed["quintile"] = pd.qcut(
                bucketed["factor"].rank(method="first"),
                q=bucket_count,
                labels=range(1, bucket_count + 1),
            ).astype(int)
            quintile_rows.append(bucketed)

        ic[horizon] = _safe_mean(pearson_by_date)
        rank_ic[horizon] = _safe_mean(rank_by_date)
        dispersion = float(np.std(pearson_by_date, ddof=1)) if len(pearson_by_date) > 1 else 0.0
        icir[horizon] = float(np.mean(pearson_by_date) / dispersion) if dispersion > 1e-12 else None
        if quintile_rows:
            combined = pd.concat(quintile_rows)
            by_bucket = combined.groupby("quintile")[future_column].mean()
            quintiles[horizon] = {int(bucket): float(value) for bucket, value in by_bucket.items()}
            spreads[horizon] = float(
                by_bucket.loc[by_bucket.index.max()] - by_bucket.loc[by_bucket.index.min()]
            )
        else:
            quintiles[horizon] = {}
            spreads[horizon] = None

    top_sets: list[set[str]] = []
    for _, cross_section in working.groupby("as_of", sort=True):
        usable = cross_section.dropna(subset=["factor"])
        if usable.empty:
            continue
        cutoff = usable["factor"].quantile(0.8)
        top_sets.append(set(map(str, usable.loc[usable["factor"] >= cutoff, "ticker"])))
    turnovers = []
    for previous, current in zip(top_sets, top_sets[1:], strict=False):
        denominator = max(1, len(previous | current))
        turnovers.append(1.0 - len(previous & current) / denominator)

    factor_values = pd.to_numeric(working["factor"], errors="coerce")
    coverage = float(factor_values.notna().mean()) if len(factor_values) else 0.0
    stability: float | None = None
    if all_ic_values:
        direction = 1 if np.mean(all_ic_values) >= 0 else -1
        stability = float(np.mean([value * direction > 0 for value in all_ic_values]))
    return FactorStudy(
        ic=ic,
        rank_ic=rank_ic,
        icir=icir,
        quintile_returns=quintiles,
        spread=spreads,
        coverage=coverage,
        turnover=float(np.mean(turnovers)) if turnovers else None,
        stability=stability,
    )


def factor_correlation(frame: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    numeric = frame[columns].apply(pd.to_numeric, errors="coerce")
    return numeric.rank(method="average").corr(method="pearson")

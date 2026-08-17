"""Deterministic, offline factor promotion statistics.

The Deflated Sharpe Ratio follows Bailey and Lopez de Prado's normal
approximation.  For ``N`` trials, the expected maximum Sharpe is estimated
from the Euler-Mascheroni weighted normal quantiles.  The observed Sharpe is
then standardized with its finite-sample variance, skewness, and Pearson
kurtosis before applying the standard normal CDF.  ``trial_count`` is an exact
positive integer and enters only through the non-decreasing multiple-testing
penalty; no random simulation is used.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from statistics import NormalDist
from types import MappingProxyType

import numpy as np
import pandas as pd

from us_stock_quant.application.point_in_time import ResearchPanel
from us_stock_quant.domain.research_protocol import (
    FACTOR_GATE_REGISTRY_V1,
    FACTOR_PROMOTION_V1,
    FactorEvaluation,
    FactorGate,
    FactorRecipe,
    FactorSource,
    PromotionPolicy,
    canonical_factor_id,
    validate_promotion_policy,
)
from us_stock_quant.domain.signals import canonical_checksum

_HORIZONS = (1, 5, 20, 60)
_EULER_MASCHERONI = 0.5772156649015329


@dataclass(frozen=True, slots=True)
class WalkForwardFold:
    train: tuple[date, ...]
    validation: tuple[date, ...]
    purged: tuple[date, ...]
    embargoed: tuple[date, ...]


@dataclass(frozen=True, slots=True)
class FactorMetricResult:
    pearson_ic: Mapping[int, float | None]
    rank_ic: Mapping[int, float | None]
    icir: Mapping[int, float | None]
    direction_hit_rate: Mapping[int, float | None]
    quintile_spreads: Mapping[int, float | None]
    quintile_fold_ratio: float | None
    neutralized_rank_ic: float | None
    maximum_rank_correlation: float | None
    ablation_sharpe_gain: float | None
    turnover: float | None
    coverage: Mapping[str, float | int | None]
    deflated_sharpe_probability: float | None

    def __post_init__(self) -> None:
        for field in (
            "pearson_ic",
            "rank_ic",
            "icir",
            "direction_hit_rate",
            "quintile_spreads",
            "coverage",
        ):
            object.__setattr__(self, field, MappingProxyType(dict(getattr(self, field))))


def _exact_positive_integer(value: object, *, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{field} must be an exact positive integer")
    return value


def purged_walk_forward(
    sessions: Sequence[date],
    *,
    horizon: int,
    folds: int,
    purge: int,
    embargo: int,
) -> tuple[WalkForwardFold, ...]:
    """Split an already ordered XNYS session axis using positions only."""

    horizon = _exact_positive_integer(horizon, field="horizon")
    folds = _exact_positive_integer(folds, field="folds")
    purge = _exact_positive_integer(purge, field="purge")
    if isinstance(embargo, bool) or not isinstance(embargo, int) or embargo < 0:
        raise ValueError("embargo must be a nonnegative integer")
    ordered = tuple(sessions)
    if any(type(session) is not date for session in ordered):
        raise ValueError("sessions must contain dates")
    if tuple(sorted(set(ordered))) != ordered:
        raise ValueError("sessions must be unique and strictly ordered")
    initial_training = max(horizon + purge, len(ordered) // (folds + 1))
    validation_count = len(ordered) - initial_training - folds * embargo
    if validation_count < folds:
        raise ValueError("insufficient sessions for walk-forward folds")
    validation_lengths = tuple(
        len(block) for block in np.array_split(np.arange(validation_count, dtype=int), folds)
    )
    result: list[WalkForwardFold] = []
    prior_embargoes: set[date] = set()
    start = initial_training
    for validation_length in validation_lengths:
        end = start + validation_length
        validation = ordered[start:end]
        purge_start = max(0, start - purge)
        purged = ordered[purge_start:start]
        train = tuple(
            session for session in ordered[:purge_start] if session not in prior_embargoes
        )
        embargoed = ordered[end : end + embargo]
        if len(train) < horizon:
            raise ValueError("insufficient sessions for walk-forward training")
        result.append(WalkForwardFold(train, validation, purged, embargoed))
        prior_embargoes.update(embargoed)
        start = end + embargo
    return tuple(result)


def _numeric(values: pd.Series) -> pd.Series:
    return pd.to_numeric(values, errors="coerce").replace([np.inf, -np.inf], np.nan).astype(float)


def _frame_identity(frame: pd.DataFrame) -> dict[str, object]:
    def scalar(value: object) -> object:
        if value is None or (not isinstance(value, (tuple, list, dict)) and bool(pd.isna(value))):
            return None
        if isinstance(value, (date, datetime, pd.Timestamp)):
            return value.isoformat()
        if isinstance(value, np.generic):
            return value.item()
        return value

    records = [
        {column: scalar(value) for column, value in record.items()}
        for record in frame.copy(deep=True).to_dict(orient="records")
    ]
    return {
        "sha256": canonical_checksum({"columns": list(frame.columns), "rows": records}),
        "schema": {column: str(dtype) for column, dtype in frame.dtypes.items()},
    }


def _require_keys(expression: Mapping[str, object], keys: set[str]) -> None:
    if set(expression) != keys:
        raise ValueError("expression operator does not match its exact schema")


def evaluate_expression(expression: Mapping[str, object], features: pd.DataFrame) -> pd.Series:
    """Evaluate the exact Task 1 AST without filling missing observations."""

    if not isinstance(expression, Mapping):
        raise ValueError("expression must be an object")
    required = {"session", "ticker"}
    if not required <= set(features) or features.duplicated(["session", "ticker"]).any():
        raise ValueError("features require unique session and ticker keys")

    def evaluate(node: object, depth: int = 0) -> pd.Series:
        if not isinstance(node, Mapping) or depth > 16:
            raise ValueError("expression is invalid")
        operator = node.get("operator")
        if operator == "column":
            _require_keys(node, {"operator", "name"})
            name = node.get("name")
            if not isinstance(name, str) or not name or name not in features:
                raise ValueError("expression column is unavailable")
            return _numeric(features[name])
        if operator in {"return", "rolling_mean", "rolling_std"}:
            field = "period" if operator == "return" else "window"
            _require_keys(node, {"operator", "input", field})
            width = node.get(field)
            if isinstance(width, bool) or not isinstance(width, int) or not 1 <= width <= 2520:
                raise ValueError(f"expression {field} is invalid")
            values = evaluate(node.get("input"), depth + 1)
            ordered = pd.DataFrame(
                {
                    "session": features["session"],
                    "ticker": features["ticker"],
                    "value": values,
                    "_position": np.arange(len(features)),
                }
            ).sort_values(["ticker", "session", "_position"], kind="stable")
            grouped = ordered.groupby("ticker", sort=True)["value"]
            if operator == "return":
                computed = grouped.pct_change(periods=width, fill_method=None)
            elif operator == "rolling_mean":
                computed = grouped.transform(
                    lambda series: series.rolling(width, min_periods=width).mean()
                )
            else:
                computed = grouped.transform(
                    lambda series: series.rolling(width, min_periods=width).std(ddof=1)
                )
            ordered["computed"] = _numeric(computed)
            return ordered.sort_values("_position", kind="stable")["computed"].set_axis(
                features.index
            )
        if operator in {"ratio", "difference"}:
            _require_keys(node, {"operator", "left", "right"})
            left = evaluate(node.get("left"), depth + 1)
            right = evaluate(node.get("right"), depth + 1)
            if operator == "ratio":
                return _numeric(left.div(right.replace(0.0, np.nan)))
            return _numeric(left.sub(right))
        if operator in {"negate", "zscore"}:
            _require_keys(node, {"operator", "input"})
            values = evaluate(node.get("input"), depth + 1)
            if operator == "negate":
                return -values
            mean = values.groupby(features["session"], sort=False).transform("mean")
            standard = values.groupby(features["session"], sort=False).transform("std")
            return _numeric(values.sub(mean).div(standard.replace(0.0, np.nan)))
        if operator == "winsorize":
            _require_keys(node, {"operator", "input", "lower", "upper"})
            lower = node.get("lower")
            upper = node.get("upper")
            if (
                isinstance(lower, bool)
                or isinstance(upper, bool)
                or not isinstance(lower, (float, int))
                or not isinstance(upper, (float, int))
                or not 0 <= float(lower) < float(upper) <= 1
            ):
                raise ValueError("expression winsorize bounds are invalid")
            values = evaluate(node.get("input"), depth + 1)

            def clip(group: pd.Series) -> pd.Series:
                usable = group.dropna()
                if usable.empty:
                    return group
                return group.clip(usable.quantile(float(lower)), usable.quantile(float(upper)))

            return _numeric(
                values.groupby(features["session"], sort=False, group_keys=False).apply(clip)
            )
        if operator == "weighted_sum":
            _require_keys(node, {"operator", "terms"})
            terms = node.get("terms")
            if not isinstance(terms, (tuple, list)) or not 1 <= len(terms) <= 32:
                raise ValueError("expression weighted_sum terms are invalid")
            result: pd.Series | None = None
            for term in terms:
                if not isinstance(term, Mapping) or set(term) != {"weight", "input"}:
                    raise ValueError("expression weighted_sum term is invalid")
                weight = term.get("weight")
                if (
                    isinstance(weight, bool)
                    or not isinstance(weight, (float, int))
                    or not math.isfinite(float(weight))
                ):
                    raise ValueError("expression weight is invalid")
                component = evaluate(term.get("input"), depth + 1).mul(float(weight))
                result = component if result is None else result.add(component)
            assert result is not None
            return _numeric(result)
        raise ValueError("expression operator is invalid")

    return evaluate(expression).rename("factor_value")


def _correlation(left: pd.Series, right: pd.Series) -> float | None:
    aligned = pd.DataFrame({"left": _numeric(left), "right": _numeric(right)}).dropna()
    if len(aligned) < 3 or aligned["left"].nunique() < 2 or aligned["right"].nunique() < 2:
        return None
    value = float(aligned["left"].corr(aligned["right"]))
    return value if math.isfinite(value) else None


def _stable_rank(frame: pd.DataFrame, column: str) -> pd.Series:
    ordered = frame.sort_values("ticker", kind="stable")
    return _numeric(ordered[column]).rank(method="first", na_option="keep")


def _session_statistic(frame: pd.DataFrame, return_column: str, *, rank: bool) -> pd.Series:
    values: list[tuple[date, float]] = []
    for session, group in frame.groupby("session", sort=True):
        ordered = group.sort_values("ticker", kind="stable")
        if _numeric(ordered["factor_value"]).nunique() < 2:
            continue
        left = _stable_rank(ordered, "factor_value") if rank else ordered["factor_value"]
        right = _stable_rank(ordered, return_column) if rank else ordered[return_column]
        statistic = _correlation(left.reset_index(drop=True), right.reset_index(drop=True))
        if statistic is not None:
            values.append((session, statistic))
    return pd.Series(dict(values), dtype=float).sort_index()


def _quintile_returns(frame: pd.DataFrame, return_column: str, direction: int) -> pd.Series:
    values: list[tuple[date, float]] = []
    for session, group in frame.groupby("session", sort=True):
        usable = group[["ticker", "factor_value", return_column]].copy()
        usable["factor_value"] = _numeric(usable["factor_value"])
        usable[return_column] = _numeric(usable[return_column])
        usable = usable.dropna()
        if len(usable) < 5 or usable["factor_value"].nunique() < 2:
            continue
        usable = usable.sort_values(["factor_value", "ticker"], kind="stable")
        quintile = np.floor(np.arange(len(usable)) * 5 / len(usable)).astype(int)
        bottom = float(usable.loc[quintile == 0, return_column].mean())
        top = float(usable.loc[quintile == 4, return_column].mean())
        spread = (top - bottom) * direction
        if math.isfinite(spread):
            values.append((session, spread))
    return pd.Series(dict(values), dtype=float).sort_index()


def _validate_panel(
    recipe: FactorRecipe, panel: ResearchPanel
) -> tuple[pd.DataFrame, pd.DataFrame]:
    if panel.factor_version_id != canonical_factor_id(recipe):
        raise ValueError("panel factor version does not match recipe")
    manifest = dict(panel.manifest)
    if manifest.get("mode") != "LIVE" or canonical_checksum(manifest) != panel.manifest_checksum:
        raise ValueError("panel manifest authority is invalid")
    coverage_identity = {
        "applicable_sources": list(panel.coverage.applicable_sources),
        "price_market_sessions": panel.coverage.price_market_sessions,
        "sec_quarters": panel.coverage.sec_quarters,
        "news_sessions": panel.coverage.news_sessions,
        "news_clusters": panel.coverage.news_clusters,
        "median_coverage": panel.coverage.median_coverage,
        "fold_coverages": list(panel.coverage.fold_coverages),
        "minimum_fold_coverage": panel.coverage.minimum_fold_coverage,
        "source_qualified": dict(panel.coverage.source_qualified),
        "missing_by_feature": dict(panel.coverage.missing_by_feature),
        "qualified": panel.coverage.qualified,
    }
    if manifest.get("coverage") != coverage_identity:
        raise ValueError("panel coverage authority is stale")
    raw_features = panel.features
    raw_returns = panel.forward_returns
    raw_universe = panel.universe
    expected_outputs = {
        "features": _frame_identity(raw_features),
        "forward_returns": _frame_identity(raw_returns),
        "universe": _frame_identity(raw_universe),
    }
    if manifest.get("outputs") != expected_outputs:
        raise ValueError("panel output authority is stale")
    features = raw_features.sort_values(["session", "ticker"], kind="stable").reset_index(drop=True)
    returns = raw_returns.sort_values(["session", "ticker"], kind="stable").reset_index(drop=True)
    if (
        features.duplicated(["session", "ticker"]).any()
        or returns.duplicated(["session", "ticker"]).any()
    ):
        raise ValueError("panel keys are not unique")
    required_returns = {
        name
        for horizon in _HORIZONS
        for name in (f"forward_return_{horizon}d", f"outcome_session_{horizon}d")
    }
    if not {"session", "ticker"} | required_returns <= set(returns):
        raise ValueError("panel horizon columns are missing")
    axis = sorted(
        set(features["session"])
        | {
            outcome
            for horizon in _HORIZONS
            for outcome in returns[f"outcome_session_{horizon}d"].dropna()
        }
    )
    positions = {session: index for index, session in enumerate(axis)}
    for horizon in _HORIZONS:
        outcome_column = f"outcome_session_{horizon}d"
        for session, group in returns.groupby("session", sort=True):
            outcomes = tuple(group[outcome_column].dropna().unique())
            if len(outcomes) > 1:
                raise ValueError("outcome session identity is inconsistent")
            if (
                outcomes
                and positions.get(outcomes[0]) != positions.get(session, -horizon) + horizon
            ):
                raise ValueError("outcome session reverses or misaligns its horizon")
    return features, returns


def _coverage_metrics(
    values: pd.DataFrame, panel: ResearchPanel
) -> Mapping[str, float | int | None]:
    development = set(panel.development_sessions)
    scoped = values.loc[values["session"].isin(development)]
    universe = panel.universe
    universe = universe.loc[universe["session"].isin(development)]
    merged = universe.merge(
        scoped[["session", "ticker", "factor_value"]],
        on=["session", "ticker"],
        how="left",
        validate="one_to_one",
    )
    coverages = merged.groupby("session", sort=True)["factor_value"].apply(
        lambda series: float(_numeric(series).notna().mean())
    )
    median = float(coverages.median()) if not coverages.empty else None
    blocks = np.array_split(np.asarray(tuple(sorted(development)), dtype=object), 5)
    fold_coverages = [
        float(coverages.reindex(tuple(block)).mean()) for block in blocks if len(block) > 0
    ]
    minimum_fold = min(fold_coverages) if len(fold_coverages) == 5 else None
    manifest_coverage = panel.manifest["coverage"]
    assert isinstance(manifest_coverage, Mapping)
    price_market_sessions = manifest_coverage.get("price_market_sessions")
    return MappingProxyType(
        {
            "median": median,
            "minimum_fold": minimum_fold,
            "price_market_sessions": price_market_sessions,
        }
    )


def _neutralized_rank_ic(frame: pd.DataFrame, horizon: int) -> float | None:
    industry = next((column for column in ("industry", "sector") if column in frame), None)
    size = next(
        (column for column in ("log_market_cap", "market_cap", "size") if column in frame),
        None,
    )
    beta = next((column for column in ("beta_252d", "beta") if column in frame), None)
    if industry is None or size is None or beta is None:
        return None
    return_column = f"forward_return_{horizon}d"
    statistics: list[float] = []
    for _, group in frame.groupby("session", sort=True):
        usable = group[["ticker", "factor_value", return_column, industry, size, beta]].copy()
        usable["factor_value"] = _numeric(usable["factor_value"])
        usable[return_column] = _numeric(usable[return_column])
        usable[size] = _numeric(usable[size])
        usable[beta] = _numeric(usable[beta])
        usable = usable.dropna().sort_values("ticker", kind="stable")
        if len(usable) < 5 or usable[industry].nunique() < 2:
            return None
        size_values = usable[size].to_numpy(dtype=float)
        if size == "market_cap":
            if (size_values <= 0).any():
                return None
            size_values = np.log(size_values)
        dummies = pd.get_dummies(usable[industry], drop_first=True, dtype=float)
        design = np.column_stack(
            [np.ones(len(usable)), dummies.to_numpy(), size_values, usable[beta].to_numpy()]
        )
        if len(usable) <= design.shape[1] or np.linalg.matrix_rank(design) < design.shape[1]:
            return None
        factor = usable["factor_value"].to_numpy()
        residual = factor - design @ np.linalg.lstsq(design, factor, rcond=None)[0]
        statistic = _correlation(
            pd.Series(residual).rank(method="first"),
            usable[return_column].reset_index(drop=True).rank(method="first"),
        )
        if statistic is None:
            return None
        statistics.append(statistic)
    return float(np.mean(statistics)) if statistics else None


def _existing_frame(series: pd.Series, features: pd.DataFrame, name: str) -> pd.DataFrame:
    if not isinstance(series, pd.Series):
        raise ValueError("existing factors must be pandas Series")
    if isinstance(series.index, pd.MultiIndex) and series.index.nlevels == 2:
        result = series.rename("existing_value").reset_index()
        result.columns = ["session", "ticker", "existing_value"]
    elif series.index.equals(features.index):
        result = features[["session", "ticker"]].copy()
        result["existing_value"] = series.to_numpy()
    else:
        raise ValueError(f"existing factor {name} must use panel keys")
    if result.duplicated(["session", "ticker"]).any():
        raise ValueError("existing factor keys must be unique")
    result["existing_value"] = _numeric(result["existing_value"])
    return result


def _maximum_correlation(
    values: pd.DataFrame, existing_factors: Mapping[str, pd.Series]
) -> tuple[float | None, list[pd.DataFrame]]:
    if not existing_factors:
        return 0.0, []
    correlations: list[float] = []
    aligned_factors: list[pd.DataFrame] = []
    features = values[["session", "ticker"]]
    for name in sorted(existing_factors):
        existing = _existing_frame(existing_factors[name], features, name)
        aligned = values[["session", "ticker", "factor_value"]].merge(
            existing, on=["session", "ticker"], how="left", validate="one_to_one"
        )
        session_correlations: list[float] = []
        for _, group in aligned.groupby("session", sort=True):
            ordered = group.sort_values("ticker", kind="stable")
            statistic = _correlation(
                _stable_rank(ordered, "factor_value").reset_index(drop=True),
                _stable_rank(ordered, "existing_value").reset_index(drop=True),
            )
            if statistic is not None:
                session_correlations.append(statistic)
        if not session_correlations:
            return None, aligned_factors
        correlations.append(float(np.mean(np.abs(session_correlations))))
        aligned_factors.append(existing)
    return max(correlations), aligned_factors


def _portfolio_returns(frame: pd.DataFrame, score_column: str, return_column: str) -> pd.Series:
    renamed = frame[["session", "ticker", score_column, return_column]].rename(
        columns={score_column: "factor_value"}
    )
    return _quintile_returns(renamed, return_column, 1)


def _sharpe(returns: pd.Series) -> float | None:
    usable = _numeric(returns).dropna()
    if len(usable) < 2:
        return None
    standard = float(usable.std(ddof=1))
    if standard <= 0:
        return None
    return float(usable.mean() / standard * math.sqrt(252))


def _ablation_gain(
    values: pd.DataFrame,
    aligned_factors: list[pd.DataFrame],
    horizon: int,
    direction: int,
) -> float | None:
    if not aligned_factors:
        return None
    working = values[["session", "ticker", "factor_value", f"forward_return_{horizon}d"]].copy()
    existing_columns: list[str] = []
    for index, factor in enumerate(aligned_factors):
        column = f"existing_{index}"
        working = working.merge(
            factor.rename(columns={"existing_value": column}),
            on=["session", "ticker"],
            how="left",
            validate="one_to_one",
        )
        existing_columns.append(column)
    for column in ["factor_value", *existing_columns]:
        working[column] = working.groupby("session", sort=False)[column].rank(
            method="first", pct=True
        )
    working["baseline"] = working[existing_columns].mean(axis=1, skipna=False)
    working["candidate"] = working["factor_value"] * direction
    working["combined"] = working[["baseline", "candidate"]].mean(axis=1, skipna=False)
    return_column = f"forward_return_{horizon}d"
    baseline = _sharpe(_portfolio_returns(working, "baseline", return_column))
    combined = _sharpe(_portfolio_returns(working, "combined", return_column))
    if baseline is None or combined is None:
        return None
    return combined - baseline


def _turnover(frame: pd.DataFrame, direction: int) -> float | None:
    portfolios: list[dict[str, float]] = []
    for _, group in frame.groupby("session", sort=True):
        usable = group[["ticker", "factor_value"]].dropna().copy()
        if len(usable) < 5 or usable["factor_value"].nunique() < 2:
            continue
        usable["selection"] = usable["factor_value"] * direction
        usable = usable.sort_values(["selection", "ticker"], kind="stable")
        quintile = np.floor(np.arange(len(usable)) * 5 / len(usable)).astype(int)
        selected = tuple(usable.loc[quintile == 4, "ticker"])
        portfolios.append({ticker: 1.0 / len(selected) for ticker in selected})
    changes = [
        0.5
        * sum(
            abs(current.get(ticker, 0.0) - previous.get(ticker, 0.0))
            for ticker in set(previous) | set(current)
        )
        for previous, current in zip(portfolios, portfolios[1:], strict=False)
    ]
    return float(np.mean(changes)) if changes else None


def _deflated_sharpe_probability(returns: pd.Series, trial_count: int) -> float | None:
    usable = _numeric(returns).dropna()
    if len(usable) < 3:
        return None
    standard = float(usable.std(ddof=1))
    if standard <= 0:
        return None
    observed = float(usable.mean() / standard)
    skewness = float(usable.skew())
    kurtosis = float(usable.kurt() + 3.0)
    variance = (1.0 - skewness * observed + ((kurtosis - 1.0) / 4.0) * observed * observed) / (
        len(usable) - 1
    )
    if not math.isfinite(variance) or variance <= 0:
        return None
    expected_maximum = 0.0
    if trial_count > 1:
        normal = NormalDist()
        expected_maximum = math.sqrt(variance) * (
            (1.0 - _EULER_MASCHERONI) * normal.inv_cdf(1.0 - 1.0 / trial_count)
            + _EULER_MASCHERONI * normal.inv_cdf(1.0 - 1.0 / (trial_count * math.e))
        )
    probability = NormalDist().cdf((observed - expected_maximum) / math.sqrt(variance))
    return min(1.0, max(0.0, float(probability)))


def calculate_factor_metrics(
    recipe: FactorRecipe,
    panel: ResearchPanel,
    existing_factors: Mapping[str, pd.Series],
    *,
    trial_count: int,
) -> FactorMetricResult:
    trial_count = _exact_positive_integer(trial_count, field="trial count")
    if not isinstance(recipe, FactorRecipe) or not isinstance(panel, ResearchPanel):
        raise ValueError("recipe and panel types are invalid")
    if not isinstance(existing_factors, Mapping):
        raise ValueError("existing factors must be a mapping")
    features, returns = _validate_panel(recipe, panel)
    factor_values = evaluate_expression(recipe.expression, features)
    joined = features.copy()
    joined["factor_value"] = factor_values
    joined = joined.merge(returns, on=["session", "ticker"], how="left", validate="one_to_one")
    pearson: dict[int, float | None] = {}
    rank: dict[int, float | None] = {}
    icir: dict[int, float | None] = {}
    hit_rate: dict[int, float | None] = {}
    spreads: dict[int, float | None] = {}
    spread_series: dict[int, pd.Series] = {}
    for horizon in _HORIZONS:
        return_column = f"forward_return_{horizon}d"
        pearson_series = _session_statistic(joined, return_column, rank=False)
        rank_series = _session_statistic(joined, return_column, rank=True)
        pearson[horizon] = float(pearson_series.mean()) if not pearson_series.empty else None
        rank[horizon] = float(rank_series.mean()) if not rank_series.empty else None
        rank_standard = float(rank_series.std(ddof=1)) if len(rank_series) >= 2 else math.nan
        icir[horizon] = (
            float(rank_series.mean() / rank_standard * math.sqrt(252))
            if math.isfinite(rank_standard) and rank_standard > 0
            else None
        )
        hit_rate[horizon] = (
            float((rank_series * recipe.expected_direction > 0).mean())
            if not rank_series.empty
            else None
        )
        spread_series[horizon] = _quintile_returns(joined, return_column, recipe.expected_direction)
        spreads[horizon] = (
            float(spread_series[horizon].mean()) if not spread_series[horizon].empty else None
        )

    fold_ratio: float | None = None
    try:
        split = purged_walk_forward(
            panel.development_sessions,
            horizon=60,
            folds=5,
            purge=FACTOR_PROMOTION_V1.purge_sessions,
            embargo=FACTOR_PROMOTION_V1.embargo_sessions,
        )
    except ValueError:
        split = ()
    if split:
        fold_spreads: list[float] = []
        primary_spreads = spread_series[recipe.primary_horizon]
        for fold in split:
            values = primary_spreads.reindex(fold.validation).dropna()
            if values.empty:
                fold_spreads = []
                break
            fold_spreads.append(float(values.mean()))
        if len(fold_spreads) == 5:
            fold_ratio = float(np.mean(np.asarray(fold_spreads) > 0))
            final_holdout = primary_spreads.reindex(panel.holdout_sessions).dropna()
            if panel.holdout_sessions and (final_holdout.empty or float(final_holdout.mean()) <= 0):
                fold_ratio = 0.0

    neutralized = _neutralized_rank_ic(joined, recipe.primary_horizon)
    maximum_correlation, aligned_factors = _maximum_correlation(joined, existing_factors)
    ablation = (
        _ablation_gain(joined, aligned_factors, recipe.primary_horizon, recipe.expected_direction)
        if maximum_correlation is not None
        and maximum_correlation > FACTOR_PROMOTION_V1.maximum_rank_correlation
        else None
    )
    coverage = _coverage_metrics(joined, panel)
    dsr = _deflated_sharpe_probability(spread_series[recipe.primary_horizon], trial_count)
    return FactorMetricResult(
        pearson,
        rank,
        icir,
        hit_rate,
        spreads,
        fold_ratio,
        neutralized,
        maximum_correlation,
        ablation,
        _turnover(joined, recipe.expected_direction),
        coverage,
        dsr,
    )


def _gate(
    code: str,
    actual: float | int | None,
    *,
    applicable: bool = True,
) -> FactorGate:
    definition = next(item for item in FACTOR_GATE_REGISTRY_V1 if item.code == code)
    if not applicable:
        return FactorGate(
            code, "not_applicable", None, None, definition.hard, definition.not_applicable_reason
        )
    if actual is None:
        state = "failed" if definition.hard else "warning"
        return FactorGate(
            code, state, None, definition.threshold, definition.hard, definition.missing_reason
        )
    passed = (
        actual >= definition.threshold
        if definition.direction == "minimum"
        else actual <= definition.threshold
    )
    state = "passed" if passed else ("failed" if definition.hard else "warning")
    return FactorGate(code, state, actual, definition.threshold, definition.hard, definition.reason)


def rank_ic_gate(actual: float | None, policy: PromotionPolicy) -> FactorGate:
    validate_promotion_policy(policy)
    return _gate("minimum_rank_ic_20d", actual)


def _evaluation_evidence(
    recipe: FactorRecipe,
    panel: ResearchPanel,
    metrics: FactorMetricResult | None,
) -> tuple[dict[str, object], tuple[FactorGate, ...]]:
    source_set = set(recipe.source_dependencies)
    manifest_coverage = panel.manifest["coverage"]
    assert isinstance(manifest_coverage, Mapping)
    optional_sources = tuple(
        sorted(
            (
                FactorSource(source)
                for source in panel.coverage.applicable_sources
                if FactorSource(source) not in source_set
            ),
            key=lambda source: source.value,
        )
    )
    coverage = metrics.coverage if metrics is not None else {}
    statistical = metrics is not None and bool(panel.holdout_sessions)
    values: dict[str, float | int | None] = {
        "minimum_price_market_sessions": (
            coverage.get("price_market_sessions")
            if source_set & {FactorSource.PRICE_VOLUME, FactorSource.MARKET}
            else None
        ),
        "minimum_sec_quarters": manifest_coverage.get("sec_quarters"),
        "minimum_news_sessions": manifest_coverage.get("news_sessions"),
        "minimum_news_clusters": manifest_coverage.get("news_clusters"),
        "minimum_median_coverage": coverage.get("median"),
        "minimum_fold_coverage": coverage.get("minimum_fold"),
        "minimum_rank_ic_20d": (
            abs(metrics.rank_ic[20]) if statistical and metrics.rank_ic[20] is not None else None
        ),
        "minimum_icir": (
            metrics.icir[recipe.primary_horizon] * recipe.expected_direction
            if statistical and metrics.icir[recipe.primary_horizon] is not None
            else None
        ),
        "minimum_direction_hit_rate": (
            metrics.direction_hit_rate[recipe.primary_horizon] if statistical else None
        ),
        "minimum_aligned_horizons": (
            sum(
                value * recipe.expected_direction > 0
                for value in metrics.rank_ic.values()
                if value is not None
            )
            if statistical
            else None
        ),
        "maximum_reverse_rank_ic": (
            max(
                [0.0]
                + [
                    -value * recipe.expected_direction
                    for value in metrics.rank_ic.values()
                    if value is not None
                ]
            )
            if statistical
            else None
        ),
        "minimum_quintile_fold_ratio": metrics.quintile_fold_ratio if statistical else None,
        "minimum_neutralized_rank_ic": (
            metrics.neutralized_rank_ic * recipe.expected_direction
            if statistical and metrics.neutralized_rank_ic is not None
            else None
        ),
        "maximum_rank_correlation": metrics.maximum_rank_correlation if statistical else None,
        "minimum_ablation_sharpe_gain": metrics.ablation_sharpe_gain if statistical else None,
        "minimum_deflated_sharpe_probability": (
            metrics.deflated_sharpe_probability if statistical else None
        ),
        "optional_source_coverage": (
            coverage.get("median")
            if optional_sources and coverage.get("median") not in {None, 0}
            else None
        ),
    }
    gates: list[FactorGate] = []
    for definition in FACTOR_GATE_REGISTRY_V1:
        code = definition.code
        applicable = True
        if code == "minimum_price_market_sessions":
            applicable = bool(source_set & {FactorSource.PRICE_VOLUME, FactorSource.MARKET})
        elif code == "minimum_sec_quarters":
            applicable = FactorSource.SEC in source_set
        elif code in {"minimum_news_sessions", "minimum_news_clusters"}:
            applicable = FactorSource.NEWS_AI in source_set
        elif code == "minimum_ablation_sharpe_gain":
            correlation = values["maximum_rank_correlation"]
            applicable = (
                correlation is None or correlation > FACTOR_PROMOTION_V1.maximum_rank_correlation
            )
        elif code == "optional_source_coverage":
            applicable = bool(optional_sources)
        gates.append(_gate(code, values[code], applicable=applicable))
    evidence: dict[str, object] = {
        **values,
        "source_dependencies": tuple(source.value for source in recipe.source_dependencies),
        "optional_source_dependencies": tuple(source.value for source in optional_sources),
    }
    return evidence, tuple(gates)


def _verdict(gates: tuple[FactorGate, ...]) -> str:
    by_code = {gate.code: gate for gate in gates}
    failed = {
        gate.code
        for gate in gates
        if gate.state == "failed"
        and gate.code not in {"maximum_rank_correlation", "minimum_ablation_sharpe_gain"}
    }
    correlation = by_code["maximum_rank_correlation"]
    ablation = by_code["minimum_ablation_sharpe_gain"]
    if not (
        correlation.state == "passed"
        or (correlation.actual is not None and ablation.state == "passed")
    ):
        failed.update({correlation.code, ablation.code})
    history = {
        "minimum_price_market_sessions",
        "minimum_sec_quarters",
        "minimum_news_sessions",
        "minimum_news_clusters",
        "minimum_median_coverage",
        "minimum_fold_coverage",
    }
    if any(by_code[code].actual is None for code in failed) or failed & history:
        return "blocked"
    if failed:
        return "failed"
    if by_code["optional_source_coverage"].state == "warning":
        return "limited"
    return "qualified"


class FactorJudge:
    def __init__(self, policy: PromotionPolicy = FACTOR_PROMOTION_V1) -> None:
        self.policy = validate_promotion_policy(policy)

    def evaluate(
        self,
        recipe: FactorRecipe,
        panel: ResearchPanel,
        existing_factors: Mapping[str, pd.Series],
        *,
        trial_count: int,
    ) -> FactorEvaluation:
        trial_count = _exact_positive_integer(trial_count, field="trial count")
        _validate_panel(recipe, panel)
        metrics = (
            calculate_factor_metrics(recipe, panel, existing_factors, trial_count=trial_count)
            if panel.holdout_sessions and not bool(panel.manifest.get("agent_visible"))
            else None
        )
        evidence, gates = _evaluation_evidence(recipe, panel, metrics)
        verdict = _verdict(gates)
        visible_sessions = panel.development_sessions + panel.holdout_sessions
        if not visible_sessions:
            raise ValueError("panel has no visible sessions")
        created_at = datetime.combine(visible_sessions[-1], datetime.min.time(), tzinfo=UTC)
        evaluation_id = canonical_checksum(
            {
                "factor_version_id": panel.factor_version_id,
                "context_snapshot_id": panel.context_snapshot_id,
                "data_manifest_checksum": panel.manifest_checksum,
                "judge_policy_version": self.policy.version,
                "trial_count": trial_count,
            }
        )
        return FactorEvaluation.create(
            recipe=recipe,
            id=evaluation_id,
            factor_version_id=panel.factor_version_id,
            context_snapshot_id=panel.context_snapshot_id,
            data_manifest_checksum=panel.manifest_checksum,
            judge_policy_version=self.policy.version,
            metrics=evidence,
            gates=gates,
            artifacts={},
            verdict=verdict,
            created_at=created_at,
        )

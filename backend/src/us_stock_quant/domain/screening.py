from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any

import pandas as pd

from us_stock_quant.domain.factors import normalize_factor_groups, score_strategy
from us_stock_quant.domain.models import ExclusionReason, ScreeningStatus

if TYPE_CHECKING:
    from us_stock_quant.application.active_strategy import ResolvedStrategy


@dataclass(frozen=True, slots=True)
class FactorContribution:
    factor_version_id: str
    family: str
    standardized_value: float | None
    weight: float
    direction: int
    contribution: float | None
    state: str


@dataclass(frozen=True, slots=True)
class ScreeningRow:
    ticker: str
    sector: str
    reference_price: float
    risk_exit: float | None
    eligible: bool
    rank: int | None
    status: ScreeningStatus
    total_score: float
    momentum_score: float | None
    quality_score: float | None
    value_score: float | None
    risk_score: float | None
    factor_coverage: float
    factor_contributions: tuple[FactorContribution, ...]
    positive_drivers: tuple[str, ...]
    risk_driver: str
    exclusion_reasons: tuple[ExclusionReason, ...]

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["status"] = self.status.value
        return payload


@dataclass(frozen=True, slots=True)
class ScreeningRun:
    rows: tuple[ScreeningRow, ...]
    eligible_count: int
    excluded_count: int


def _eligibility_reasons(row: pd.Series) -> tuple[ExclusionReason, ...]:
    reasons: list[ExclusionReason] = []
    if float(row["price"]) < 10.0:
        reasons.append(
            ExclusionReason("price_below_minimum", "Price is below $10", row["price"], 10.0)
        )
    if float(row["median_dollar_volume_20d"]) < 20_000_000:
        reasons.append(
            ExclusionReason(
                "liquidity_below_minimum",
                "20-day median dollar volume is below $20M",
                row["median_dollar_volume_20d"],
                20_000_000,
            )
        )
    if int(row["valid_sessions"]) < 252:
        reasons.append(
            ExclusionReason(
                "insufficient_history",
                "Fewer than 252 valid sessions",
                row["valid_sessions"],
                252,
            )
        )
    if float(row["price_coverage"]) < 0.70:
        reasons.append(
            ExclusionReason(
                "low_coverage", "Price coverage is below 70%", row["price_coverage"], 0.70
            )
        )
    if str(row["price_state"]) == "blocked":
        reasons.append(
            ExclusionReason("blocked_price_data", "Price data is blocked by quality checks")
        )
    return tuple(reasons)


def _optional_score(value: Any) -> float | None:
    if pd.isna(value):
        return None
    score = float(value)
    return score if math.isfinite(score) else None


def _rounded_optional_score(value: float | None) -> float | None:
    return None if value is None else round(value, 8)


def factor_driver_labels(
    scores: Mapping[str, float | None],
) -> tuple[tuple[str, ...], str]:
    if set(scores) != {"momentum", "quality", "value", "risk"}:
        raise ValueError("factor driver scores do not match the fixed groups")
    if any(
        value is not None
        and (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or not 0 <= value <= 100
        )
        for value in scores.values()
    ):
        raise ValueError("factor driver score is invalid")
    names = {"momentum": "动量", "quality": "质量", "value": "估值", "risk": "风险"}
    available = {key: value for key, value in scores.items() if value is not None}
    if not available:
        return (), ""
    ordered = sorted(available, key=lambda key: (-available[key], key))
    positive = tuple(f"{names[key]} {available[key]:.0f}" for key in ordered[:2])
    weakest = min(available, key=lambda key: (available[key], key))
    return positive, f"{names[weakest]} {available[weakest]:.0f}"


def _score_resolved_strategy(
    frame: pd.DataFrame, resolved_strategy: ResolvedStrategy
) -> pd.DataFrame:
    feature_frame = normalize_factor_groups(frame)
    scored = score_strategy(feature_frame, resolved_strategy)
    if "factor_coverage" not in scored:
        scored["factor_coverage"] = scored["score"].notna().astype(float)
    if resolved_strategy.version_id == "strategy-price-baseline-v2":
        scored["total_score"] = scored["score"]
        scored["quality_score"] = None
        scored["value_score"] = None
        recipes = {item.version_id: item.recipe for item in resolved_strategy.factors}
        for link in resolved_strategy.recipe.factors:
            scored[link.factor_version_id] = scored[
                f"{recipes[link.factor_version_id].family}_score"
            ]
        return scored

    links = {item.factor_version_id: item for item in resolved_strategy.recipe.factors}
    recipes = {item.version_id: item.recipe for item in resolved_strategy.factors}
    for family in ("momentum", "quality", "value", "risk"):
        members = [factor_id for factor_id, recipe in recipes.items() if recipe.family == family]
        family_weight = sum(links[factor_id].weight for factor_id in members)
        if not members or family_weight <= 0:
            scored[f"{family}_score"] = None
            continue
        contributions = [
            pd.to_numeric(scored[factor_id], errors="coerce").mul(
                links[factor_id].weight * links[factor_id].direction
            )
            for factor_id in members
        ]
        scored[f"{family}_score"] = (
            pd.concat(contributions, axis=1)
            .sum(axis=1, min_count=len(contributions))
            .div(family_weight)
        )
    scored["total_score"] = scored["score"]
    return scored


def _factor_contributions(
    row: pd.Series,
    resolved_strategy: ResolvedStrategy | None,
) -> tuple[FactorContribution, ...]:
    if resolved_strategy is None:
        return ()
    recipes = {item.version_id: item.recipe for item in resolved_strategy.factors}
    result: list[FactorContribution] = []
    for link in resolved_strategy.recipe.factors:
        value = _optional_score(row.get(link.factor_version_id))
        contribution = None if value is None else value * link.weight * link.direction
        result.append(
            FactorContribution(
                factor_version_id=link.factor_version_id,
                family=recipes[link.factor_version_id].family,
                standardized_value=_rounded_optional_score(value),
                weight=round(link.weight, 8),
                direction=link.direction,
                contribution=_rounded_optional_score(contribution),
                state="missing" if value is None else "available",
            )
        )
    return tuple(result)


def run_screening(
    frame: pd.DataFrame, resolved_strategy: ResolvedStrategy | None = None
) -> ScreeningRun:
    working = frame.copy()
    working["_reasons"] = working.apply(_eligibility_reasons, axis=1)
    eligible = working[working["_reasons"].map(len) == 0].copy()
    excluded = working[working["_reasons"].map(len) > 0].copy()

    if not eligible.empty:
        eligible = (
            normalize_factor_groups(eligible)
            if resolved_strategy is None
            else _score_resolved_strategy(eligible, resolved_strategy)
        )
        missing_factor_coverage = eligible["total_score"].isna()
        for index in eligible[missing_factor_coverage].index:
            existing = list(eligible.at[index, "_reasons"])
            existing.append(
                ExclusionReason(
                    "low_factor_coverage",
                    "Available factor weight is below 70%",
                    float(eligible.at[index, "factor_coverage"]),
                    0.70,
                )
            )
            eligible.at[index, "_reasons"] = tuple(existing)
        newly_excluded = eligible[missing_factor_coverage]
        excluded = pd.concat([excluded, newly_excluded], ignore_index=False)
        eligible = eligible[~missing_factor_coverage]
        eligible = eligible.sort_values(["total_score", "ticker"], ascending=[False, True])

    rows: list[ScreeningRow] = []
    for rank, (_, row) in enumerate(eligible.iterrows(), start=1):
        candidate_limit = 20 if resolved_strategy is None else resolved_strategy.recipe.target_size
        watch_limit = candidate_limit * 2
        status = (
            ScreeningStatus.CANDIDATE
            if rank <= candidate_limit
            else ScreeningStatus.WATCH
            if rank <= watch_limit
            else ScreeningStatus.OUTSIDE
        )
        group_scores = {
            group: _optional_score(row[f"{group}_score"])
            for group in ("momentum", "quality", "value", "risk")
        }
        positive, risk_driver = factor_driver_labels(group_scores)
        rows.append(
            ScreeningRow(
                ticker=str(row["ticker"]),
                sector=str(row["sector"]),
                reference_price=round(float(row["price"]), 8),
                risk_exit=_rounded_optional_score(_optional_score(row.get("risk_exit"))),
                eligible=True,
                rank=rank,
                status=status,
                total_score=round(float(row["total_score"]), 8),
                momentum_score=_rounded_optional_score(group_scores["momentum"]),
                quality_score=_rounded_optional_score(group_scores["quality"]),
                value_score=_rounded_optional_score(group_scores["value"]),
                risk_score=_rounded_optional_score(group_scores["risk"]),
                factor_coverage=round(float(row["factor_coverage"]), 8),
                factor_contributions=_factor_contributions(row, resolved_strategy),
                positive_drivers=positive,
                risk_driver=risk_driver,
                exclusion_reasons=(),
            )
        )

    for _, row in excluded.sort_values("ticker").iterrows():
        coverage_value = row.get("factor_coverage", 0.0)
        rows.append(
            ScreeningRow(
                ticker=str(row["ticker"]),
                sector=str(row["sector"]),
                reference_price=round(float(row["price"]), 8),
                risk_exit=_rounded_optional_score(_optional_score(row.get("risk_exit"))),
                eligible=False,
                rank=None,
                status=ScreeningStatus.EXCLUDED,
                total_score=0.0,
                momentum_score=0.0,
                quality_score=0.0,
                value_score=0.0,
                risk_score=0.0,
                factor_coverage=0.0 if pd.isna(coverage_value) else float(coverage_value),
                factor_contributions=_factor_contributions(row, resolved_strategy),
                positive_drivers=(),
                risk_driver="",
                exclusion_reasons=tuple(row["_reasons"]),
            )
        )

    return ScreeningRun(
        rows=tuple(rows),
        eligible_count=len(eligible),
        excluded_count=len(excluded),
    )

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Any

import pandas as pd

from us_stock_quant.domain.factors import (
    GROUP_WEIGHTS,
    MOMENTUM_WEIGHTS,
    QUALITY_WEIGHTS,
    RISK_WEIGHTS,
    VALUE_WEIGHTS,
    normalize_factor_groups,
)
from us_stock_quant.domain.portfolio import PortfolioCandidate
from us_stock_quant.domain.statistics import weighted_available_score


class HoldingSyncStage(StrEnum):
    VALIDATING = "validating"
    PRICES = "prices"
    FUNDAMENTALS = "fundamentals"
    NEWS = "news"
    DECISION = "decision"
    COMPLETE = "complete"


class HoldingSyncState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    READY = "ready"
    PARTIAL = "partial"
    FAILED = "failed"


class HoldingDataStatus(StrEnum):
    READY = "ready"
    STALE = "stale"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class HoldingFactorEvidence:
    ticker: str
    sector: str
    analysis_origin: str
    eligible: bool
    factor_coverage: float
    shadow_score: float | None
    shadow_rank: int | None
    group_scores: Mapping[str, float | None]
    reason_codes: tuple[str, ...]
    candidate: PortfolioCandidate | None

    def __post_init__(self) -> None:
        ticker = self.ticker.strip().upper().replace(".", "-")
        if not ticker or len(ticker) > 16:
            raise ValueError("invalid holding evidence ticker")
        if not self.sector.strip():
            raise ValueError("holding evidence sector must be nonblank")
        if self.analysis_origin != "holding_overlay":
            raise ValueError("holding evidence origin is invalid")
        if not math.isfinite(self.factor_coverage) or not 0 <= self.factor_coverage <= 1:
            raise ValueError("holding factor coverage is invalid")
        if self.shadow_score is not None and (
            not math.isfinite(self.shadow_score) or not 0 <= self.shadow_score <= 100
        ):
            raise ValueError("holding shadow score is invalid")
        if self.shadow_rank is not None and self.shadow_rank < 1:
            raise ValueError("holding shadow rank is invalid")
        reasons = tuple(self.reason_codes)
        if len(reasons) != len(set(reasons)) or any(not item for item in reasons):
            raise ValueError("holding reason codes are invalid")
        groups = dict(self.group_scores)
        if set(groups) != set(GROUP_WEIGHTS):
            raise ValueError("holding group scores are invalid")
        if any(
            value is not None and (not math.isfinite(value) or not 0 <= value <= 100)
            for value in groups.values()
        ):
            raise ValueError("holding group score is invalid")
        if self.eligible != (self.candidate is not None):
            raise ValueError("holding candidate eligibility is inconsistent")
        object.__setattr__(self, "ticker", ticker)
        object.__setattr__(self, "reason_codes", reasons)
        object.__setattr__(self, "group_scores", MappingProxyType(groups))


_REQUIRED_COLUMNS = {
    "ticker",
    "sector",
    "price",
    "median_dollar_volume_20d",
    "valid_sessions",
    "price_coverage",
    "price_state",
    *MOMENTUM_WEIGHTS,
    *QUALITY_WEIGHTS,
    *VALUE_WEIGHTS,
    *RISK_WEIGHTS,
}


def _number(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _eligibility_reasons(row: Mapping[str, object]) -> list[str]:
    reasons: list[str] = []
    price = _number(row.get("price"))
    liquidity = _number(row.get("median_dollar_volume_20d"))
    sessions = _number(row.get("valid_sessions"))
    coverage = _number(row.get("price_coverage"))
    if price is None or price < 10:
        reasons.append("price_below_minimum")
    if liquidity is None or liquidity < 20_000_000:
        reasons.append("liquidity_below_minimum")
    if sessions is None or sessions < 252 or not sessions.is_integer():
        reasons.append("insufficient_history")
    if coverage is None or coverage < 0.70:
        reasons.append("low_coverage")
    if row.get("price_state") == "blocked":
        reasons.append("blocked_price_data")
    return reasons


def _value_inputs(reference: pd.Series, external: object) -> tuple[pd.Series, float | None]:
    numeric = pd.to_numeric(reference, errors="coerce")
    positive = numeric[numeric > 0]
    external_number = _number(external)
    if external_number is None:
        return numeric.where(numeric > 0), None
    if positive.empty:
        return numeric.where(numeric > 0), external_number if external_number > 0 else None
    minimum = float(positive.min())
    floor = minimum - max(abs(minimum) * 0.01, 1e-12)
    mapped_external = external_number if external_number > 0 else floor
    return numeric.where(numeric > 0, floor), mapped_external


def _external_percentile(
    reference: pd.Series,
    external: object,
    *,
    higher_is_better: bool = True,
) -> float | None:
    numeric = pd.to_numeric(reference, errors="coerce").dropna().astype(float)
    external_number = _number(external)
    if numeric.empty or external_number is None:
        return None
    if len(numeric) == 1:
        return 50.0
    low, high = numeric.quantile([0.025, 0.975])
    clipped = numeric.clip(lower=float(low), upper=float(high))
    observed = min(max(external_number, float(low)), float(high))
    if not higher_is_better:
        clipped = -clipped
        observed = -observed
    below = int((clipped < observed).sum())
    equal = int((clipped == observed).sum())
    position = below + equal / 2
    return min(100.0, max(0.0, position / (len(clipped) - 1) * 100.0))


def _group_scores(
    reference: pd.DataFrame,
    row: Mapping[str, object],
) -> tuple[dict[str, float | None], float, float | None]:
    factor_scores: dict[str, float | None] = {}
    for factor in MOMENTUM_WEIGHTS:
        factor_scores[factor] = _external_percentile(reference[factor], row.get(factor))
    for factor in QUALITY_WEIGHTS:
        factor_scores[factor] = _external_percentile(
            reference[factor],
            row.get(factor),
            higher_is_better=factor != "debt_to_equity",
        )
    for factor in VALUE_WEIGHTS:
        ref_values, external_value = _value_inputs(reference[factor], row.get(factor))
        factor_scores[factor] = _external_percentile(ref_values, external_value)
    factor_scores["volatility_63d"] = _external_percentile(
        reference["volatility_63d"], row.get("volatility_63d"), higher_is_better=False
    )
    factor_scores["max_drawdown_252d"] = _external_percentile(
        reference["max_drawdown_252d"],
        row.get("max_drawdown_252d"),
        higher_is_better=False,
    )
    reference_beta = 1.0 / (1.0 + pd.to_numeric(reference["beta_252d"], errors="coerce").abs())
    beta_value = _number(row.get("beta_252d"))
    beta_preference = None if beta_value is None else 1.0 / (1.0 + abs(beta_value))
    factor_scores["beta_252d"] = _external_percentile(reference_beta, beta_preference)

    specifications = {
        "momentum": MOMENTUM_WEIGHTS,
        "quality": QUALITY_WEIGHTS,
        "value": VALUE_WEIGHTS,
        "risk": RISK_WEIGHTS,
    }
    groups: dict[str, float | None] = {}
    coverage = 0.0
    for group, weights in specifications.items():
        score, group_coverage = weighted_available_score(
            {factor: factor_scores[factor] for factor in weights},
            weights,
        )
        groups[group] = score
        coverage += GROUP_WEIGHTS[group] * group_coverage
    total, _ = weighted_available_score(groups, GROUP_WEIGHTS)
    return groups, coverage, total if coverage >= 0.70 else None


def score_holding_against_reference(
    reference_frame: pd.DataFrame,
    holding_row: Mapping[str, Any],
) -> HoldingFactorEvidence:
    if not isinstance(reference_frame, pd.DataFrame) or reference_frame.empty:
        raise ValueError("holding reference frame must not be empty")
    missing = sorted(_REQUIRED_COLUMNS.difference(reference_frame.columns))
    if missing:
        raise ValueError(f"holding reference frame is missing: {', '.join(missing)}")
    reference = reference_frame.copy(deep=True)
    ticker = str(holding_row.get("ticker", "")).strip().upper().replace(".", "-")
    sector = str(holding_row.get("sector", "")).strip()
    if not ticker or not sector:
        raise ValueError("holding ticker and sector must be nonblank")

    reasons = _eligibility_reasons(holding_row)
    groups, factor_coverage, total_score = _group_scores(reference, holding_row)
    if total_score is None:
        reasons.append("low_factor_coverage")

    reference_scores = pd.to_numeric(
        normalize_factor_groups(reference)["total_score"], errors="coerce"
    ).dropna()
    shadow_score = None if total_score is None else float(total_score)
    shadow_rank = None if shadow_score is None else int((reference_scores > shadow_score).sum()) + 1
    reason_codes = tuple(dict.fromkeys(reasons))
    eligible = not reason_codes and shadow_score is not None and shadow_rank is not None
    candidate = (
        PortfolioCandidate(ticker, sector, shadow_rank, shadow_score)
        if eligible and shadow_rank is not None and shadow_score is not None
        else None
    )
    return HoldingFactorEvidence(
        ticker=ticker,
        sector=sector,
        analysis_origin="holding_overlay",
        eligible=eligible,
        factor_coverage=round(factor_coverage, 12),
        shadow_score=shadow_score,
        shadow_rank=shadow_rank,
        group_scores=groups,
        reason_codes=reason_codes,
        candidate=candidate,
    )

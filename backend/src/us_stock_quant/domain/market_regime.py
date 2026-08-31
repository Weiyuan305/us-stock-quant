from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd


@dataclass(frozen=True, slots=True)
class MarketRegimeInputs:
    spy_close: float
    spy_ma50: float
    spy_ma200: float
    breadth_above_ma200: float
    spy_rv20: float
    spy_rv20_percentile: float
    ndx_spy_relative_return_60d: float
    ten_year_yield: float


@dataclass(frozen=True, slots=True)
class MarketRegime:
    score: float
    label: str
    components: dict[str, float]
    explanations: dict[str, str]
    ten_year_yield: float


def _map_clipped(value: float, low: float, high: float, points: float) -> float:
    if high <= low:
        raise ValueError("high must be greater than low")
    return min(points, max(0.0, (value - low) / (high - low) * points))


def realized_volatility_20(adjusted_close: pd.Series) -> float:
    values = pd.to_numeric(adjusted_close, errors="raise").astype(float)
    if len(values) < 21 or not np.isfinite(values).all() or (values <= 0).any():
        raise ValueError("SPY RV20 history is incomplete")
    returns = np.log(values).diff().dropna().iloc[-20:]
    return float(returns.std(ddof=1) * np.sqrt(252))


def realized_volatility_percentile(
    adjusted_close: pd.Series,
    *,
    lookback: int = 252,
    as_of_index: int | None = None,
) -> float:
    if isinstance(lookback, bool) or type(lookback) is not int or lookback <= 0:
        raise ValueError("SPY RV20 percentile lookback is invalid")
    values = pd.to_numeric(adjusted_close, errors="raise").astype(float)
    if as_of_index is not None:
        if (
            isinstance(as_of_index, bool)
            or type(as_of_index) is not int
            or not 0 <= as_of_index < len(values)
        ):
            raise ValueError("SPY RV20 as-of index is invalid")
        values = values.iloc[: as_of_index + 1]
    if not np.isfinite(values).all() or (values <= 0).any():
        raise ValueError("SPY RV20 percentile history is incomplete")
    rolling = np.log(values).diff().rolling(20).std(ddof=1) * np.sqrt(252)
    history = rolling.dropna().iloc[-lookback:]
    if len(history) < lookback:
        raise ValueError("SPY RV20 percentile history is incomplete")
    return float(history.rank(method="average", pct=True).iloc[-1])


def score_regime(inputs: MarketRegimeInputs) -> MarketRegime:
    if not isinstance(inputs, MarketRegimeInputs) or any(
        not math.isfinite(float(value))
        for value in (
            inputs.spy_close,
            inputs.spy_ma50,
            inputs.spy_ma200,
            inputs.breadth_above_ma200,
            inputs.spy_rv20,
            inputs.spy_rv20_percentile,
            inputs.ndx_spy_relative_return_60d,
            inputs.ten_year_yield,
        )
    ):
        raise ValueError("market regime inputs are invalid")
    if not 0 <= inputs.spy_rv20_percentile <= 1 or inputs.spy_rv20 < 0:
        raise ValueError("market regime inputs are invalid")
    components = {
        "spy_above_ma200": 20.0 if inputs.spy_close > inputs.spy_ma200 else 0.0,
        "ma50_above_ma200": 15.0 if inputs.spy_ma50 > inputs.spy_ma200 else 0.0,
        "breadth": _map_clipped(inputs.breadth_above_ma200, 0.30, 0.70, 30.0),
        "spy_rv20": min(25.0, max(0.0, 25.0 * (1 - inputs.spy_rv20_percentile))),
        "relative_strength": _map_clipped(inputs.ndx_spy_relative_return_60d, -0.10, 0.10, 10.0),
    }
    score = round(sum(components.values()), 4)
    label = "risk_off" if score < 40 else "neutral" if score < 70 else "risk_on"
    explanations = {
        "spy_above_ma200": "SPY is above its 200-session average"
        if components["spy_above_ma200"]
        else "SPY is not above its 200-session average",
        "ma50_above_ma200": "SPY MA50 is above MA200"
        if components["ma50_above_ma200"]
        else "SPY MA50 is not above MA200",
        "breadth": f"{inputs.breadth_above_ma200:.0%} of the universe is above MA200",
        "spy_rv20": (
            f"SPY 20-session realized volatility is {inputs.spy_rv20:.1%}; "
            f"252-observation percentile is {inputs.spy_rv20_percentile:.1%}"
        ),
        "relative_strength": (
            f"Nasdaq relative 60-session return is {inputs.ndx_spy_relative_return_60d:.1%}"
        ),
    }
    return MarketRegime(score, label, components, explanations, inputs.ten_year_yield)

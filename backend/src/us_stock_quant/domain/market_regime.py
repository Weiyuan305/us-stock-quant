from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class MarketRegimeInputs:
    spy_close: float
    spy_ma50: float
    spy_ma200: float
    breadth_above_ma200: float
    vix: float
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


def score_regime(inputs: MarketRegimeInputs) -> MarketRegime:
    components = {
        "spy_above_ma200": 20.0 if inputs.spy_close > inputs.spy_ma200 else 0.0,
        "ma50_above_ma200": 15.0 if inputs.spy_ma50 > inputs.spy_ma200 else 0.0,
        "breadth": _map_clipped(inputs.breadth_above_ma200, 0.30, 0.70, 30.0),
        "vix": _map_clipped(35.0 - inputs.vix, 0.0, 20.0, 25.0),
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
        "vix": f"VIX is {inputs.vix:.1f}",
        "relative_strength": (
            f"Nasdaq relative 60-session return is {inputs.ndx_spy_relative_return_60d:.1%}"
        ),
    }
    return MarketRegime(score, label, components, explanations, inputs.ten_year_yield)

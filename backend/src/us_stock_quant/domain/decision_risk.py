from __future__ import annotations

import math
from collections.abc import Sequence
from decimal import ROUND_HALF_UP, Decimal

import numpy as np
import pandas as pd


def atr14_risk_exit(frame: pd.DataFrame) -> Decimal | None:
    required = {"high", "low", "close", "adjusted_close"}
    if not required <= set(frame.columns) or len(frame) < 15:
        return None
    values = frame.loc[:, ["high", "low", "close", "adjusted_close"]].apply(
        pd.to_numeric,
        errors="coerce",
    )
    if values.isna().any().any() or not np.isfinite(values.to_numpy()).all():
        return None
    if (values[["high", "low", "close", "adjusted_close"]].le(0)).any().any():
        return None
    scale = values["adjusted_close"] / values["close"]
    adjusted_high = values["high"] * scale
    adjusted_low = values["low"] * scale
    previous_close = values["adjusted_close"].shift(1)
    true_range = pd.concat(
        (
            adjusted_high - adjusted_low,
            (adjusted_high - previous_close).abs(),
            (adjusted_low - previous_close).abs(),
        ),
        axis=1,
    ).max(axis=1)
    atr = float(true_range.iloc[-14:].mean())
    entry = float(values["adjusted_close"].iloc[-1])
    if not math.isfinite(atr) or atr <= 0 or not math.isfinite(entry):
        return None
    distance = max(2.0 * atr, entry * 0.03)
    risk_exit = entry - distance
    if risk_exit <= 0 or risk_exit >= entry:
        return None
    return Decimal(str(risk_exit)).quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP)


def quarter_kelly_cap(
    returns: Sequence[float],
    *,
    mature: bool,
) -> Decimal | None:
    if not mature or len(returns) < 2:
        return None
    values = np.asarray(tuple(returns), dtype=float)
    if not np.isfinite(values).all():
        return None
    variance = float(np.var(values, ddof=1))
    if variance <= np.finfo(float).eps:
        return None
    raw = max(0.0, float(np.mean(values)) / variance)
    cap = min(1.0, raw / 4.0)
    return Decimal(str(cap)).quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP)


def daily_loss_halted(
    opening_equity: Decimal | None,
    current_equity: Decimal | None,
    maximum_loss_ratio: Decimal,
) -> bool | None:
    if opening_equity is None or current_equity is None:
        return None
    if (
        not opening_equity.is_finite()
        or not current_equity.is_finite()
        or opening_equity <= 0
        or current_equity < 0
    ):
        raise ValueError("daily equity evidence is invalid")
    return (opening_equity - current_equity) / opening_equity >= maximum_loss_ratio


__all__ = ["atr14_risk_exit", "daily_loss_halted", "quarter_kelly_cap"]

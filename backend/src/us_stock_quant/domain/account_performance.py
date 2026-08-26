from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal


@dataclass(frozen=True, slots=True)
class ValuationPeriod:
    beginning_value: Decimal
    external_flow: Decimal
    ending_value: Decimal

    def __post_init__(self) -> None:
        if self.beginning_value <= 0:
            raise ValueError("beginning value must be positive")
        if self.ending_value < 0:
            raise ValueError("ending value cannot be negative")


def time_weighted_return(periods: Sequence[ValuationPeriod]) -> float | None:
    if not periods:
        return None
    growth = Decimal("1")
    for period in periods:
        growth *= (period.ending_value - period.external_flow) / period.beginning_value
    return float(growth - Decimal("1"))


def money_weighted_return(
    cash_flows: Sequence[tuple[date, Decimal]],
) -> float | None:
    flows = tuple(sorted(cash_flows, key=lambda item: item[0]))
    if (
        len(flows) < 2
        or flows[-1][0] <= flows[0][0]
        or not any(value < 0 for _, value in flows)
        or not any(value > 0 for _, value in flows)
    ):
        return None
    first = flows[0][0]

    def npv(rate: float) -> float:
        return sum(
            float(value) / (1.0 + rate) ** ((day - first).days / 365.0) for day, value in flows
        )

    low = -0.999999
    high = 10.0
    low_value = npv(low)
    high_value = npv(high)
    while low_value * high_value > 0 and high < 1_000_000:
        high *= 10
        high_value = npv(high)
    if low_value * high_value > 0:
        return None
    for _ in range(200):
        middle = (low + high) / 2
        value = npv(middle)
        if abs(value) < 1e-10:
            return middle
        if low_value * value <= 0:
            high = middle
        else:
            low = middle
            low_value = value
    return (low + high) / 2

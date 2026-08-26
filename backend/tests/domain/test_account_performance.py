from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from us_stock_quant.domain.account_performance import (
    ValuationPeriod,
    money_weighted_return,
    time_weighted_return,
)


def test_money_weighted_return_matches_one_year_cash_flow() -> None:
    result = money_weighted_return(
        (
            (date(2025, 1, 1), Decimal("-1000")),
            (date(2026, 1, 1), Decimal("1100")),
        )
    )

    assert result == pytest.approx(0.10, abs=1e-8)


def test_time_weighted_return_removes_external_deposit() -> None:
    result = time_weighted_return(
        (
            ValuationPeriod(Decimal("1000"), Decimal("500"), Decimal("1600")),
            ValuationPeriod(Decimal("1600"), Decimal("0"), Decimal("1760")),
        )
    )

    assert result == pytest.approx(0.21, abs=1e-10)


def test_performance_is_unavailable_without_sufficient_valid_evidence() -> None:
    assert money_weighted_return(((date(2026, 1, 1), Decimal("100")),)) is None
    assert (
        money_weighted_return(
            (
                (date(2026, 1, 1), Decimal("-100")),
                (date(2026, 1, 1), Decimal("100")),
            )
        )
        is None
    )
    assert time_weighted_return(()) is None
    with pytest.raises(ValueError, match="beginning value"):
        time_weighted_return((ValuationPeriod(Decimal("0"), Decimal("0"), Decimal("1")),))

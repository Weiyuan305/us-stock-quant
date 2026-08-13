from decimal import Decimal

import pytest

from us_stock_quant.domain.money import (
    cents_to_usd,
    usd_to_cents,
    validate_cash_balance_usd,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        (0, 0),
        (Decimal("1250.50"), 125_050),
        (1_000_000_000_000, 100_000_000_000_000),
    ],
)
def test_usd_to_cents_preserves_null_zero_and_exact_money(
    value: object,
    expected: int | None,
) -> None:
    assert usd_to_cents(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        True,
        -0.01,
        float("nan"),
        float("inf"),
        "100",
        Decimal("1.001"),
        Decimal("1000000000000.01"),
    ],
)
def test_cash_balance_rejects_unsafe_values(value: object) -> None:
    with pytest.raises(ValueError, match="cash balance"):
        validate_cash_balance_usd(value)


def test_cents_to_usd_preserves_absence_and_explicit_zero() -> None:
    assert cents_to_usd(None) is None
    assert cents_to_usd(0) == 0.0
    assert cents_to_usd(125_050) == 1250.5

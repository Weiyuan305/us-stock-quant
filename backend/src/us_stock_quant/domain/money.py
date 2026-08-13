from __future__ import annotations

from decimal import Decimal, InvalidOperation

CENT = Decimal("0.01")
MAX_CASH_BALANCE_USD = Decimal("1000000000000.00")


def validate_cash_balance_usd(value: object | None) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, bool) or isinstance(value, str):
        raise ValueError("cash balance must be a numeric USD amount")
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError) as error:
        raise ValueError("cash balance must be a numeric USD amount") from error
    if not amount.is_finite() or amount < 0 or amount > MAX_CASH_BALANCE_USD:
        raise ValueError("cash balance must be between 0 and 1000000000000 USD")
    try:
        rounded = amount.quantize(CENT)
    except InvalidOperation as error:
        raise ValueError("cash balance must have at most two decimal places") from error
    if rounded != amount:
        raise ValueError("cash balance must have at most two decimal places")
    return rounded


def usd_to_cents(value: object | None) -> int | None:
    amount = validate_cash_balance_usd(value)
    return None if amount is None else int(amount * 100)


def cents_to_usd(value: int | None) -> float | None:
    return None if value is None else float(Decimal(value) / 100)

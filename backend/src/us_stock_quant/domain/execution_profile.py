from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum


class ShareMode(StrEnum):
    WHOLE = "whole"
    FRACTIONAL = "fractional"


def _decimal(value: Decimal, field: str, *, allow_zero: bool = True) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError(f"{field} is invalid")
    if value < 0 or (not allow_zero and value == 0):
        raise ValueError(f"{field} is invalid")
    return value


@dataclass(frozen=True, slots=True)
class ExecutionProfile:
    id: str
    account_id: str
    share_mode: ShareMode
    quantity_increment: Decimal
    minimum_order_notional: Decimal
    cash_buffer_ratio: Decimal
    rebalance_band_ratio: Decimal
    fee_fixed: Decimal
    fee_rate: Decimal
    allow_unsettled_sale_proceeds: bool
    checksum: str

    @classmethod
    def create(
        cls,
        *,
        account_id: str,
        share_mode: ShareMode,
        quantity_increment: Decimal,
        minimum_order_notional: Decimal = Decimal("0"),
        cash_buffer_ratio: Decimal = Decimal("0"),
        rebalance_band_ratio: Decimal = Decimal("0"),
        fee_fixed: Decimal = Decimal("0"),
        fee_rate: Decimal = Decimal("0"),
        allow_unsettled_sale_proceeds: bool = False,
    ) -> ExecutionProfile:
        if not account_id:
            raise ValueError("account id is required")
        increment = _decimal(quantity_increment, "quantity increment", allow_zero=False)
        if share_mode is ShareMode.WHOLE and increment != increment.to_integral_value():
            raise ValueError("whole-share quantity increment must be an integer")
        minimum = _decimal(minimum_order_notional, "minimum order")
        buffer = _decimal(cash_buffer_ratio, "cash buffer")
        band = _decimal(rebalance_band_ratio, "rebalance band")
        fixed = _decimal(fee_fixed, "fixed fee")
        rate = _decimal(fee_rate, "fee rate")
        if buffer >= 1:
            raise ValueError("cash buffer must be below one")
        if band >= 1:
            raise ValueError("rebalance band must be below one")
        if rate >= 1:
            raise ValueError("fee rate must be below one")
        payload = {
            "account_id": account_id,
            "share_mode": share_mode.value,
            "quantity_increment": str(increment),
            "minimum_order_notional": str(minimum),
            "cash_buffer_ratio": str(buffer),
            "rebalance_band_ratio": str(band),
            "fee_fixed": str(fixed),
            "fee_rate": str(rate),
            "allow_unsettled_sale_proceeds": bool(allow_unsettled_sale_proceeds),
        }
        checksum = hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        return cls(
            id=f"execution-profile-{checksum[:24]}",
            account_id=account_id,
            share_mode=share_mode,
            quantity_increment=increment,
            minimum_order_notional=minimum,
            cash_buffer_ratio=buffer,
            rebalance_band_ratio=band,
            fee_fixed=fixed,
            fee_rate=rate,
            allow_unsettled_sale_proceeds=bool(allow_unsettled_sale_proceeds),
            checksum=checksum,
        )

    def to_json(self) -> dict[str, object]:
        return {
            "id": self.id,
            "account_id": self.account_id,
            "share_mode": self.share_mode.value,
            "quantity_increment": str(self.quantity_increment),
            "minimum_order_notional": str(self.minimum_order_notional),
            "cash_buffer_ratio": str(self.cash_buffer_ratio),
            "rebalance_band_ratio": str(self.rebalance_band_ratio),
            "fee_fixed": str(self.fee_fixed),
            "fee_rate": str(self.fee_rate),
            "allow_unsettled_sale_proceeds": self.allow_unsettled_sale_proceeds,
            "checksum": self.checksum,
        }


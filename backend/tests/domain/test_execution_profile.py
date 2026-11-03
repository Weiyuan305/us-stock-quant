from __future__ import annotations

from decimal import Decimal

import pytest

from us_stock_quant.domain.execution_profile import ExecutionProfile, ShareMode


def test_whole_share_profile_requires_integer_increment() -> None:
    profile = ExecutionProfile.create(
        account_id="account-1",
        share_mode=ShareMode.WHOLE,
        quantity_increment=Decimal("1"),
        minimum_order_notional=Decimal("5"),
        cash_buffer_ratio=Decimal("0.05"),
        rebalance_band_ratio=Decimal("0.01"),
        fee_fixed=Decimal("0"),
        fee_rate=Decimal("0"),
        allow_unsettled_sale_proceeds=False,
    )

    assert profile.id.startswith("execution-profile-")
    assert len(profile.checksum) == 64
    assert profile.single_trade_risk_ratio == Decimal("0.02")
    assert profile.daily_loss_halt_ratio == Decimal("0.05")

    with pytest.raises(ValueError, match="whole-share"):
        ExecutionProfile.create(
            account_id="account-1",
            share_mode=ShareMode.WHOLE,
            quantity_increment=Decimal("0.001"),
        )


def test_fractional_profile_validates_ratios_and_money() -> None:
    with pytest.raises(ValueError, match="cash buffer"):
        ExecutionProfile.create(
            account_id="account-1",
            share_mode=ShareMode.FRACTIONAL,
            quantity_increment=Decimal("0.001"),
            cash_buffer_ratio=Decimal("1"),
        )
    with pytest.raises(ValueError, match="minimum order"):
        ExecutionProfile.create(
            account_id="account-1",
            share_mode=ShareMode.FRACTIONAL,
            quantity_increment=Decimal("0.001"),
            minimum_order_notional=Decimal("-1"),
        )

from __future__ import annotations

from decimal import Decimal

import pytest

from us_stock_quant.domain.decision_readiness import DecisionReadinessState
from us_stock_quant.domain.execution_profile import ExecutionProfile, ShareMode
from us_stock_quant.domain.execution_sizing import PositionInput, SizingRequest, size_manual_actions


def _profile(
    mode: ShareMode = ShareMode.WHOLE, *, allow_unsettled_sale_proceeds: bool = False
) -> ExecutionProfile:
    return ExecutionProfile.create(
        account_id="account-1",
        share_mode=mode,
        quantity_increment=Decimal("1" if mode is ShareMode.WHOLE else "0.001"),
        minimum_order_notional=Decimal("5"),
        cash_buffer_ratio=Decimal("0.10"),
        rebalance_band_ratio=Decimal("0.01"),
        fee_fixed=Decimal("1"),
        fee_rate=Decimal("0"),
        allow_unsettled_sale_proceeds=allow_unsettled_sale_proceeds,
    )


def test_whole_share_sizing_reserves_cash_and_never_overspends() -> None:
    result = size_manual_actions(
        SizingRequest(
            readiness=DecisionReadinessState.MANUAL_ACTIONABLE,
            settled_cash=Decimal("1000"),
            positions=(),
            prices={"AAPL": Decimal("190"), "MSFT": Decimal("400")},
            target_weights={"AAPL": Decimal("0.50"), "MSFT": Decimal("0.50")},
            sectors={"AAPL": "Technology", "MSFT": "Technology"},
            profile=_profile(),
        )
    )

    assert result.orders[0].ticker == "AAPL"
    assert {order.ticker: order.quantity for order in result.orders} == {
        "AAPL": Decimal("2"),
        "MSFT": Decimal("1"),
    }
    assert result.estimated_cash_after >= Decimal("100")
    assert result.total_buy_notional + result.total_fees <= Decimal("900")


def test_research_only_retains_targets_but_emits_no_executable_orders() -> None:
    result = size_manual_actions(
        SizingRequest(
            readiness=DecisionReadinessState.RESEARCH_ONLY,
            settled_cash=Decimal("1000"),
            positions=(),
            prices={"AAPL": Decimal("200")},
            target_weights={"AAPL": Decimal("1")},
            sectors={"AAPL": "Technology"},
            profile=_profile(),
        )
    )

    assert result.research_targets["AAPL"].target_notional == Decimal("1000")
    assert result.orders == ()
    assert result.reason_codes == ("decision_not_manual_actionable",)


def test_sizing_sells_above_band_before_buying_and_honors_fractional_increment() -> None:
    result = size_manual_actions(
        SizingRequest(
            readiness=DecisionReadinessState.MANUAL_ACTIONABLE,
            settled_cash=Decimal("10"),
            positions=(PositionInput("AAPL", Decimal("10")),),
            prices={"AAPL": Decimal("100"), "MSFT": Decimal("100")},
            target_weights={"AAPL": Decimal("0.50"), "MSFT": Decimal("0.50")},
            sectors={"AAPL": "Technology", "MSFT": "Technology"},
            profile=_profile(ShareMode.FRACTIONAL, allow_unsettled_sale_proceeds=True),
        )
    )

    assert result.orders[0].side == "sell"
    assert result.orders[1].side == "buy"
    assert all(order.quantity.as_tuple().exponent >= -3 for order in result.orders)


def test_sizing_rejects_an_unpriced_current_position_instead_of_omitting_it() -> None:
    with pytest.raises(ValueError, match="current-position price"):
        size_manual_actions(
            SizingRequest(
                readiness=DecisionReadinessState.MANUAL_ACTIONABLE,
                settled_cash=Decimal("100"),
                positions=(PositionInput("INTC", Decimal("10")),),
                prices={"AAPL": Decimal("200")},
                target_weights={"AAPL": Decimal("1")},
                sectors={"AAPL": "Technology", "INTC": "Technology"},
                profile=_profile(),
            )
        )

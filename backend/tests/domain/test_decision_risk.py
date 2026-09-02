from decimal import Decimal

import pandas as pd

from us_stock_quant.domain.decision_risk import atr14_risk_exit, quarter_kelly_cap


def test_atr14_risk_exit_uses_adjusted_complete_ohlc() -> None:
    frame = pd.DataFrame(
        {
            "high": [102.0] * 15,
            "low": [98.0] * 15,
            "close": [100.0] * 15,
            "adjusted_close": [100.0] * 15,
        }
    )
    assert atr14_risk_exit(frame) == Decimal("92.00000000")


def test_quarter_kelly_is_shrink_only_and_requires_mature_evidence() -> None:
    assert quarter_kelly_cap((0.01, -0.005, 0.008, 0.002), mature=False) is None
    cap = quarter_kelly_cap((0.01, -0.005, 0.008, 0.002), mature=True)
    assert cap is not None
    assert Decimal("0") <= cap <= Decimal("1")

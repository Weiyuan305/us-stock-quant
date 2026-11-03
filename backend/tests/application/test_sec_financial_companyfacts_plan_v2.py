from __future__ import annotations

from datetime import UTC, datetime

import pandas as pd
import pytest

from us_stock_quant.application.sec_financial_companyfacts_plan_v2 import (
    plan_bank_companyfacts,
)


def _bars() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "session": "2026-09-04",
                "ticker": "BAC",
                "sector": "Financials",
                "cik": 70858.0,
                "close": 50.0,
                "available_at": datetime(2026, 9, 4, 20, tzinfo=UTC),
            },
            {
                "session": "2026-09-04",
                "ticker": "JPM",
                "sector": "Financials",
                "cik": 19617.0,
                "close": 358.64,
                "available_at": datetime(2026, 9, 4, 20, tzinfo=UTC),
            },
        ]
    )


def test_plan_pins_cik_and_price_from_one_validated_snapshot_session() -> None:
    plan = plan_bank_companyfacts(
        _bars(),
        snapshot_id="live-2026-09-04-example",
        snapshot_checksum="a" * 64,
        tickers=("BAC", "JPM"),
        decision_at=datetime(2026, 9, 4, 20, tzinfo=UTC),
    )
    assert plan.tickers == ("BAC", "JPM")
    assert plan.cik_by_ticker == {"BAC": 70858, "JPM": 19617}
    assert plan.latest_prices == {"BAC": 50.0, "JPM": 358.64}


def test_plan_rejects_missing_or_nonfinancial_point_in_time_identity() -> None:
    with pytest.raises(ValueError, match="coverage"):
        plan_bank_companyfacts(
            _bars(),
            snapshot_id="live-2026-09-04-example",
            snapshot_checksum="a" * 64,
            tickers=("BAC", "GS"),
            decision_at=datetime(2026, 9, 4, 20, tzinfo=UTC),
        )
    bars = _bars()
    bars.loc[bars.ticker.eq("BAC"), "sector"] = "Information Technology"
    with pytest.raises(ValueError, match="financial"):
        plan_bank_companyfacts(
            bars,
            snapshot_id="live-2026-09-04-example",
            snapshot_checksum="a" * 64,
            tickers=("BAC", "JPM"),
            decision_at=datetime(2026, 9, 4, 20, tzinfo=UTC),
        )

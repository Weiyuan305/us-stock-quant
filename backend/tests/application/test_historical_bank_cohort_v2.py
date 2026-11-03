from __future__ import annotations

from datetime import UTC, datetime

import pandas as pd
import pytest

from us_stock_quant.application.historical_bank_cohort_v2 import plan_historical_bank_cohort

AS_OF = datetime(2026, 9, 7, tzinfo=UTC)


def labels(**changes: object) -> pd.DataFrame:
    first = {
        "effective_date": "2023-03-01",
        "ticker": "JPM",
        "source_ticker": "JPM",
        "sector": "Financials",
        "cik": 19617,
        "subindustry": "Diversified Banks",
        "revision_id": 1234,
        "revision_timestamp": datetime(2023, 2, 28, tzinfo=UTC),
        "raw_sha256": "a" * 64,
    }
    first.update(changes)
    return pd.DataFrame([first])


def test_historical_bank_plan_keeps_delisted_issuer_without_current_price() -> None:
    rows = pd.concat(
        [
            labels(),
            labels(ticker="SBNY", source_ticker="SBNY", cik=1288784),
            labels(
                ticker="GS",
                source_ticker="GS",
                cik=886982,
                subindustry="Investment Banking & Brokerage",
            ),
        ],
        ignore_index=True,
    )
    plan = plan_historical_bank_cohort(
        rows,
        snapshot_id="live-2026-09-04-abc",
        snapshot_checksum="b" * 64,
        as_of=AS_OF,
    )
    assert plan.tickers == ("JPM", "SBNY")
    assert plan.cik_by_ticker == {"JPM": 19617, "SBNY": 1288784}
    assert plan.classified_rows == 2


@pytest.mark.parametrize(
    "change",
    [
        {"sector": "Industrials"},
        {"revision_timestamp": datetime(2027, 1, 1, tzinfo=UTC)},
        {"raw_sha256": "bad"},
        {"cik": None},
    ],
)
def test_historical_bank_plan_rejects_unproved_identity(change: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        plan_historical_bank_cohort(
            labels(**change),
            snapshot_id="live-2026-09-04-abc",
            snapshot_checksum="b" * 64,
            as_of=AS_OF,
        )


def test_historical_bank_plan_rejects_symbol_reuse_across_ciks() -> None:
    rows = pd.concat([labels(), labels(effective_date="2024-01-01", cik=99999)])
    with pytest.raises(ValueError, match="identity"):
        plan_historical_bank_cohort(
            rows,
            snapshot_id="live-2026-09-04-abc",
            snapshot_checksum="b" * 64,
            as_of=AS_OF,
        )

from datetime import UTC, datetime

import pandas as pd
import pytest

from us_stock_quant.application.bank_price_identity_v2 import audit_bank_price_identity
from us_stock_quant.application.historical_bank_cohort_v2 import HistoricalBankCohortPlan

AS_OF = datetime(2026, 9, 7, tzinfo=UTC)


def cohort() -> HistoricalBankCohortPlan:
    return HistoricalBankCohortPlan(
        "live-2026-09-04-example",
        "a" * 64,
        AS_OF,
        ("JPM", "STI"),
        {"JPM": 19617, "STI": 750556},
        20,
        "b" * 64,
    )


def bars() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "session": "2019-10-01",
                "ticker": "STI",
                "cik": 750556,
                "sector": "Financials",
                "close": 60.0,
                "available_at": "2019-10-02T01:00:00Z",
            },
            {
                "session": "2026-09-04",
                "ticker": "STI",
                "cik": None,
                "sector": None,
                "close": 7.69,
                "available_at": "2026-09-05T01:00:00Z",
            },
            {
                "session": "2026-09-04",
                "ticker": "JPM",
                "cik": 19617,
                "sector": "Financials",
                "close": 358.64,
                "available_at": "2026-09-05T01:00:00Z",
            },
        ]
    )


def test_bank_price_audit_keeps_only_same_company_and_time() -> None:
    audit = audit_bank_price_identity(cohort(), bars())

    assert set(audit.verified["ticker"]) == {"JPM", "STI"}
    assert len(audit.verified) == 2
    assert audit.gaps.to_dict("records") == [
        {"session": "2026-09-04", "ticker": "STI", "reason": "cik_missing"}
    ]


def test_bank_price_audit_does_not_backfill_missing_identity_from_cohort() -> None:
    source = bars().loc[lambda frame: frame["ticker"].eq("STI") & frame["cik"].isna()]
    audit = audit_bank_price_identity(cohort(), source)

    assert audit.verified.empty
    assert audit.gaps["reason"].tolist() == ["cik_missing"]


def test_bank_price_audit_rejects_duplicate_symbol_session() -> None:
    source = pd.concat([bars(), bars().iloc[[0]]], ignore_index=True)
    with pytest.raises(ValueError, match="duplicate"):
        audit_bank_price_identity(cohort(), source)


@pytest.mark.parametrize(
    "change,reason",
    [
        ({"cik": "not-a-cik"}, "cik_invalid"),
        ({"cik": 12345}, "cik_mismatch"),
        ({"sector": "Technology"}, "sector_mismatch"),
        ({"close": -1}, "invalid_price"),
        ({"available_at": "2026-10-01T01:00:00Z"}, "bar_not_available_at_snapshot"),
    ],
)
def test_bank_price_audit_rejects_unproved_price_rows(
    change: dict[str, object], reason: str
) -> None:
    source = bars().iloc[[0]].copy()
    if "cik" in change and isinstance(change["cik"], str):
        source["cik"] = source["cik"].astype(object)
    for column, value in change.items():
        source.loc[source.index[0], column] = value

    audit = audit_bank_price_identity(cohort(), source)

    assert audit.verified.empty
    assert audit.gaps["reason"].tolist() == [reason]

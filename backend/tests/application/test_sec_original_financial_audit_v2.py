from __future__ import annotations

from datetime import UTC, date, datetime

import pandas as pd

from tests.infrastructure.test_sec_original_financial_v2 import (
    ACCEPTED,
    ACCESSION,
    asset,
    collected,
)
from us_stock_quant.application.sec_original_financial_audit_v2 import audit_financial_fact_frame
from us_stock_quant.infrastructure.sec_provider import SecFundamentalProvider


def frame(**overrides: object) -> pd.DataFrame:
    row = {
        "ticker": "META",
        "cik": 1326801,
        "tag": "Assets",
        "value": 100.0,
        "unit": "USD",
        "period_start": None,
        "period_end": date(2023, 12, 31),
        "fiscal_year": 2023,
        "fiscal_period": "FY",
        "form": "10-K",
        "filing_date": date(2024, 2, 2),
        "accepted_at": None,
        "available_at": datetime(2024, 2, 3, tzinfo=UTC),
        "accession": ACCESSION,
    }
    row.update(overrides)
    return pd.DataFrame([row], columns=SecFundamentalProvider._facts_frame([]).columns)


def test_exact_original_value_is_admitted_with_original_acceptance() -> None:
    result = audit_financial_fact_frame(frame(), [collected(asset())])
    assert result.matched_count == 1
    assert result.blocked_count == 0
    assert result.facts.iloc[0]["accepted_at"] == ACCEPTED
    assert result.facts.iloc[0]["available_at"] == ACCEPTED


def test_same_accession_is_not_enough_when_value_period_or_cik_disagrees() -> None:
    filing = collected(asset())
    for override in (
        {"value": 101.0},
        {"period_end": date(2023, 9, 30)},
        {"cik": 1326802},
        {"unit": "EUR"},
        {"form": "10-Q"},
    ):
        result = audit_financial_fact_frame(frame(**override), [filing])
        assert result.matched_count == 0
        assert result.blocked_count == 1
        assert len(result.facts) == 0


def test_dimensioned_only_original_is_not_usable() -> None:
    segment = (
        '<xbrli:segment><xbrldi:explicitMember dimension="axis">'
        "member</xbrldi:explicitMember></xbrli:segment>"
    )
    result = audit_financial_fact_frame(frame(), [collected(asset(), context=segment)])
    assert result.matched_count == 0
    assert result.blocked_reasons["original_fact_missing_or_mismatched"] == 1


def test_missing_original_filing_is_explicit_gap() -> None:
    result = audit_financial_fact_frame(frame(), [])
    assert result.blocked_reasons == {"original_filing_missing": 1}


def test_duplicate_input_indexes_do_not_re_admit_blocked_rows() -> None:
    repeated = pd.concat([frame(), frame(value=101.0)])
    assert repeated.index.tolist() == [0, 0]
    result = audit_financial_fact_frame(repeated, [collected(asset())])
    assert result.matched_count == 1
    assert result.blocked_count == 1

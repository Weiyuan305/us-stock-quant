from datetime import UTC, datetime

import pytest

from us_stock_quant.application.bank_reporting_sources_v2 import (
    partition_bank_reporting_sources,
)
from us_stock_quant.application.historical_bank_cohort_v2 import HistoricalBankCohortPlan


def cohort(**identities: int) -> HistoricalBankCohortPlan:
    return HistoricalBankCohortPlan(
        snapshot_id="live-2026-09-04-example",
        snapshot_checksum="a" * 64,
        as_of=datetime(2026, 9, 7, tzinfo=UTC),
        tickers=tuple(sorted(identities)),
        cik_by_ticker=identities,
        classified_rows=40,
        classification_checksum="b" * 64,
    )


def test_fdic_reporting_banks_are_not_sent_to_sec_companyfacts() -> None:
    plan = partition_bank_reporting_sources(cohort(JPM=19617, FRC=1132979, SBNY=1288784))

    assert plan.sec_cik_by_ticker == {"JPM": 19617}
    assert {item.ticker: item.fdic_cert for item in plan.fdic_references} == {
        "FRC": 59017,
        "SBNY": 57053,
    }
    assert all(item.source_url.startswith("https://www.fdic.gov/") for item in plan.fdic_references)
    assert next(item for item in plan.fdic_references if item.ticker == "SBNY").city == "New York"


@pytest.mark.parametrize("ticker,cik", [("FRC", 999), ("SBNY", 58264)])
def test_fdic_identity_is_not_inferred_from_a_reused_name_or_ticker(ticker: str, cik: int) -> None:
    with pytest.raises(ValueError, match="bank reporting identity"):
        partition_bank_reporting_sources(cohort(**{ticker: cik}))

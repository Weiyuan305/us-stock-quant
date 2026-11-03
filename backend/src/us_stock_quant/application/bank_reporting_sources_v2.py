"""Route historically proven bank issuers to the correct original reporter.

The FDIC certificates here identify the *failed* New York Signature Bank and
First Republic Bank.  Name-only matching is unsafe: an unrelated Illinois
Signature Bank has FDIC certificate 58264.  This route is a source requirement,
not permission to use FDIC data or to qualify a factor.
"""

from __future__ import annotations

from dataclasses import dataclass

from us_stock_quant.application.historical_bank_cohort_v2 import HistoricalBankCohortPlan

_FAILED_BANK_LIST = "https://www.fdic.gov/bank-failures/failed-bank-list"


@dataclass(frozen=True, slots=True)
class FDICBankReference:
    ticker: str
    cik: int
    fdic_cert: int
    city: str
    state: str
    source_url: str


# Verify both the exact CIK from the point-in-time Wikimedia cohort and the
# FDIC certificate/location from the official FDIC failed-bank list.
_FDIC_REPORTERS = {
    "FRC": FDICBankReference("FRC", 1132979, 59017, "San Francisco", "CA", _FAILED_BANK_LIST),
    "SBNY": FDICBankReference("SBNY", 1288784, 57053, "New York", "NY", _FAILED_BANK_LIST),
}


@dataclass(frozen=True, slots=True)
class BankReportingSourcePlan:
    sec_cik_by_ticker: dict[str, int]
    fdic_references: tuple[FDICBankReference, ...]


def fdic_reporting_reference(ticker: str) -> FDICBankReference:
    """Return an audited source identity, not a universe-membership assertion."""
    if type(ticker) is not str or ticker not in _FDIC_REPORTERS:
        raise ValueError("bank reporting identity is not registered")
    return _FDIC_REPORTERS[ticker]


def partition_bank_reporting_sources(cohort: HistoricalBankCohortPlan) -> BankReportingSourcePlan:
    if not isinstance(cohort, HistoricalBankCohortPlan):
        raise ValueError("historical bank cohort is invalid")
    sec: dict[str, int] = {}
    fdic: list[FDICBankReference] = []
    for ticker, cik in sorted(cohort.cik_by_ticker.items()):
        reference = _FDIC_REPORTERS.get(ticker)
        if reference is None:
            sec[ticker] = cik
        elif cik != reference.cik:
            raise ValueError("bank reporting identity does not match the official source")
        else:
            fdic.append(reference)
    return BankReportingSourcePlan(sec, tuple(fdic))


__all__ = [
    "BankReportingSourcePlan",
    "FDICBankReference",
    "fdic_reporting_reference",
    "partition_bank_reporting_sources",
]

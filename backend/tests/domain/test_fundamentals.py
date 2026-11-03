from datetime import UTC, date, datetime

import pytest

from us_stock_quant.domain.fundamentals import (
    FinancialFact,
    compute_company_fundamentals,
    quarterly_values,
)

DECISION = datetime(2026, 3, 1, tzinfo=UTC)


def fact(
    tag: str,
    value: float,
    end: str,
    filed: str,
    frame: str,
    *,
    start: str | None = None,
) -> FinancialFact:
    quarter_starts = {"Q1": "01-01", "Q2": "04-01", "Q3": "07-01", "Q4": "10-01"}
    period = frame[-2:] if "Q" in frame else "FY"
    resolved_start = start or f"{end[:4]}-{quarter_starts.get(period, '01-01')}"
    return FinancialFact(
        ticker="AAPL",
        cik=320193,
        taxonomy="us-gaap",
        tag=tag,
        value=value,
        unit="USD",
        start=date.fromisoformat(resolved_start),
        end=date.fromisoformat(end),
        fiscal_year=int(end[:4]),
        fiscal_period=period,
        form="10-Q" if "Q" in frame else "10-K",
        filing_date=date.fromisoformat(filed),
        accepted_at=datetime.fromisoformat(filed).replace(tzinfo=UTC),
        available_at=datetime.fromisoformat(filed).replace(tzinfo=UTC),
        accession="test",
        frame=frame,
    )


def test_quarterly_resolver_derives_q4_and_excludes_late_filing() -> None:
    facts = [
        fact("NetIncomeLoss", 10, "2025-03-31", "2025-05-01", "CY2025Q1"),
        fact("NetIncomeLoss", 11, "2025-06-30", "2025-08-01", "CY2025Q2"),
        fact("NetIncomeLoss", 12, "2025-09-30", "2025-11-01", "CY2025Q3"),
        fact("NetIncomeLoss", 50, "2025-12-31", "2026-02-01", "CY2025"),
        fact("NetIncomeLoss", 99, "2026-03-31", "2026-05-10", "CY2026Q1"),
    ]

    assert quarterly_values(facts, decision_time=DECISION) == [10, 11, 12, 17]


def test_fact_is_not_usable_before_available_at() -> None:
    future = fact("NetIncomeLoss", 10, "2025-03-31", "2026-04-30", "CY2025Q1")

    result = compute_company_fundamentals(
        [future],
        decision_time=datetime(2026, 4, 29, 23, 59, tzinfo=UTC),
        price=100.0,
    )

    assert result.factor_coverage == 0.0


def test_company_fundamentals_leave_unsupported_debt_missing() -> None:
    facts = [
        fact("NetIncomeLoss", value, end, filed, frame)
        for value, end, filed, frame in [
            (10, "2025-03-31", "2025-05-01", "CY2025Q1"),
            (11, "2025-06-30", "2025-08-01", "CY2025Q2"),
            (12, "2025-09-30", "2025-11-01", "CY2025Q3"),
            (50, "2025-12-31", "2026-02-01", "CY2025"),
        ]
    ]
    facts.append(fact("StockholdersEquity", 100, "2025-12-31", "2026-02-01", "CY2025"))
    facts.append(
        fact(
            "EntityCommonStockSharesOutstanding",
            10,
            "2025-12-31",
            "2026-02-01",
            "CY2025",
        )
    )

    result = compute_company_fundamentals(facts, decision_time=DECISION, price=20)

    assert result.return_on_equity == 0.5
    assert result.earnings_yield == 0.25
    assert result.debt_to_equity is None
    assert result.available_at <= DECISION


@pytest.mark.parametrize("legacy", [False, True])
def test_current_debt_ratio_includes_both_maturity_buckets(legacy: bool) -> None:
    current = "LongTermDebtAndCapitalLeaseObligationsCurrent" if legacy else "LongTermDebtCurrent"
    noncurrent = "LongTermDebtAndCapitalLeaseObligations" if legacy else "LongTermDebtNoncurrent"
    facts = [
        fact(tag, value, "2025-12-31", "2026-02-01", "CY2025")
        for tag, value in [("StockholdersEquity", 100), (current, 10), (noncurrent, 40)]
    ]
    result = compute_company_fundamentals(facts, decision_time=DECISION, price=20)
    assert result.debt_to_equity == 0.5


def test_current_debt_ratio_does_not_present_one_bucket_as_total_debt() -> None:
    facts = [
        fact(tag, value, "2025-12-31", "2026-02-01", "CY2025")
        for tag, value in [("StockholdersEquity", 100), ("LongTermDebtCurrent", 10)]
    ]
    result = compute_company_fundamentals(facts, decision_time=DECISION, price=20)
    assert result.debt_to_equity is None


def test_current_fundamentals_use_legacy_total_revenue() -> None:
    facts = [
        fact(tag, value, end, filed, frame)
        for tag, multiplier in [("NetIncomeLoss", 1), ("SalesRevenueNet", 10)]
        for value, end, filed, frame in [
            (10 * multiplier, "2025-03-31", "2025-05-01", "CY2025Q1"),
            (11 * multiplier, "2025-06-30", "2025-08-01", "CY2025Q2"),
            (12 * multiplier, "2025-09-30", "2025-11-01", "CY2025Q3"),
            (50 * multiplier, "2025-12-31", "2026-02-01", "CY2025"),
        ]
    ]
    result = compute_company_fundamentals(facts, decision_time=DECISION, price=20)
    assert result.net_margin == 0.1

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime


@dataclass(frozen=True, slots=True)
class FinancialFact:
    ticker: str
    cik: int
    taxonomy: str
    tag: str
    value: float
    unit: str
    start: date | None
    end: date
    fiscal_year: int
    fiscal_period: str
    form: str
    filing_date: date
    accepted_at: datetime | None
    available_at: datetime
    accession: str
    frame: str | None


@dataclass(frozen=True, slots=True)
class CompanyFundamentals:
    ticker: str
    observed_at: datetime
    available_at: datetime
    return_on_equity: float | None
    net_margin: float | None
    free_cash_flow_margin: float | None
    debt_to_equity: float | None
    earnings_yield: float | None
    free_cash_flow_yield: float | None
    factor_coverage: float
    provider: str = "sec-edgar"


ALLOWED_FORMS = {"10-Q", "10-K", "20-F", "40-F"}


def _available(facts: Iterable[FinancialFact], decision_time: datetime) -> list[FinancialFact]:
    return [
        item for item in facts if item.form in ALLOWED_FORMS and item.available_at <= decision_time
    ]


def quarterly_values(facts: Iterable[FinancialFact], *, decision_time: datetime) -> list[float]:
    available = _available(facts, decision_time)
    deduplicated: dict[tuple[int, str], FinancialFact] = {}
    annual: dict[int, FinancialFact] = {}
    for item in available:
        frame = item.frame or ""
        if frame.endswith(("Q1", "Q2", "Q3", "Q4")):
            key = (item.fiscal_year, frame[-2:])
            if key not in deduplicated or item.available_at > deduplicated[key].available_at:
                deduplicated[key] = item
        elif item.fiscal_period == "FY" or (frame.startswith("CY") and "Q" not in frame):
            if (
                item.fiscal_year not in annual
                or item.available_at > annual[item.fiscal_year].available_at
            ):
                annual[item.fiscal_year] = item
    for year, annual_fact in annual.items():
        first_three = [deduplicated.get((year, f"Q{quarter}")) for quarter in range(1, 4)]
        if all(first_three) and (year, "Q4") not in deduplicated:
            q4_value = annual_fact.value - sum(item.value for item in first_three if item)
            deduplicated[(year, "Q4")] = replace(
                annual_fact,
                value=q4_value,
                fiscal_period="Q4",
                frame=f"CY{year}Q4",
            )
    ordered = [item.value for _, item in sorted(deduplicated.items())]
    return ordered[-4:] if len(ordered) >= 4 else []


def _facts_for_tags(facts: list[FinancialFact], tags: tuple[str, ...]) -> list[FinancialFact]:
    return [item for item in facts if item.tag in tags]


def _latest_value(facts: list[FinancialFact], tags: tuple[str, ...]) -> float | None:
    choices = _facts_for_tags(facts, tags)
    if not choices:
        return None
    return max(choices, key=lambda item: (item.end, item.available_at)).value


def _ttm(facts: list[FinancialFact], tags: tuple[str, ...], decision: datetime) -> float | None:
    values = quarterly_values(_facts_for_tags(facts, tags), decision_time=decision)
    return sum(values) if values else None


def _divide(numerator: float | None, denominator: float | None) -> float | None:
    if numerator is None or denominator in (None, 0):
        return None
    return numerator / denominator


def compute_company_fundamentals(
    facts: Iterable[FinancialFact], *, decision_time: datetime, price: float
) -> CompanyFundamentals:
    usable = _available(facts, decision_time)
    ticker = usable[0].ticker if usable else ""
    net_income = _ttm(usable, ("NetIncomeLoss", "ProfitLoss"), decision_time)
    revenue = _ttm(
        usable,
        ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet"),
        decision_time,
    )
    operating_cash = _ttm(usable, ("NetCashProvidedByUsedInOperatingActivities",), decision_time)
    capex = _ttm(usable, ("PaymentsToAcquirePropertyPlantAndEquipment",), decision_time)
    free_cash_flow = (
        operating_cash - capex if operating_cash is not None and capex is not None else None
    )
    equity = _latest_value(
        usable,
        (
            "StockholdersEquity",
            "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
        ),
    )
    debt_current = _latest_value(
        usable,
        (
            "LongTermDebtAndFinanceLeaseObligationsCurrent",
            "LongTermDebtAndCapitalLeaseObligationsCurrent",
            "LongTermDebtCurrent",
        ),
    )
    debt_noncurrent = _latest_value(
        usable,
        (
            "LongTermDebtAndFinanceLeaseObligationsNoncurrent",
            "LongTermDebtAndCapitalLeaseObligations",
            "LongTermDebtNoncurrent",
        ),
    )
    debt = (
        debt_current + debt_noncurrent
        if debt_current is not None and debt_noncurrent is not None
        else None
    )
    shares = _latest_value(
        usable, ("EntityCommonStockSharesOutstanding", "CommonStockSharesOutstanding")
    )
    market_cap = price * shares if shares is not None else None
    ratios = (
        _divide(net_income, equity),
        _divide(net_income, revenue),
        _divide(free_cash_flow, revenue),
        _divide(debt, equity),
        _divide(net_income, market_cap),
        _divide(free_cash_flow, market_cap),
    )
    available_at = max(
        (item.available_at for item in usable), default=datetime.min.replace(tzinfo=UTC)
    )
    return CompanyFundamentals(
        ticker=ticker,
        observed_at=decision_time,
        available_at=available_at,
        return_on_equity=ratios[0],
        net_margin=ratios[1],
        free_cash_flow_margin=ratios[2],
        debt_to_equity=ratios[3],
        earnings_yield=ratios[4],
        free_cash_flow_yield=ratios[5],
        factor_coverage=sum(value is not None for value in ratios) / len(ratios),
    )

"""Exact Companyfacts-to-original-filing reconciliation for financial v2."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation

import pandas as pd

from us_stock_quant.infrastructure.sec_filing_shares_v2 import CollectedFilingShares
from us_stock_quant.infrastructure.sec_original_financial_v2 import parse_original_financial_facts

_TAGS = frozenset(
    {
        "Assets",
        "StockholdersEquity",
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
        "NetIncomeLoss",
        "ProfitLoss",
    }
)
_REQUIRED = frozenset(
    {
        "cik",
        "accession",
        "tag",
        "unit",
        "period_start",
        "period_end",
        "value",
        "available_at",
        "accepted_at",
    }
)


@dataclass(frozen=True, slots=True)
class FinancialFactAudit:
    facts: pd.DataFrame
    candidate_count: int
    matched_count: int
    blocked_count: int
    blocked_reasons: dict[str, int]


def _date(value: object) -> date | None:
    if value is None or pd.isna(value):
        return None
    if isinstance(value, date):
        return value.date() if isinstance(value, pd.Timestamp) else value
    return date.fromisoformat(str(value))


def audit_financial_fact_frame(
    facts: pd.DataFrame,
    filings: Sequence[CollectedFilingShares],
) -> FinancialFactAudit:
    """Admit a row only if the same issuer filing states the same exact USD value.

    The caller supplies ``SecFilingSharesArchive.verify`` results.  The audit
    rechecks the raw XML hash and its narrow monetary projection, then replaces
    Companyfacts' possibly delayed availability with original SEC acceptance.
    """

    if not isinstance(facts, pd.DataFrame) or not _REQUIRED <= set(facts.columns):
        raise ValueError("SEC financial audit facts schema is incomplete")
    if not isinstance(filings, Sequence) or any(
        not isinstance(filing, CollectedFilingShares) for filing in filings
    ):
        raise ValueError("SEC financial audit filings are invalid")
    original: dict[tuple[int, str], tuple[CollectedFilingShares, set[tuple[object, ...]]]] = {}
    for filing in filings:
        key = (filing.evidence.cik, filing.evidence.accession)
        if key in original:
            raise ValueError("duplicate original SEC filing identity")
        parsed = parse_original_financial_facts(filing)
        original[key] = (
            filing,
            {
                (item.tag, item.unit, item.period_start, item.period_end, item.value)
                for item in parsed
            },
        )
    candidates = facts.loc[facts["tag"].isin(_TAGS)].reset_index(drop=True).copy()
    selected: list[int] = []
    reasons: Counter[str] = Counter()
    accepted_by_index: dict[int, object] = {}
    for index, row in candidates.iterrows():
        try:
            key = (int(row["cik"]), str(row["accession"]))
        except (TypeError, ValueError):
            reasons["invalid_fact_identity"] += 1
            continue
        archived = original.get(key)
        if archived is None:
            reasons["original_filing_missing"] += 1
            continue
        filing, original_values = archived
        if str(row["form"]) != filing.form:
            reasons["original_filing_metadata_mismatch"] += 1
            continue
        try:
            amount = Decimal(str(row["value"]))
            identity = (
                str(row["tag"]),
                str(row["unit"]),
                _date(row["period_start"]),
                _date(row["period_end"]),
                amount,
            )
        except (InvalidOperation, TypeError, ValueError):
            reasons["invalid_companyfact"] += 1
            continue
        if not amount.is_finite() or identity not in original_values:
            reasons["original_fact_missing_or_mismatched"] += 1
            continue
        selected.append(index)
        accepted_by_index[index] = filing.evidence.accepted_at
    matched = candidates.loc[selected].copy()
    if not matched.empty:
        matched["accepted_at"] = [accepted_by_index[index] for index in selected]
        matched["available_at"] = matched["accepted_at"]
    return FinancialFactAudit(
        facts=matched,
        candidate_count=len(candidates),
        matched_count=len(matched),
        blocked_count=sum(reasons.values()),
        blocked_reasons=dict(sorted(reasons.items())),
    )

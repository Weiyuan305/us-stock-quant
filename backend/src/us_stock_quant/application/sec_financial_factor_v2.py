"""Versioned financial-issuer diagnostics from point-in-time SEC evidence.

This is deliberately separate from the frozen v1 ten-factor materializer.
It never reinterprets financial-firm deposits/debt as ordinary leverage or
operating-cash less capex as distributable free cash flow.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import timedelta

import numpy as np
import pandas as pd

from us_stock_quant.application.sec_factor_research import (
    _ambiguous_issuer_valuation_keys,
    _flow_value,
    _instant_value,
    _point_in_time_identity_groups,
    _validate_inputs,
)
from us_stock_quant.infrastructure.sec_filing_shares_v2 import (
    FilingSharesEvidence,
    resolve_filing_share_count,
)

SEC_FINANCIAL_V2_COLUMNS = (
    "sec_financial_roe_v2",
    "sec_financial_equity_assets_v2",
    "sec_financial_book_yield_v2",
)

_FINANCIAL_SECTORS = frozenset({"Financials", "Financial Services"})
_NET_INCOME = ("NetIncomeLoss", "ProfitLoss")
_EQUITY = (
    "StockholdersEquity",
    "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
)


def _ratio(numerator: float | None, denominator: float | None) -> float | None:
    if numerator is None or denominator is None or denominator <= 0:
        return None
    return numerator / denominator


def materialize_sec_financial_v2(
    features: pd.DataFrame,
    facts: pd.DataFrame,
    original_filings: Sequence[FilingSharesEvidence],
) -> pd.DataFrame:
    """Compute sector-scoped values, never a cross-sector promoted factor.

    Values here are inputs for a future pre-registered financial-only Judge
    universe. They do not become daily strategy factors just by existing.
    """

    if "sector" not in features or "cik" not in features or "cik" not in facts:
        raise ValueError("financial v2 requires point-in-time sector and CIK authority")
    if features["sector"].isna().any() or features["sector"].astype(str).str.strip().eq("").any():
        raise ValueError("financial v2 sector authority is incomplete")
    result, source = _validate_inputs(features, facts)
    if not isinstance(original_filings, Sequence) or any(
        not isinstance(filing, FilingSharesEvidence) for filing in original_filings
    ):
        raise ValueError("financial v2 original filing evidence is invalid")
    filing_by_cik: dict[int, list[FilingSharesEvidence]] = {}
    for filing in original_filings:
        filing_by_cik.setdefault(filing.cik, []).append(filing)
    for values in filing_by_cik.values():
        values.sort(key=lambda filing: (filing.accepted_at, filing.accession))
    source = source.loc[source["tag"].isin({*_NET_INCOME, *_EQUITY, "Assets"})].copy()
    facts_by_identity, decision_groups = _point_in_time_identity_groups(result, source)
    sectors = result.set_index(["session", "ticker"])["sector"]
    ambiguous_valuation = _ambiguous_issuer_valuation_keys(result)
    rows: list[dict[str, object]] = []
    for raw_identity, decisions in decision_groups:
        ticker, raw_cik = raw_identity
        cik = None if pd.isna(raw_cik) else int(raw_cik)
        ticker_source = facts_by_identity.get((str(ticker), cik), source.iloc[:0])
        for decision in decisions.itertuples(index=False):
            item: dict[str, object] = {"session": decision.session, "ticker": decision.ticker}
            sector = sectors.loc[(decision.session, decision.ticker)]
            if sector not in _FINANCIAL_SECTORS or cik is None:
                for column in SEC_FINANCIAL_V2_COLUMNS:
                    item[column] = np.nan
                    item[f"{column}_block_reason"] = (
                        "not_financial_sector" if cik is not None else "missing_cik"
                    )
                rows.append(item)
                continue
            visible = ticker_source.loc[ticker_source["available_at"].le(decision.decision_at)]
            earnings = _flow_value(visible, _NET_INCOME)
            equity = _instant_value(visible, _EQUITY, unit="USD")
            assets = _instant_value(visible, ("Assets",), unit="USD")
            opening_equity = None
            if earnings is not None:
                opening_equity = _instant_value(
                    visible.loc[
                        visible["period_end"].le(earnings.period_end - timedelta(days=335))
                    ],
                    _EQUITY,
                    unit="USD",
                )
                if (
                    opening_equity is not None
                    and earnings.period_end - opening_equity.period_end > timedelta(days=395)
                ):
                    opening_equity = None
            matching_filings = [
                filing
                for filing in filing_by_cik.get(cik, ())
                if filing.accepted_at <= decision.decision_at
            ]
            filing = matching_filings[-1] if matching_filings else None
            shares = (
                resolve_filing_share_count(filing, decision_at=decision.decision_at)
                if filing is not None
                else None
            )
            stale_shares = (
                shares is not None
                and decision.decision_at.date() - shares.period_end > timedelta(days=180)
            )
            multiple_traded_classes = (decision.session, cik) in ambiguous_valuation
            market_cap = (
                None
                if shares is None or stale_shares or multiple_traded_classes
                else shares.shares * float(decision.close)
            )
            values = {
                "sec_financial_roe_v2": (
                    _ratio(
                        (
                            earnings.value
                            if earnings is not None
                            and equity is not None
                            and equity.period_end == earnings.period_end
                            else None
                        ),
                        (
                            (equity.value + opening_equity.value) / 2
                            if equity is not None and opening_equity is not None
                            else None
                        ),
                    ),
                    (earnings, equity, opening_equity),
                    (
                        "missing_earnings_or_equity"
                        if earnings is None or equity is None
                        else "misaligned_equity_period"
                        if equity.period_end != earnings.period_end
                        else "missing_opening_equity"
                    ),
                ),
                "sec_financial_equity_assets_v2": (
                    _ratio(
                        (
                            equity.value
                            if equity is not None
                            and assets is not None
                            and equity.period_end == assets.period_end
                            else None
                        ),
                        None if assets is None else assets.value,
                    ),
                    (equity, assets),
                    (
                        "missing_equity_or_assets"
                        if equity is None or assets is None
                        else "misaligned_equity_assets_period"
                    ),
                ),
                "sec_financial_book_yield_v2": (
                    _ratio(None if equity is None else equity.value, market_cap),
                    (equity,),
                    (
                        "multiple_traded_classes"
                        if multiple_traded_classes
                        else "missing_original_filing"
                        if filing is None
                        else "multiclass_price_unproven"
                        if len({fact.class_member for fact in filing.facts if fact.class_member})
                        > 1
                        else "stale_original_filing_shares"
                        if stale_shares
                        else "missing_equity_or_safe_shares"
                    ),
                ),
            }
            for column, (value, inputs, missing_reason) in values.items():
                present = [observed for observed in inputs if observed is not None]
                lineage = {accession for observed in present for accession in observed.accessions}
                if column == "sec_financial_book_yield_v2" and shares is not None:
                    lineage.add(shares.accession)
                available = [observed.available_at for observed in present]
                periods = [observed.period_end for observed in present]
                if column == "sec_financial_book_yield_v2" and shares is not None:
                    available.append(shares.available_at)
                    periods.append(shares.period_end)
                item[column] = np.nan if value is None else value
                item[f"{column}_available_at"] = max(available) if available else None
                item[f"{column}_period_end"] = max(periods) if periods else None
                item[f"{column}_unit"] = "ratio"
                item[f"{column}_accession"] = json.dumps(sorted(lineage), separators=(",", ":"))
                item[f"{column}_evidence"] = item[f"{column}_accession"]
                item[f"{column}_block_reason"] = None if value is not None else missing_reason
            rows.append(item)
    return result.merge(
        pd.DataFrame(rows),
        on=["session", "ticker"],
        how="left",
        validate="one_to_one",
    )


__all__ = ["SEC_FINANCIAL_V2_COLUMNS", "materialize_sec_financial_v2"]

"""Reject historical bars whose issuer identity is not proved.

A delisted ticker can later reappear for a different company.  Membership CIK
must not be copied onto a same-symbol price row that lacks its own CIK.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC

import numpy as np
import pandas as pd

from us_stock_quant.application.historical_bank_cohort_v2 import HistoricalBankCohortPlan

_REQUIRED = frozenset({"session", "ticker", "cik", "sector", "close", "available_at"})
_GAP_COLUMNS = ("session", "ticker", "reason")


def _positive_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, np.integer, np.floating)):
        return None
    numeric = float(value)
    return numeric if math.isfinite(numeric) and numeric > 0 else None


@dataclass(frozen=True, slots=True)
class BankPriceIdentityAudit:
    verified: pd.DataFrame
    gaps: pd.DataFrame


def audit_bank_price_identity(
    cohort: HistoricalBankCohortPlan, bars: pd.DataFrame
) -> BankPriceIdentityAudit:
    if not isinstance(cohort, HistoricalBankCohortPlan) or not isinstance(bars, pd.DataFrame):
        raise ValueError("bank price identity inputs are invalid")
    if not _REQUIRED <= set(bars):
        raise ValueError("bank price identity bar schema is incomplete")
    selected = bars.loc[bars["ticker"].isin(cohort.tickers)].copy().reset_index(drop=True)
    if selected.duplicated(["session", "ticker"]).any():
        raise ValueError("bank price identity has duplicate symbol/session bars")
    selected["session"] = pd.to_datetime(selected["session"], errors="raise").dt.date
    selected["available_at"] = pd.to_datetime(selected["available_at"], utc=True, errors="raise")
    verified_indices: list[int] = []
    gaps: list[dict[str, object]] = []
    as_of = cohort.as_of.astimezone(UTC)
    for index, row in selected.iterrows():
        ticker = str(row["ticker"])
        session = row["session"]
        raw_cik = row["cik"]
        close = row["close"]
        numeric_cik = _positive_number(raw_cik)
        if pd.isna(session) or session > as_of.date():
            reason = "future_or_invalid_session"
        elif pd.isna(row["available_at"]) or row["available_at"] > as_of:
            reason = "bar_not_available_at_snapshot"
        elif pd.isna(raw_cik):
            reason = "cik_missing"
        elif numeric_cik is None or not numeric_cik.is_integer():
            reason = "cik_invalid"
        elif int(numeric_cik) != cohort.cik_by_ticker[ticker]:
            reason = "cik_mismatch"
        elif row["sector"] != "Financials":
            reason = "sector_mismatch"
        elif _positive_number(close) is None:
            reason = "invalid_price"
        else:
            verified_indices.append(index)
            continue
        gaps.append({"session": session.isoformat(), "ticker": ticker, "reason": reason})
    verified = selected.loc[verified_indices].copy()
    verified["session"] = verified["session"].astype(str)
    return BankPriceIdentityAudit(
        verified.reset_index(drop=True),
        pd.DataFrame(gaps, columns=_GAP_COLUMNS),
    )


__all__ = ["BankPriceIdentityAudit", "audit_bank_price_identity"]

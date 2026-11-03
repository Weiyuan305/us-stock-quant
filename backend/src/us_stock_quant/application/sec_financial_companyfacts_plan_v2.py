"""Frozen-snapshot plan for an explicitly selected financial issuer cohort.

This only pins CIKs and close prices for SEC evidence acquisition. Financials
sector membership alone does not prove bank-subindustry comparability or make
any collected fact a qualified strategy factor.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime

import pandas as pd


@dataclass(frozen=True, slots=True)
class BankCompanyfactsPlan:
    snapshot_id: str
    snapshot_checksum: str
    tickers: tuple[str, ...]
    decision_at: datetime
    cik_by_ticker: dict[str, int]
    latest_prices: dict[str, float]


def plan_bank_companyfacts(
    bars: pd.DataFrame,
    *,
    snapshot_id: str,
    snapshot_checksum: str,
    tickers: tuple[str, ...],
    decision_at: datetime,
) -> BankCompanyfactsPlan:
    if (
        type(snapshot_id) is not str
        or re.fullmatch(r"live-[A-Za-z0-9-]{8,100}", snapshot_id) is None
        or type(snapshot_checksum) is not str
        or re.fullmatch(r"[0-9a-f]{64}", snapshot_checksum) is None
        or not isinstance(bars, pd.DataFrame)
        or not {"session", "ticker", "sector", "cik", "close", "available_at"} <= set(bars)
        or type(tickers) is not tuple
        or not tickers
        or len(set(tickers)) != len(tickers)
        or any(
            type(ticker) is not str or re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,12}", ticker) is None
            for ticker in tickers
        )
        or type(decision_at) is not datetime
        or decision_at.tzinfo is None
        or decision_at.utcoffset() is None
    ):
        raise ValueError("financial Companyfacts snapshot plan is invalid")
    as_of = decision_at.astimezone(UTC)
    selected = bars.loc[
        bars["ticker"].isin(tickers)
        & pd.to_datetime(bars["session"], errors="raise").dt.date.eq(as_of.date())
    ].copy()
    if len(selected) != len(tickers) or set(selected["ticker"]) != set(tickers):
        raise ValueError("financial Companyfacts snapshot coverage is incomplete")
    if not selected["sector"].eq("Financials").all():
        raise ValueError("financial Companyfacts cohort contains a non-financial issuer")
    observed = pd.to_datetime(selected["available_at"], utc=True, errors="raise")
    if observed.isna().any() or observed.gt(as_of).any():
        raise ValueError("financial Companyfacts bar is not point-in-time visible")
    ciks: dict[str, int] = {}
    prices: dict[str, float] = {}
    for row in selected.itertuples(index=False):
        cik = row.cik
        price = row.close
        if (
            isinstance(cik, bool)
            or not isinstance(cik, (int, float))
            or not math.isfinite(float(cik))
            or int(cik) <= 0
            or float(cik) != int(cik)
            or isinstance(price, bool)
            or not isinstance(price, (int, float))
            or not math.isfinite(float(price))
            or float(price) <= 0
        ):
            raise ValueError("financial Companyfacts CIK or price is invalid")
        ciks[str(row.ticker)] = int(cik)
        prices[str(row.ticker)] = float(price)
    return BankCompanyfactsPlan(
        snapshot_id,
        snapshot_checksum,
        tuple(sorted(tickers)),
        as_of,
        ciks,
        prices,
    )


__all__ = ["BankCompanyfactsPlan", "plan_bank_companyfacts"]

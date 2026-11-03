"""Freeze a point-in-time deposit-bank issuer cohort for SEC evidence acquisition.

This is not a factor, strategy, or current-price selection. Delisted issuers
remain eligible when the historical revision and CIK prove their membership.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime

import pandas as pd

_BANK_LABELS = frozenset({"Banks", "Diversified Banks", "Regional Banks"})
_REQUIRED = frozenset(
    {
        "effective_date",
        "ticker",
        "source_ticker",
        "sector",
        "cik",
        "subindustry",
        "revision_id",
        "revision_timestamp",
        "raw_sha256",
    }
)
_TICKER = re.compile(r"[A-Z][A-Z0-9.\-]{0,12}\Z")
_HASH = re.compile(r"[0-9a-f]{64}\Z")


@dataclass(frozen=True, slots=True)
class HistoricalBankCohortPlan:
    snapshot_id: str
    snapshot_checksum: str
    as_of: datetime
    tickers: tuple[str, ...]
    cik_by_ticker: dict[str, int]
    classified_rows: int
    classification_checksum: str


def plan_historical_bank_cohort(
    matched: pd.DataFrame,
    *,
    snapshot_id: str,
    snapshot_checksum: str,
    as_of: datetime,
) -> HistoricalBankCohortPlan:
    if (
        not isinstance(matched, pd.DataFrame)
        or not _REQUIRED <= set(matched)
        or type(snapshot_id) is not str
        or re.fullmatch(r"live-[A-Za-z0-9-]{8,100}", snapshot_id) is None
        or type(snapshot_checksum) is not str
        or _HASH.fullmatch(snapshot_checksum) is None
        or type(as_of) is not datetime
        or as_of.tzinfo is None
        or as_of.utcoffset() is None
    ):
        raise ValueError("historical bank cohort source is invalid")
    selected = matched.loc[matched["subindustry"].isin(_BANK_LABELS)].copy()
    if selected.empty:
        raise ValueError("historical bank cohort has no proven members")
    selected["effective_date"] = pd.to_datetime(selected["effective_date"], errors="raise").dt.date
    selected["revision_timestamp"] = pd.to_datetime(
        selected["revision_timestamp"], utc=True, errors="raise"
    )
    as_of = as_of.astimezone(UTC)
    if (
        selected["effective_date"].isna().any()
        or selected["effective_date"].gt(as_of.date()).any()
        or selected["revision_timestamp"].isna().any()
        or selected["revision_timestamp"].gt(as_of).any()
        or not selected["sector"].eq("Financials").all()
        or selected.duplicated(["effective_date", "ticker"]).any()
    ):
        raise ValueError("historical bank cohort point-in-time classification is invalid")
    ciks: dict[str, int] = {}
    identities: list[dict[str, object]] = []
    for row in selected.itertuples(index=False):
        if (
            type(row.ticker) is not str
            or _TICKER.fullmatch(row.ticker) is None
            or type(row.source_ticker) is not str
            or _TICKER.fullmatch(row.source_ticker) is None
            or isinstance(row.cik, bool)
            or pd.isna(row.cik)
            or int(row.cik) <= 0
            or float(row.cik) != int(row.cik)
            or isinstance(row.revision_id, bool)
            or int(row.revision_id) <= 0
            or float(row.revision_id) != int(row.revision_id)
            or type(row.raw_sha256) is not str
            or _HASH.fullmatch(row.raw_sha256) is None
        ):
            raise ValueError("historical bank cohort identity is invalid")
        cik = int(row.cik)
        if row.ticker in ciks and ciks[row.ticker] != cik:
            raise ValueError("historical bank cohort identity changed within a ticker")
        ciks[row.ticker] = cik
        identities.append(
            {
                "effective_date": row.effective_date.isoformat(),
                "ticker": row.ticker,
                "source_ticker": row.source_ticker,
                "cik": cik,
                "subindustry": row.subindustry,
                "revision_id": int(row.revision_id),
                "revision_timestamp": row.revision_timestamp.isoformat(),
                "raw_sha256": row.raw_sha256,
            }
        )
    if len(set(ciks.values())) != len(ciks):
        raise ValueError("historical bank cohort contains multiple symbols for one CIK")
    payload = json.dumps(
        sorted(identities, key=lambda item: (item["effective_date"], item["ticker"])),
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    return HistoricalBankCohortPlan(
        snapshot_id,
        snapshot_checksum,
        as_of,
        tuple(sorted(ciks)),
        dict(sorted(ciks.items())),
        len(selected),
        hashlib.sha256(payload).hexdigest(),
    )


__all__ = ["HistoricalBankCohortPlan", "plan_historical_bank_cohort"]

"""Fail-closed, cache-derived subindustry audit for a frozen exposure panel.

The cache is not a new live-source receipt.  Rows retain exact revision IDs
and raw hashes so a subsequent immutable publication can verify provenance.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd

from us_stock_quant.infrastructure.provider_errors import ProviderError
from us_stock_quant.infrastructure.wikimedia_sp500_provider import (
    HttpWikimediaRevisionClient,
    WikimediaSp500Provider,
)
from us_stock_quant.infrastructure.wikimedia_subindustry_v2 import parse_component_subindustries

_TITLE = "List of S&P 500 companies"
_TITLE_HASH = hashlib.sha256(_TITLE.encode("utf-8")).hexdigest()[:16]
_MATCHED_COLUMNS = (
    "effective_date",
    "ticker",
    "source_ticker",
    "sector",
    "cik",
    "subindustry",
    "revision_id",
    "revision_timestamp",
    "raw_sha256",
    "attribution",
    "license_url",
)
_GAP_COLUMNS = ("effective_date", "ticker", "reason")


@dataclass(frozen=True, slots=True)
class SubindustryAudit:
    matched: pd.DataFrame
    gaps: pd.DataFrame


def _read_page(path: Path) -> bytes:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 4 * 1024 * 1024:
        raise ValueError("Wikimedia cached revision is missing or invalid")
    return path.read_bytes()


def _revision_for_date(
    effective: date,
    cache_dir: Path,
    as_of: datetime,
) -> tuple[dict[str, object], dict[str, object]]:
    observed_at = WikimediaSp500Provider._anchor_observed_at(effective, as_of)
    anchor_key = observed_at.strftime("%Y%m%dT%H%M%S%f")
    anchor_path = cache_dir / f"anchor-{_TITLE_HASH}-{anchor_key}.json"
    if not anchor_path.is_file() or anchor_path.is_symlink():
        raise ValueError("anchor_cache_missing")
    try:
        anchor = json.loads(_read_page(anchor_path))
        revision_id = int(anchor["revision_id"])
        revision_time = datetime.fromisoformat(anchor["revision_timestamp"])
        if revision_time.tzinfo is None or revision_time.utcoffset() is None:
            raise ValueError("revision timestamp lacks timezone")
        revision_time = revision_time.astimezone(UTC)
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
        raise ValueError("anchor_cache_invalid") from error
    if anchor.get("page_title") != _TITLE or revision_id <= 0:
        raise ValueError("anchor_cache_invalid")
    if revision_time > observed_at:
        raise ValueError("future_revision")
    raw_path = cache_dir / f"{_TITLE_HASH}-{revision_id}.html"
    if not raw_path.is_file() or raw_path.is_symlink():
        raise ValueError("revision_html_missing")
    raw = _read_page(raw_path)
    try:
        exposures = HttpWikimediaRevisionClient._component_exposures(raw)
        subindustries = parse_component_subindustries(raw)
    except (UnicodeDecodeError, ValueError, ProviderError) as error:
        raise ValueError("revision_parse_failed") from error
    tickers_by_cik: defaultdict[int, list[str]] = defaultdict(list)
    for ticker, member in exposures.items():
        if member.cik is not None:
            tickers_by_cik[member.cik].append(ticker)
    return (
        {
            "revision_id": revision_id,
            "revision_timestamp": revision_time,
            "raw_sha256": hashlib.sha256(raw).hexdigest(),
            "attribution": "Wikipedia contributors, List of S&P 500 companies",
            "license_url": "https://creativecommons.org/licenses/by-sa/4.0/",
        },
        {
            "exposures": exposures,
            "subindustries": subindustries,
            "tickers_by_cik": {
                cik: tuple(sorted(tickers)) for cik, tickers in tickers_by_cik.items()
            },
        },
    )


def audit_cached_subindustries(
    exposures: pd.DataFrame,
    cache_dir: Path,
    *,
    as_of: datetime,
) -> SubindustryAudit:
    """Join an in-time revision by exact symbol or unambiguous issuer identity."""

    if not isinstance(exposures, pd.DataFrame) or not {
        "effective_date",
        "ticker",
        "sector",
        "cik",
    } <= set(exposures.columns):
        raise ValueError("Wikimedia exposure schema is incomplete")
    if not isinstance(cache_dir, Path) or not cache_dir.is_dir() or cache_dir.is_symlink():
        raise ValueError("Wikimedia cache directory is invalid")
    if not isinstance(as_of, datetime) or as_of.tzinfo is None:
        raise ValueError("Wikimedia audit cutoff must be timezone-aware")
    as_of = as_of.astimezone(UTC)
    matches: list[dict[str, object]] = []
    gaps: list[dict[str, object]] = []
    revisions: dict[date, tuple[dict[str, object], dict[str, object]] | str] = {}
    snapshot_ciks = Counter(
        (str(row.effective_date), int(row.cik))
        for row in exposures.itertuples(index=False)
        if not pd.isna(row.cik)
    )
    for row in exposures.itertuples(index=False):
        ticker = str(row.ticker)
        try:
            effective = date.fromisoformat(str(row.effective_date))
        except ValueError as error:
            raise ValueError("Wikimedia exposure effective date is invalid") from error
        if effective > as_of.date():
            gaps.append(
                {"effective_date": effective, "ticker": ticker, "reason": "future_exposure"}
            )
            continue
        if effective not in revisions:
            try:
                revisions[effective] = _revision_for_date(effective, cache_dir, as_of)
            except ValueError as error:
                revisions[effective] = str(error)
        result = revisions[effective]
        if isinstance(result, str):
            reason = result
        else:
            lineage, parsed = result
            source_ticker = ticker
            original = parsed["exposures"].get(ticker)  # type: ignore[union-attr]
            if original is None and not pd.isna(row.cik):
                candidates = parsed["tickers_by_cik"].get(int(row.cik), ())  # type: ignore[union-attr]
                if len(candidates) > 1 or snapshot_ciks[(str(effective), int(row.cik))] > 1:
                    reason = "historical_symbol_ambiguous"
                    gaps.append({"effective_date": effective, "ticker": ticker, "reason": reason})
                    continue
                if candidates:
                    source_ticker = candidates[0]
                    original = parsed["exposures"].get(source_ticker)  # type: ignore[union-attr]
            label = parsed["subindustries"].get(source_ticker)  # type: ignore[union-attr]
            if original is None:
                reason = "ticker_missing_from_revision"
            elif original.sector != row.sector:
                reason = "sector_mismatch"
            elif pd.isna(row.cik) or original.cik is None or int(row.cik) != original.cik:
                reason = "cik_mismatch"
            elif not label:
                reason = "subindustry_missing"
            else:
                matches.append(
                    {
                        "effective_date": effective,
                        "ticker": ticker,
                        "source_ticker": source_ticker,
                        "sector": row.sector,
                        "cik": int(row.cik),
                        "subindustry": label,
                        **lineage,
                    }
                )
                continue
        gaps.append({"effective_date": effective, "ticker": ticker, "reason": reason})
    return SubindustryAudit(
        pd.DataFrame(matches, columns=_MATCHED_COLUMNS),
        pd.DataFrame(gaps, columns=_GAP_COLUMNS),
    )

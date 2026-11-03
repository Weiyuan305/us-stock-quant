from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pandas as pd

from us_stock_quant.application.wikimedia_subindustry_evidence_v2 import audit_cached_subindustries
from us_stock_quant.infrastructure.wikimedia_sp500_provider import WikimediaSp500Provider

AS_OF = datetime(2024, 2, 1, 22, tzinfo=UTC)
EFFECTIVE = date(2024, 1, 31)
TITLE = "List of S&P 500 companies"


def cache(
    cache_dir: Path, *, future: bool = False, sector: str = "Financials", cik: int = 19617
) -> None:
    observed = WikimediaSp500Provider._anchor_observed_at(EFFECTIVE, AS_OF)
    title_hash = hashlib.sha256(TITLE.encode()).hexdigest()[:16]
    key = observed.strftime("%Y%m%dT%H%M%S%f")
    revision = {
        "page_title": TITLE,
        "revision_id": 123456,
        "revision_timestamp": (
            observed + timedelta(seconds=1) if future else observed - timedelta(days=1)
        ).isoformat(),
    }
    (cache_dir / f"anchor-{title_hash}-{key}.json").write_text(json.dumps(revision))
    html = (
        "<html><table><tr><th>Symbol</th><th>GICS Sector</th>"
        "<th>GICS Sub-Industry</th><th>CIK</th></tr><tr><td>JPM</td>"
        f"<td>{sector}</td><td>Diversified Banks</td><td>{cik}</td></tr></table></html>"
    )
    (cache_dir / f"{title_hash}-123456.html").write_text(html)


def exposure(**changes: object) -> pd.DataFrame:
    row = {
        "effective_date": EFFECTIVE.isoformat(),
        "ticker": "JPM",
        "sector": "Financials",
        "cik": 19617.0,
    }
    row.update(changes)
    return pd.DataFrame([row])


def test_matching_historical_revision_keeps_source_lineage(tmp_path: Path) -> None:
    cache(tmp_path)
    audit = audit_cached_subindustries(exposure(), tmp_path, as_of=AS_OF)
    assert len(audit.matched) == 1
    assert audit.gaps.empty
    assert audit.matched.iloc[0]["subindustry"] == "Diversified Banks"
    assert audit.matched.iloc[0]["revision_id"] == 123456
    assert len(audit.matched.iloc[0]["raw_sha256"]) == 64


def test_future_missing_and_disagreeing_sources_are_explicit_gaps(tmp_path: Path) -> None:
    audit = audit_cached_subindustries(exposure(), tmp_path, as_of=AS_OF)
    assert audit.gaps.iloc[0]["reason"] == "anchor_cache_missing"
    cache(tmp_path, future=True)
    audit = audit_cached_subindustries(exposure(), tmp_path, as_of=AS_OF)
    assert audit.gaps.iloc[0]["reason"] == "future_revision"
    cache(tmp_path, sector="Industrials")
    audit = audit_cached_subindustries(exposure(), tmp_path, as_of=AS_OF)
    assert audit.gaps.iloc[0]["reason"] == "sector_mismatch"
    cache(tmp_path, cik=99999)
    audit = audit_cached_subindustries(exposure(), tmp_path, as_of=AS_OF)
    assert audit.gaps.iloc[0]["reason"] == "cik_mismatch"


def test_missing_subindustry_is_not_imputed(tmp_path: Path) -> None:
    cache(tmp_path)
    page = next(tmp_path.glob("*.html"))
    page.write_text(page.read_text().replace("Diversified Banks", ""))
    audit = audit_cached_subindustries(exposure(), tmp_path, as_of=AS_OF)
    assert audit.matched.empty
    assert audit.gaps.iloc[0]["reason"] == "subindustry_missing"


def test_naive_revision_time_is_rejected(tmp_path: Path) -> None:
    cache(tmp_path)
    anchor = next(tmp_path.glob("anchor-*.json"))
    payload = json.loads(anchor.read_text())
    payload["revision_timestamp"] = "2024-01-30T20:00:00"
    anchor.write_text(json.dumps(payload))
    audit = audit_cached_subindustries(exposure(), tmp_path, as_of=AS_OF)
    assert audit.gaps.iloc[0]["reason"] == "anchor_cache_invalid"


def test_historical_symbol_matches_only_unique_same_date_cik_and_sector(
    tmp_path: Path,
) -> None:
    cache(tmp_path)
    page = next(tmp_path.glob("*.html"))
    page.write_text(page.read_text().replace("<td>JPM</td>", "<td>OLD</td>"))
    audit = audit_cached_subindustries(exposure(), tmp_path, as_of=AS_OF)
    assert audit.gaps.empty
    assert len(audit.matched) == 1
    assert audit.matched.iloc[0]["ticker"] == "JPM"
    assert audit.matched.iloc[0]["source_ticker"] == "OLD"
    assert audit.matched.iloc[0]["cik"] == 19617


def test_historical_symbol_cannot_collapse_two_share_classes(tmp_path: Path) -> None:
    cache(tmp_path)
    page = next(tmp_path.glob("*.html"))
    page.write_text(page.read_text().replace("<td>JPM</td>", "<td>OLD</td>"))
    two_classes = pd.concat([exposure(), exposure(ticker="JPM.B")], ignore_index=True)
    audit = audit_cached_subindustries(two_classes, tmp_path, as_of=AS_OF)
    assert audit.matched.empty
    assert set(audit.gaps["reason"]) == {"historical_symbol_ambiguous"}


def test_historical_symbol_requires_unique_original_cik_and_matching_sector(
    tmp_path: Path,
) -> None:
    cache(tmp_path)
    page = next(tmp_path.glob("*.html"))
    raw = page.read_text().replace("<td>JPM</td>", "<td>OLD</td>")
    raw = raw.replace(
        "</table>", "<tr><td>OTHER</td><td>Financials</td><td>Banks</td><td>19617</td></tr></table>"
    )
    page.write_text(raw)
    audit = audit_cached_subindustries(exposure(), tmp_path, as_of=AS_OF)
    assert audit.matched.empty
    assert audit.gaps.iloc[0]["reason"] == "historical_symbol_ambiguous"
    page.write_text(
        raw.replace("<td>OTHER</td><td>Financials</td>", "<td>OTHER</td><td>Industrials</td>")
    )
    audit = audit_cached_subindustries(exposure(), tmp_path, as_of=AS_OF)
    assert audit.matched.empty
    assert audit.gaps.iloc[0]["reason"] == "historical_symbol_ambiguous"

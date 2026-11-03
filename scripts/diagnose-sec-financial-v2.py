"""Read-only five-bank SEC v2 diagnostic from pinned, verified evidence.

No factor Judge, backtest, LIVE publication, or trading state is changed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from datetime import date, datetime
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "src"))

from us_stock_quant.application.sec_financial_companyfacts_plan_v2 import (
    plan_bank_companyfacts,
)
from us_stock_quant.application.sec_financial_factor_v2 import (
    SEC_FINANCIAL_V2_COLUMNS,
    materialize_sec_financial_v2,
)
from us_stock_quant.application.sec_original_filing_backfill_v2 import (
    SecOriginalFilingBackfillV2,
    plan_original_filings,
)
from us_stock_quant.application.sec_original_financial_audit_v2 import (
    audit_financial_fact_frame,
)
from us_stock_quant.domain.models import DataMode
from us_stock_quant.infrastructure.sec_evidence_store import (
    SecEvidenceStore,
    _read,
)
from us_stock_quant.infrastructure.sec_filing_shares_v2 import (
    SecFilingSharesArchive,
)
from us_stock_quant.infrastructure.sec_provider import (
    SecFundamentalProvider,
)
from us_stock_quant.infrastructure.snapshot_store import SnapshotStore


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", required=True, type=Path)
    parser.add_argument("--snapshot-id", required=True)
    parser.add_argument("--tickers", required=True)
    parser.add_argument("--decision-at", required=True, type=datetime.fromisoformat)
    parser.add_argument(
        "--companyfacts", required=True, help="sec-evidence content hash"
    )
    parser.add_argument(
        "--filings", required=True, help="sec-filing-backfills-v2 relative path"
    )
    parser.add_argument("--start", required=True, type=date.fromisoformat)
    args = parser.parse_args()

    runtime = args.runtime.resolve(strict=True)
    snapshot_store = SnapshotStore(runtime / "snapshots")
    manifest = snapshot_store.manifest_for(DataMode.LIVE, args.snapshot_id)
    bars = snapshot_store.read_frame(manifest, "bars")
    selected = tuple(args.tickers.split(","))
    companyfacts_plan = plan_bank_companyfacts(
        bars,
        snapshot_id=args.snapshot_id,
        snapshot_checksum=manifest["checksum"],
        tickers=selected,
        decision_at=args.decision_at,
    )
    source_facts = snapshot_store.read_frame(manifest, "sec_facts")
    filing_plan = plan_original_filings(
        source_facts,
        snapshot_id=args.snapshot_id,
        snapshot_checksum=manifest["checksum"],
        facts_checksum=manifest["files"]["sec_facts"]["sha256"],
        tickers=selected,
        start=args.start,
        end=companyfacts_plan.decision_at.date(),
    )
    archive = SecFilingSharesArchive(runtime)
    filing_backfill = SecOriginalFilingBackfillV2(runtime, None, archive)  # type: ignore[arg-type]
    verified_filings = filing_backfill.verify(Path(args.filings), filing_plan)
    original_filings = [
        archive.verify(Path(item["archive"])) for item in verified_filings["filings"]
    ]
    original_evidence = [filing.evidence for filing in original_filings]

    evidence_store = SecEvidenceStore(runtime)
    receipt = evidence_store.verify_identity(args.companyfacts)
    if receipt.get("raw_stored") is not True:
        raise ValueError("SEC Companyfacts raw evidence is unavailable")
    expected_ciks = {
        cik: ticker for ticker, cik in companyfacts_plan.cik_by_ticker.items()
    }
    assets = []
    observed_ciks: set[int] = set()
    for page in receipt["pages"]:
        endpoint = page["endpoint"]
        if endpoint["kind"] != "company_facts":
            continue
        cik = endpoint["cik"]
        if cik not in expected_ciks or cik in observed_ciks:
            raise ValueError(
                "SEC Companyfacts receipt CIK disagrees with frozen snapshot"
            )
        observed_ciks.add(cik)
        raw = _read(
            runtime
            / "sec-evidence"
            / args.companyfacts
            / f"page-{page['sequence']:04d}.json",
            16 * 1024 * 1024,
        )
        if hashlib.sha256(raw).hexdigest() != page["sha256"]:
            raise ValueError("SEC Companyfacts receipt page changed during read")
        payload = json.loads(raw)
        if payload.get("cik") != cik:
            raise ValueError("SEC Companyfacts receipt payload CIK mismatch")
        assets.extend(
            fact
            for fact in SecFundamentalProvider.map_company_facts(
                expected_ciks[cik], payload
            )
            if fact.tag == "Assets"
            and fact.available_at <= companyfacts_plan.decision_at
        )
    if observed_ciks != set(expected_ciks):
        raise ValueError("SEC Companyfacts receipt does not cover selected CIKs")
    assets_frame = SecFundamentalProvider._facts_frame(assets)
    source_facts = source_facts.loc[source_facts["ticker"].isin(selected)]
    combined = pd.concat([source_facts, assets_frame], ignore_index=True)
    audit = audit_financial_fact_frame(combined, original_filings)
    features = bars.loc[
        bars["ticker"].isin(selected)
        & pd.to_datetime(bars["session"]).dt.date.eq(
            companyfacts_plan.decision_at.date()
        ),
        ["session", "ticker", "close", "sector", "cik"],
    ].copy()
    features["decision_at"] = companyfacts_plan.decision_at
    diagnostic = materialize_sec_financial_v2(features, audit.facts, original_evidence)
    rows = []
    archived_accessions = {filing.accession for filing in original_evidence}
    for row in diagnostic.itertuples(index=False):
        item = {"ticker": row.ticker}
        for column in SEC_FINANCIAL_V2_COLUMNS:
            raw_value = getattr(row, column)
            lineage = json.loads(getattr(row, f"{column}_accession"))
            if (
                raw_value is not None
                and not pd.isna(raw_value)
                and not set(lineage) <= archived_accessions
            ):
                raise ValueError(
                    "financial diagnostic lacks matching archived original filings"
                )
            item[column] = (
                float(raw_value)
                if isinstance(raw_value, (int, float)) and math.isfinite(raw_value)
                else None
            )
            item[f"{column}_block_reason"] = getattr(row, f"{column}_block_reason")
        rows.append(item)
    print(
        json.dumps(
            {
                "status": "single_session_diagnostic_only",
                "snapshot_id": companyfacts_plan.snapshot_id,
                "decision_at": companyfacts_plan.decision_at.isoformat(),
                "companyfacts_receipt": args.companyfacts,
                "original_filing_bundle": args.filings,
                "original_filings": len(original_evidence),
                "assets_rows": len(assets),
                "audit_candidate_rows": audit.candidate_count,
                "audit_matched_rows": audit.matched_count,
                "audit_blocked_rows": audit.blocked_count,
                "audit_blocked_reasons": audit.blocked_reasons,
                "rows": rows,
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

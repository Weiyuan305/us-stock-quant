"""Read-only historical subindustry coverage from a frozen LIVE snapshot.

This consumes already cached exact Wikimedia revisions. It does not refresh a
source, publish a snapshot, qualify a factor or update today's decision.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "src"))

from us_stock_quant.application.wikimedia_subindustry_evidence_v2 import (
    audit_cached_subindustries,
)
from us_stock_quant.domain.models import DataMode
from us_stock_quant.infrastructure.snapshot_store import SnapshotStore

_DEPOSIT_BANK_LABELS = frozenset({"Banks", "Diversified Banks", "Regional Banks"})


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--snapshot-id", required=True)
    parser.add_argument("--sector", default="Financials")
    parser.add_argument("--inspect-tickers", default="")
    args = parser.parse_args()
    runtime = args.runtime.resolve(strict=True)
    store = SnapshotStore(runtime / "snapshots")
    manifest = store.manifest_for(DataMode.LIVE, args.snapshot_id)
    as_of = datetime.fromisoformat(manifest["metadata"]["as_of"])
    exposures = store.read_frame(manifest, "universe_exposures")
    if args.sector:
        exposures = exposures.loc[exposures["sector"].eq(args.sector)].copy()
    audit = audit_cached_subindustries(
        exposures, runtime / "cache" / "wikimedia", as_of=as_of
    )
    matched = audit.matched
    gaps = audit.gaps
    by_year = {}
    for year in sorted({str(value)[:4] for value in exposures["effective_date"]}):
        by_year[year] = {
            "matched": int(
                matched["effective_date"].astype(str).str.startswith(year).sum()
            ),
            "gaps": int(gaps["effective_date"].astype(str).str.startswith(year).sum()),
        }
    deposit_bank_labels = sorted(set(matched["subindustry"]) & _DEPOSIT_BANK_LABELS)
    inspect_tickers = {ticker for ticker in args.inspect_tickers.split(",") if ticker}
    inspected = {
        ticker: dict(
            sorted(
                Counter(
                    matched.loc[matched["ticker"].eq(ticker), "subindustry"]
                ).items()
            )
        )
        for ticker in sorted(inspect_tickers)
    }
    print(
        json.dumps(
            {
                "status": "cache_derived_historical_diagnostic_only",
                "snapshot_id": args.snapshot_id,
                "snapshot_checksum": manifest["checksum"],
                "snapshot_as_of": as_of.isoformat(),
                "sector_filter": args.sector,
                "exposure_rows": len(exposures),
                "matched_rows": len(matched),
                "gap_rows": len(gaps),
                "gap_reasons": dict(sorted(Counter(gaps["reason"]).items())),
                "by_year": by_year,
                "subindustries": dict(sorted(Counter(matched["subindustry"]).items())),
                "deposit_bank_labels": deposit_bank_labels,
                "deposit_bank_candidate_tickers": sorted(
                    matched.loc[
                        matched["subindustry"].isin(deposit_bank_labels), "ticker"
                    ].unique()
                ),
                "inspected_tickers": inspected,
                "revision_count": int(matched["revision_id"].nunique()),
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Archive original BankFind responses for historically classified FRC/SBNY banks.

The output is a bank-level raw-data receipt only. It has no original filing
submission time and must not feed a point-in-time factor or a trading decision.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "src"))

from us_stock_quant.application.bank_reporting_sources_v2 import (
    partition_bank_reporting_sources,
)
from us_stock_quant.application.data_authority_onboarding import (
    DataAuthorityOnboardingService,
)
from us_stock_quant.application.data_usage_authority import (
    DataUsageAuthorityService,
)
from us_stock_quant.application.fdic_archive_v2 import (
    archive_fdic_bank_history,
    confirmed_fdic_authority,
)
from us_stock_quant.application.historical_bank_cohort_v2 import (
    plan_historical_bank_cohort,
)
from us_stock_quant.application.wikimedia_subindustry_evidence_v2 import (
    audit_cached_subindustries,
)
from us_stock_quant.domain.models import DataMode
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.fdic_bankfind_evidence_v2 import (
    FdicBankFindEvidenceStore,
    FdicBankFindProvider,
)
from us_stock_quant.infrastructure.snapshot_store import SnapshotStore
from us_stock_quant.infrastructure.terms_document_store import (
    TermsDocumentStore,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", required=True, type=Path)
    parser.add_argument("--snapshot-id", required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    runtime = args.runtime.resolve(strict=True)
    snapshots = SnapshotStore(runtime / "snapshots")
    manifest = snapshots.manifest_for(DataMode.LIVE, args.snapshot_id)
    as_of = datetime.fromisoformat(manifest["metadata"]["as_of"])
    exposures = snapshots.read_frame(manifest, "universe_exposures")
    financials = exposures.loc[exposures["sector"].eq("Financials")].copy()
    audit = audit_cached_subindustries(
        financials, runtime / "cache" / "wikimedia", as_of=as_of
    )
    cohort = plan_historical_bank_cohort(
        audit.matched,
        snapshot_id=args.snapshot_id,
        snapshot_checksum=manifest["checksum"],
        as_of=as_of,
    )
    references = partition_bank_reporting_sources(cohort).fdic_references
    base = {
        "snapshot_id": cohort.snapshot_id,
        "snapshot_checksum": cohort.snapshot_checksum,
        "classification_checksum": cohort.classification_checksum,
        "banks": [
            {"ticker": item.ticker, "cik": item.cik, "fdic_cert": item.fdic_cert}
            for item in references
        ],
        "point_in_time_qualified": False,
        "issuer_equivalence_qualified": False,
    }
    if args.dry_run:
        print(json.dumps({"status": "plan_only_no_network", **base}, sort_keys=True))
        return 0

    database = Database.from_path(runtime / "quant.sqlite3")
    onboarding = DataAuthorityOnboardingService(
        DataUsageAuthorityService(database, clock=lambda: datetime.now(UTC)),
        TermsDocumentStore(runtime, clock=lambda: datetime.now(UTC)),
    )
    try:
        confirmed_fdic_authority(onboarding, now=datetime.now(UTC))
    except PermissionError:
        print(
            json.dumps(
                {
                    "status": "blocked_authority",
                    "requirement_id": "fdic_bankfind/bank_call_reports",
                    **base,
                },
                sort_keys=True,
            )
        )
        return 2
    provider = FdicBankFindProvider()
    store = FdicBankFindEvidenceStore(runtime)
    archived = []
    for reference in references:
        receipt = archive_fdic_bank_history(
            reference=reference,
            onboarding=onboarding,
            provider=provider,
            store=store,
            now=datetime.now(UTC),
        )
        identity = receipt.name
        record = store.load(identity)
        archived.append(
            {
                "ticker": reference.ticker,
                "fdic_cert": reference.fdic_cert,
                "receipt": str(receipt),
                "periods": len(record["report_dates"]),
                "first_period": record["report_dates"][0],
                "last_period": record["report_dates"][-1],
            }
        )
    print(
        json.dumps(
            {
                "status": "bank_level_raw_archived_pit_unqualified",
                **base,
                "receipts": archived,
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

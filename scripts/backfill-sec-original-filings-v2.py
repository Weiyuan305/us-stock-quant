"""Backfill exact SEC original filings from a validated, frozen LIVE snapshot.

This produces research evidence only. It does not promote factors or alter the
active snapshot, screening, today's decision, or any account execution state.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "src"))

from us_stock_quant.application.data_authority_onboarding import (
    DataAuthorityOnboardingService,
)
from us_stock_quant.application.data_usage_authority import (
    DataUsageAuthorityService,
)
from us_stock_quant.application.sec_original_filing_acquisition_v2 import (
    SecOriginalFilingAcquisitionV2,
)
from us_stock_quant.application.sec_original_filing_backfill_v2 import (
    SecOriginalFilingBackfillV2,
    plan_original_filings,
)
from us_stock_quant.domain.models import DataMode
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.sec_filing_shares_v2 import (
    SecFilingSharesArchive,
    SecFilingSharesProvider,
)
from us_stock_quant.infrastructure.settings import ProviderSettings
from us_stock_quant.infrastructure.snapshot_store import SnapshotStore
from us_stock_quant.infrastructure.terms_document_store import (
    TermsDocumentStore,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", required=True, type=Path)
    parser.add_argument("--snapshot-id", required=True)
    parser.add_argument(
        "--tickers", required=True, help="comma-separated, explicit symbols"
    )
    parser.add_argument("--start", required=True, type=date.fromisoformat)
    parser.add_argument("--end", required=True, type=date.fromisoformat)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    runtime = args.runtime.resolve(strict=True)
    store = SnapshotStore(runtime / "snapshots")
    manifest = store.manifest_for(DataMode.LIVE, args.snapshot_id)
    facts = store.read_frame(manifest, "sec_facts")
    plan = plan_original_filings(
        facts,
        snapshot_id=args.snapshot_id,
        snapshot_checksum=manifest["checksum"],
        facts_checksum=manifest["files"]["sec_facts"]["sha256"],
        tickers=tuple(args.tickers.split(",")),
        start=args.start,
        end=args.end,
    )
    if args.dry_run:
        print(
            json.dumps(
                {
                    "snapshot_id": plan.snapshot_id,
                    "source_snapshot_checksum": plan.snapshot_checksum,
                    "filings": len(plan.filings),
                    "tickers": list(plan.tickers),
                    "first_filing_date": plan.filings[0].filing_date.isoformat(),
                    "last_filing_date": plan.filings[-1].filing_date.isoformat(),
                    "status": "plan_only_no_network",
                },
                sort_keys=True,
            )
        )
        return 0

    settings = ProviderSettings.load(ROOT)
    if settings.sec_user_agent is None:
        raise RuntimeError("SEC contact User-Agent is not configured")
    database = Database.from_path(runtime / "quant.sqlite3")
    authority = DataAuthorityOnboardingService(
        DataUsageAuthorityService(database, clock=lambda: datetime.now(UTC)),
        TermsDocumentStore(runtime, clock=lambda: datetime.now(UTC)),
    )
    archive = SecFilingSharesArchive(runtime)
    acquisition = SecOriginalFilingAcquisitionV2(
        SecFilingSharesProvider(settings.sec_user_agent.get_secret_value()),
        archive,
        authority,
    )
    backfill = SecOriginalFilingBackfillV2(runtime, acquisition, archive)
    relative = backfill.run(plan)
    verified = backfill.verify(relative, plan)
    print(
        json.dumps(
            {
                "snapshot_id": plan.snapshot_id,
                "status": "archived_and_verified",
                "filings": len(verified["filings"]),
                "bundle": str(relative),
                "authority_checksum_prefix": verified["authority_document_checksum"][
                    :12
                ],
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

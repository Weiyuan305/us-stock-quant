"""Archive a specific registered bank's original public FDIC 10-K/10-Q PDF.

This is original-source collection, not a financial-fact parser or a Judge run.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "src"))

from us_stock_quant.application.bank_reporting_sources_v2 import (
    fdic_reporting_reference,
)
from us_stock_quant.application.data_authority_onboarding import (
    DataAuthorityOnboardingService,
)
from us_stock_quant.application.data_usage_authority import DataUsageAuthorityService
from us_stock_quant.application.fdic_archive_v2 import confirmed_fdic_authority
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.fdic_securities_originals_v2 import (
    FdicSecuritiesOriginalStore,
    FdicSecuritiesProvider,
)
from us_stock_quant.infrastructure.terms_document_store import TermsDocumentStore


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", required=True, type=Path)
    parser.add_argument("--ticker", required=True, choices=("FRC", "SBNY"))
    parser.add_argument("--filing-id", required=True, type=int)
    args = parser.parse_args()
    runtime = args.runtime.resolve(strict=True)
    database = Database.from_path(runtime / "quant.sqlite3")
    onboarding = DataAuthorityOnboardingService(
        DataUsageAuthorityService(database, clock=lambda: datetime.now(UTC)),
        TermsDocumentStore(runtime, clock=lambda: datetime.now(UTC)),
    )
    try:
        authority = confirmed_fdic_authority(onboarding, now=datetime.now(UTC))
        evidence = FdicSecuritiesProvider().acquire(
            fdic_reporting_reference(args.ticker),
            args.filing_id,
            observed_at=datetime.now(UTC),
        )
        if confirmed_fdic_authority(onboarding, now=datetime.now(UTC)) != authority:
            raise PermissionError("FDIC original authority changed before archival")
        store = FdicSecuritiesOriginalStore(runtime)
        receipt = store.publish(
            evidence, authority_checksum=authority, allow_raw_storage=True
        )
        if store.load(receipt.name) != evidence:
            # Existing receipts retain the original observation timestamp.
            stored = store.load(receipt.name)
            if stored.content_checksum != evidence.content_checksum:
                raise ValueError("FDIC original reload differs")
        print(
            json.dumps(
                {
                    "status": "original_pdf_archived_verified",
                    "ticker": args.ticker,
                    "filing_id": evidence.filing_id,
                    "attachment_id": evidence.attachment_id,
                    "created_at": evidence.created_at.isoformat(),
                    "modified_at": evidence.modified_at.isoformat(),
                    "receipt": str(receipt),
                    "point_in_time_qualified": False,
                    "report_period_verified": False,
                },
                sort_keys=True,
            )
        )
    except (httpx.HTTPError, ValueError, PermissionError, OSError) as error:
        result = {"status": "blocked", "error_type": type(error).__name__}
        if isinstance(error, httpx.HTTPStatusError):
            result["http_status"] = error.response.status_code
        elif isinstance(error, (ValueError, PermissionError)):
            result["reason"] = str(error)
        print(json.dumps(result, sort_keys=True))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

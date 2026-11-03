"""Archive and independently replay bank annual financial observations.

No model calls, factor trials, Judge changes or historical-publication claims.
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
from us_stock_quant.application.fdic_annual_history_v2 import (
    FdicAnnualHistoryStore,
    archive_fdic_annual_history,
)
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.fdic_securities_originals_v2 import (
    FdicSecuritiesOriginalStore,
    FdicSecuritiesProvider,
)
from us_stock_quant.infrastructure.terms_document_store import TermsDocumentStore


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--start-year", type=int, required=True)
    parser.add_argument("--end-year", type=int, required=True)
    parser.add_argument("--ticker", choices=("FRC", "SBNY"), action="append")
    args = parser.parse_args()
    runtime = args.runtime.resolve(strict=True)
    clock = lambda: datetime.now(UTC)
    onboarding = DataAuthorityOnboardingService(
        DataUsageAuthorityService(
            Database.from_path(runtime / "quant.sqlite3"), clock=clock
        ),
        TermsDocumentStore(runtime, clock=clock),
    )
    originals = FdicSecuritiesOriginalStore(runtime)
    store = FdicAnnualHistoryStore(runtime, originals)
    references = tuple(
        fdic_reporting_reference(ticker) for ticker in (args.ticker or ["FRC", "SBNY"])
    )

    def progress(ticker, filing_id):
        print(
            json.dumps(
                {
                    "status": "original_archived",
                    "ticker": ticker,
                    "filing_id": filing_id,
                }
            ),
            flush=True,
        )

    try:
        receipt = archive_fdic_annual_history(
            onboarding=onboarding,
            provider=FdicSecuritiesProvider(),
            original_store=originals,
            history_store=store,
            references=references,
            start_year=args.start_year,
            end_year=args.end_year,
            now=clock(),
            clock=clock,
            progress=progress,
        )
        payload = store.verify(receipt)
    except PermissionError:
        print(
            json.dumps(
                {
                    "status": "blocked_authority",
                    "requirement_id": "fdic_bankfind/bank_call_reports",
                }
            )
        )
        return 2
    except httpx.HTTPStatusError as error:
        print(
            json.dumps(
                {
                    "status": "source_http_failed",
                    "http_status": error.response.status_code,
                }
            )
        )
        return 3
    except (httpx.HTTPError, ValueError, OSError) as error:
        print(
            json.dumps(
                {
                    "status": "source_or_integrity_failed",
                    "error_type": type(error).__name__,
                }
            )
        )
        return 3
    banks = []
    for bank in payload["banks"]:
        reports = bank["reports"]
        banks.append(
            {
                "ticker": bank["ticker"],
                "accepted_years": bank["accepted_years"],
                "missing_years": bank["missing_years"],
                "ambiguous_years": bank["ambiguous_years"],
                "index_blocked_ids": bank["index_blocked_ids"],
                "parsed_facts": sum(
                    len(report.get("financials", {}).get("facts", []))
                    for report in reports
                    if report["state"] == "parsed"
                ),
                "blocked_documents": [
                    {"filing_id": report["filing_id"], "detail": report["detail"]}
                    for report in reports
                    if report["state"] == "blocked"
                ],
            }
        )
    print(
        json.dumps(
            {
                "status": "annual_originals_replayed_pit_unqualified",
                "receipt": str(receipt),
                "point_in_time_qualified": False,
                "banks": banks,
            },
            sort_keys=True,
        ),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Acquire raw SEC Companyfacts for a revision-proven historical bank cohort.

The receipt contains issuer facts only, not a current valuation, factor result,
backtest, strategy promotion or today's decision. It never invents a price for
an issuer that delisted before the frozen snapshot.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "src"))

from us_stock_quant.application.bank_price_identity_v2 import audit_bank_price_identity
from us_stock_quant.application.bank_reporting_sources_v2 import (
    partition_bank_reporting_sources,
)
from us_stock_quant.application.data_authority_onboarding import (
    DataAuthorityOnboardingService,
)
from us_stock_quant.application.data_usage_authority import (
    DataUsageAuthorityService,
)
from us_stock_quant.application.historical_bank_cohort_v2 import (
    plan_historical_bank_cohort,
)
from us_stock_quant.application.wikimedia_subindustry_evidence_v2 import (
    audit_cached_subindustries,
)
from us_stock_quant.domain.models import DataMode
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.sec_evidence_store import (
    SecEvidenceStore,
)
from us_stock_quant.infrastructure.sec_provider import (
    SecFundamentalProvider,
)
from us_stock_quant.infrastructure.settings import ProviderSettings
from us_stock_quant.infrastructure.snapshot_store import SnapshotStore
from us_stock_quant.infrastructure.terms_document_store import (
    TermsDocumentStore,
)


def _companyfacts_grant(onboarding: DataAuthorityOnboardingService) -> str:
    selected = [
        item
        for item in onboarding.status()
        if item["requirement_id"] == "sec_edgar/company_facts"
    ]
    if len(selected) != 1:
        raise PermissionError("SEC Companyfacts authority is required")
    item = selected[0]
    expiry = item["confirmed_until"]
    checksum = item["document_checksum"]
    if (
        not isinstance(expiry, datetime)
        or expiry.tzinfo is None
        or expiry.astimezone(UTC) <= datetime.now(UTC)
        or type(checksum) is not str
        or len(checksum) != 64
        or not {"historical_backtest", "raw_storage"} <= set(item["permissions"])
    ):
        raise PermissionError("SEC Companyfacts historical/raw authority is required")
    return checksum


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", required=True, type=Path)
    parser.add_argument("--snapshot-id", required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    runtime = args.runtime.resolve(strict=True)
    snapshot_store = SnapshotStore(runtime / "snapshots")
    manifest = snapshot_store.manifest_for(DataMode.LIVE, args.snapshot_id)
    as_of = datetime.fromisoformat(manifest["metadata"]["as_of"])
    exposures = snapshot_store.read_frame(manifest, "universe_exposures")
    financials = exposures.loc[exposures["sector"].eq("Financials")].copy()
    audit = audit_cached_subindustries(
        financials, runtime / "cache" / "wikimedia", as_of=as_of
    )
    plan = plan_historical_bank_cohort(
        audit.matched,
        snapshot_id=args.snapshot_id,
        snapshot_checksum=manifest["checksum"],
        as_of=as_of,
    )
    reporting = partition_bank_reporting_sources(plan)
    price_audit = audit_bank_price_identity(
        plan, snapshot_store.read_frame(manifest, "bars")
    )
    verified_price_counts = Counter(price_audit.verified["ticker"])
    identity = {
        "snapshot_id": plan.snapshot_id,
        "snapshot_checksum": plan.snapshot_checksum,
        "as_of": plan.as_of.isoformat(),
        "tickers": list(plan.tickers),
        "cik_by_ticker": plan.cik_by_ticker,
        "classified_rows": plan.classified_rows,
        "classification_checksum": plan.classification_checksum,
        "unclassified_financial_rows": len(audit.gaps),
        "sec_tickers": sorted(reporting.sec_cik_by_ticker),
        "fdic_reporting_required": [
            {
                "ticker": item.ticker,
                "cik": item.cik,
                "fdic_cert": item.fdic_cert,
                "city": item.city,
                "state": item.state,
                "source_url": item.source_url,
            }
            for item in reporting.fdic_references
        ],
        "verified_price_rows": len(price_audit.verified),
        "unverified_price_rows": len(price_audit.gaps),
        "price_gap_reasons": dict(sorted(Counter(price_audit.gaps["reason"]).items())),
        "price_history_missing_tickers": sorted(
            ticker for ticker in plan.tickers if verified_price_counts[ticker] == 0
        ),
    }
    if args.dry_run:
        print(
            json.dumps({"status": "plan_only_no_network", **identity}, sort_keys=True)
        )
        return 0

    database = Database.from_path(runtime / "quant.sqlite3")
    onboarding = DataAuthorityOnboardingService(
        DataUsageAuthorityService(database, clock=lambda: datetime.now(UTC)),
        TermsDocumentStore(runtime, clock=lambda: datetime.now(UTC)),
    )
    grant_checksum = _companyfacts_grant(onboarding)
    settings = ProviderSettings.load(ROOT)
    if settings.sec_user_agent is None:
        raise RuntimeError("SEC contact User-Agent is not configured")
    provider = SecFundamentalProvider(settings.sec_user_agent.get_secret_value())
    bundle = provider.fundamentals_with_evidence(
        list(reporting.sec_cik_by_ticker),
        plan.as_of,
        {},
        cik_by_ticker={},
        historical_ciks_by_ticker={
            ticker: (cik,) for ticker, cik in reporting.sec_cik_by_ticker.items()
        },
    )
    if not bundle.fundamentals.empty:
        raise ValueError("historical SEC acquisition produced a current valuation")
    if _companyfacts_grant(onboarding) != grant_checksum:
        raise PermissionError("SEC Companyfacts authority changed before publication")
    evidence_store = SecEvidenceStore(runtime)
    relative = evidence_store.publish(bundle, allow_raw_storage=True)
    evidence_store.verify(bundle)
    print(
        json.dumps(
            {
                "status": (
                    "archived_sec_facts_fdic_pending"
                    if reporting.fdic_references
                    else "archived_historical_facts_only"
                ),
                **identity,
                "receipt": str(relative),
                "facts": len(bundle.facts),
                "source_gaps": [gap.cik for gap in bundle.gaps],
                "authority_checksum_prefix": grant_checksum[:12],
            },
            sort_keys=True,
        )
    )
    return (
        0
        if not bundle.gaps
        and not reporting.fdic_references
        and all(verified_price_counts[ticker] > 0 for ticker in plan.tickers)
        else 2
    )


if __name__ == "__main__":
    raise SystemExit(main())

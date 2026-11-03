"""Archive point-in-time SEC Companyfacts for an explicit financial cohort.

This is an evidence batch, not a LIVE snapshot refresh, factor Judge or signal.
The caller chooses the cohort; Financials sector alone is not a bank taxonomy.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "src"))

from us_stock_quant.application.data_authority_onboarding import (
    DataAuthorityOnboardingService,
)
from us_stock_quant.application.data_usage_authority import (
    DataUsageAuthorityService,
)
from us_stock_quant.application.sec_financial_companyfacts_plan_v2 import (
    plan_bank_companyfacts,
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
    now = datetime.now(UTC)
    expiry = item["confirmed_until"]
    checksum = item["document_checksum"]
    if (
        not isinstance(expiry, datetime)
        or expiry.tzinfo is None
        or expiry.astimezone(UTC) <= now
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
    parser.add_argument(
        "--tickers", required=True, help="explicit comma-separated symbols"
    )
    parser.add_argument("--decision-at", required=True, type=datetime.fromisoformat)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    runtime = args.runtime.resolve(strict=True)
    snapshot_store = SnapshotStore(runtime / "snapshots")
    manifest = snapshot_store.manifest_for(DataMode.LIVE, args.snapshot_id)
    plan = plan_bank_companyfacts(
        snapshot_store.read_frame(manifest, "bars"),
        snapshot_id=args.snapshot_id,
        snapshot_checksum=manifest["checksum"],
        tickers=tuple(args.tickers.split(",")),
        decision_at=args.decision_at,
    )
    if args.dry_run:
        print(
            json.dumps(
                {
                    "status": "plan_only_no_network",
                    "snapshot_id": plan.snapshot_id,
                    "snapshot_checksum": plan.snapshot_checksum,
                    "decision_at": plan.decision_at.isoformat(),
                    "tickers": list(plan.tickers),
                    "cik_by_ticker": plan.cik_by_ticker,
                },
                sort_keys=True,
            )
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
        list(plan.tickers),
        plan.decision_at,
        plan.latest_prices,
        cik_by_ticker=plan.cik_by_ticker,
    )
    if bundle.gaps:
        raise ValueError("SEC Companyfacts cohort has a source gap")
    assets = bundle.facts.loc[bundle.facts["tag"].eq("Assets")]
    asset_rows = {
        ticker: len(assets.loc[assets["ticker"].eq(ticker)]) for ticker in plan.tickers
    }
    if any(count == 0 for count in asset_rows.values()):
        raise ValueError("SEC Companyfacts cohort is missing Assets")
    if _companyfacts_grant(onboarding) != grant_checksum:
        raise PermissionError("SEC Companyfacts authority changed before publication")
    evidence_store = SecEvidenceStore(runtime)
    relative = evidence_store.publish(bundle, allow_raw_storage=True)
    evidence_store.verify(bundle)
    print(
        json.dumps(
            {
                "status": "archived_and_verified",
                "snapshot_id": plan.snapshot_id,
                "decision_at": plan.decision_at.isoformat(),
                "bundle": str(relative),
                "facts": len(bundle.facts),
                "assets_rows": asset_rows,
                "authority_checksum_prefix": grant_checksum[:12],
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

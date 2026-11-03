"""Archive and re-verify current-vintage FRC/SBNY public FFIEC XBRL evidence.

Requires explicit quarters and existing local bank-report authorization.
Credentials are read in-process from local configuration/macOS Keychain;
neither request authentication nor credential values are archived or printed.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
from pydantic import SecretStr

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
from us_stock_quant.application.ffiec_archive_v2 import archive_ffiec_bank_period
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.ffiec_bank_evidence_v2 import FfiecBankEvidenceStore
from us_stock_quant.infrastructure.ffiec_pws_provider import FfiecPwsProvider
from us_stock_quant.infrastructure.ffiec_token_store import MacFfiecTokenStore
from us_stock_quant.infrastructure.provider_configuration_repositories import (
    DesktopConfigurationRepository,
)
from us_stock_quant.infrastructure.terms_document_store import TermsDocumentStore


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", required=True, type=Path)
    parser.add_argument(
        "--period", required=True, type=date.fromisoformat, action="append"
    )
    parser.add_argument("--ticker", choices=("FRC", "SBNY"), action="append")
    args = parser.parse_args()
    runtime = args.runtime.resolve(strict=True)
    database = Database.from_path(runtime / "quant.sqlite3")
    onboarding = DataAuthorityOnboardingService(
        DataUsageAuthorityService(database, clock=lambda: datetime.now(UTC)),
        TermsDocumentStore(runtime, clock=lambda: datetime.now(UTC)),
    )
    try:
        confirmed_fdic_authority(onboarding, now=datetime.now(UTC))
        config = DesktopConfigurationRepository(database).get_provider("ffiec_pws")
        if (
            config is None
            or not config.enabled
            or not config.non_secret.get("username")
        ):
            raise ValueError("FFIEC enabled username configuration is missing")
        token = MacFfiecTokenStore().get()
        if not token:
            raise ValueError("FFIEC Keychain token is missing")
        provider = FfiecPwsProvider(
            str(config.non_secret["username"]), SecretStr(token)
        )
        store = FfiecBankEvidenceStore(runtime)
        references = tuple(
            fdic_reporting_reference(t)
            for t in dict.fromkeys(args.ticker or ("FRC", "SBNY"))
        )
        for period in sorted(set(args.period)):
            if (period.month, period.day) not in {(3, 31), (6, 30), (9, 30), (12, 31)}:
                raise ValueError("FFIEC period must be a quarter end")
            receipts = archive_ffiec_bank_period(
                onboarding=onboarding,
                provider=provider,
                store=store,
                references=references,
                period=period,
                now=datetime.now(UTC),
            )
            for receipt in receipts:
                evidence = store.load(receipt.name)
                print(
                    json.dumps(
                        {
                            "status": "archived_verified_current_vintage",
                            "ticker": evidence.reference.ticker,
                            "fdic_cert": evidence.reference.fdic_cert,
                            "id_rssd": evidence.id_rssd,
                            "period": evidence.period.isoformat(),
                            "submitted_at_raw": evidence.submitted_at_raw,
                            "fact_count": evidence.fact_count,
                            "receipt": str(receipt),
                            "point_in_time_qualified": evidence.point_in_time_qualified,
                            "revision_lineage_qualified": evidence.revision_lineage_qualified,
                        },
                        sort_keys=True,
                    ),
                    flush=True,
                )
    except (httpx.HTTPError, ValueError, PermissionError, OSError) as error:
        # HTTP exceptions carry request objects containing authentication;
        # report only a safe category/status, never exception repr/traceback.
        result = {"status": "blocked", "error_type": type(error).__name__}
        if isinstance(error, httpx.HTTPStatusError):
            result["http_status"] = error.response.status_code
        elif isinstance(error, (ValueError, PermissionError)):
            result["reason"] = str(error)
        print(json.dumps(result, sort_keys=True), flush=True)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

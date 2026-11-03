"""Archive public FFIEC Call Reports under the confirmed bank-report grant.

The grant is for privately researching/storing the underlying bank reports;
the acquisition source is recorded separately as FFIEC, not BankFind. This
does not attest publication time, revision lineage or issuer equivalence.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path

from us_stock_quant.application.bank_reporting_sources_v2 import (
    FDICBankReference,
    fdic_reporting_reference,
)
from us_stock_quant.application.data_authority_onboarding import DataAuthorityOnboardingService
from us_stock_quant.application.fdic_archive_v2 import confirmed_fdic_authority
from us_stock_quant.infrastructure.ffiec_bank_evidence_v2 import (
    FfiecBankEvidenceStore,
    build_ffiec_bank_evidence,
)
from us_stock_quant.infrastructure.ffiec_pws_provider import FfiecPwsProvider


def archive_ffiec_bank_period(
    *,
    onboarding: DataAuthorityOnboardingService,
    provider: FfiecPwsProvider,
    store: FfiecBankEvidenceStore,
    references: tuple[FDICBankReference, ...],
    period: date,
    now: datetime,
    clock: Callable[[], datetime] | None = None,
) -> tuple[Path, ...]:
    authority = confirmed_fdic_authority(onboarding, now=now)
    if not references:
        raise ValueError("FFIEC bank reference batch is empty")
    if (
        type(period) is not date
        or (period.month, period.day) not in {(3, 31), (6, 30), (9, 30), (12, 31)}
        or period > now.date()
        or any(
            not isinstance(reference, FDICBankReference)
            or reference != fdic_reporting_reference(reference.ticker)
            for reference in references
        )
        or len({reference.fdic_cert for reference in references}) != len(references)
    ):
        raise ValueError("FFIEC bank reference or period is invalid")
    panel = provider.reporter_panel_response(period)
    submissions = provider.submission_response(period, period)
    receipts = []
    for reference in references:
        if (
            confirmed_fdic_authority(
                onboarding, now=clock() if clock is not None else datetime.now(UTC)
            )
            != authority
        ):
            raise PermissionError("FFIEC bank-report authority changed before request")
        facsimile = provider.facsimile_response(period, reference.fdic_cert)
        evidence = build_ffiec_bank_evidence(
            reference, period, panel, submissions, facsimile, observed_at=now
        )
        if (
            confirmed_fdic_authority(
                onboarding, now=clock() if clock is not None else datetime.now(UTC)
            )
            != authority
        ):
            raise PermissionError("FFIEC bank-report authority changed before archival")
        receipt = store.publish(evidence, authority_checksum=authority, allow_raw_storage=True)
        if store.verify(evidence, authority_checksum=authority) != receipt:
            raise ValueError("FFIEC evidence receipt verification failed")
        receipts.append(receipt)
    return tuple(receipts)


__all__ = ["archive_ffiec_bank_period"]

"""Authorization gate for archiving bank-level FDIC history.

Archival does not establish disclosure timing, holding-company equivalence,
factor validity, backtest performance, or strategy eligibility.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from us_stock_quant.application.bank_reporting_sources_v2 import FDICBankReference
from us_stock_quant.application.data_authority_onboarding import DataAuthorityOnboardingService
from us_stock_quant.infrastructure.fdic_bankfind_evidence_v2 import (
    FdicBankFindEvidenceStore,
    FdicBankFindProvider,
)

_REQUIREMENT_ID = "fdic_bankfind/bank_call_reports"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def confirmed_fdic_authority(onboarding: DataAuthorityOnboardingService, *, now: datetime) -> str:
    if type(now) is not datetime or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("FDIC authority clock is invalid")
    selected = [item for item in onboarding.status() if item["requirement_id"] == _REQUIREMENT_ID]
    if len(selected) != 1:
        raise PermissionError("FDIC BankFind authority is required")
    item = selected[0]
    expiry = item["confirmed_until"]
    checksum = item["document_checksum"]
    if (
        item["provider"] != "fdic_bankfind"
        or not isinstance(expiry, datetime)
        or expiry.tzinfo is None
        or expiry.utcoffset() is None
        or expiry.astimezone(UTC) <= now.astimezone(UTC)
        or type(checksum) is not str
        or _SHA256.fullmatch(checksum) is None
        or not {"historical_backtest", "raw_storage"} <= set(item["permissions"])
    ):
        raise PermissionError("FDIC BankFind authority is required")
    return checksum


def archive_fdic_bank_history(
    *,
    reference: FDICBankReference,
    onboarding: DataAuthorityOnboardingService,
    provider: FdicBankFindProvider,
    store: FdicBankFindEvidenceStore,
    now: datetime,
    clock: Callable[[], datetime] | None = None,
) -> Path:
    before = confirmed_fdic_authority(onboarding, now=now)
    bundle = provider.acquire(reference, observed_at=now)
    after = confirmed_fdic_authority(
        onboarding, now=clock() if clock is not None else datetime.now(UTC)
    )
    if after != before:
        raise PermissionError("FDIC BankFind authority changed before archival")
    receipt = store.publish(bundle, allow_raw_storage=True, authority_checksum=before)
    if store.verify(bundle, authority_checksum=before) != receipt:
        raise ValueError("FDIC evidence integrity validation failed")
    return receipt


__all__ = ["archive_fdic_bank_history", "confirmed_fdic_authority"]

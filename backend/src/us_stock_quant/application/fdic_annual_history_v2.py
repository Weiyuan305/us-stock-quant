"""Reproducible annual-source coverage; never a qualified factor panel."""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections import Counter
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import uuid4

from us_stock_quant.application.bank_reporting_sources_v2 import (
    FDICBankReference,
    fdic_reporting_reference,
)
from us_stock_quant.application.fdic_archive_v2 import confirmed_fdic_authority
from us_stock_quant.infrastructure.fdic_annual_financial_v2 import (
    annual_financial_payload,
    parse_fdic_annual_financials,
)
from us_stock_quant.infrastructure.fdic_securities_originals_v2 import (
    FdicAnnualIndex,
    FdicSecuritiesOriginalStore,
    _decode_json,
    parse_fdic_annual_index,
)
from us_stock_quant.infrastructure.sec_evidence_store import (
    _cleanup,
    _fsync_directory,
    _read,
    _require_directory,
    _secure_directory,
    _write,
)

_HASH = re.compile(r"[0-9a-f]{64}\Z")


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _selected(index: FdicAnnualIndex, start: int, end: int) -> tuple[int, ...]:
    # Selection bounds are a documented acquisition window, not publication
    # authority. The PDF cover independently determines the fiscal year.
    return tuple(
        identity
        for identity, event in index.candidates
        if date(start, 1, 1) <= event <= date(end + 1, 12, 31)
    )


def _payload(
    indexes: Sequence[FdicAnnualIndex],
    receipts: dict,
    originals: FdicSecuritiesOriginalStore,
    *,
    start: int,
    end: int,
    observed: datetime,
    authority: str,
) -> dict:
    if (
        type(start) is not int
        or type(end) is not int
        or not 2000 <= start <= end <= observed.year
        or observed.tzinfo is None
        or observed.utcoffset() is None
        or _HASH.fullmatch(authority) is None
    ):
        raise ValueError("FDIC annual history bounds/authority are invalid")
    banks = []
    expected_receipts = set()
    for index in indexes:
        reports = []
        years = []
        selected = _selected(index, start, end)
        for identity in selected:
            key = f"{index.reference.ticker}/{identity}"
            expected_receipts.add(key)
            receipt = receipts[key]
            if type(receipt) is not str or _HASH.fullmatch(receipt) is None:
                raise ValueError("FDIC annual history original receipt is invalid")
            original = originals.load(receipt)
            if (
                original.reference != index.reference
                or original.filing_id != identity
                or original.observed_at > observed
            ):
                raise ValueError("FDIC annual history original identity/observation disagrees")
            report = {"filing_id": identity, "original_checksum": receipt}
            try:
                annual = parse_fdic_annual_financials(original)
                report["financials"] = annual_financial_payload(annual)
                report["financials_checksum"] = annual.content_checksum
                if start <= annual.report_period_end.year <= end:
                    report["state"] = "parsed"
                    years.append(annual.report_period_end.year)
                else:
                    report["state"] = "outside_report_year_window"
            except ValueError as error:
                if not str(error).startswith("FDIC annual"):
                    raise
                report["state"] = "blocked"
                report["safe_failure_code"] = "annual_primary_validation_failed"
                report["detail"] = str(error)
            reports.append(report)
        counts = Counter(years)
        banks.append(
            {
                "ticker": index.reference.ticker,
                "cik": index.reference.cik,
                "index_sha256": hashlib.sha256(index.raw).hexdigest(),
                "index_blocked_ids": list(index.blocked),
                "reports": reports,
                "accepted_years": sorted(counts),
                "missing_years": sorted(set(range(start, end + 1)) - set(counts)),
                "ambiguous_years": sorted(year for year, count in counts.items() if count > 1),
            }
        )
    if set(receipts) != expected_receipts:
        raise ValueError("FDIC annual history original receipt set disagrees")
    return {
        "schema_version": 1,
        "start_year": start,
        "end_year": end,
        "observed_at": observed.isoformat(),
        "authority_document_checksum": authority,
        "authority_requirement": "fdic_bankfind/bank_call_reports",
        "point_in_time_qualified": False,
        "publication_evidence": "not_established",
        "banks": banks,
    }


class FdicAnnualHistoryStore:
    def __init__(self, runtime: Path, originals: FdicSecuritiesOriginalStore):
        self.runtime = _secure_directory(runtime)
        self.root = _secure_directory(self.runtime / "fdic-annual-history-v2")
        self.originals = originals

    def publish(
        self, indexes, receipts, *, start_year, end_year, observed_at, authority_checksum
    ) -> Path:
        payload = _payload(
            indexes,
            receipts,
            self.originals,
            start=start_year,
            end=end_year,
            observed=observed_at,
            authority=authority_checksum,
        )
        identity = hashlib.sha256(_canonical(payload)).hexdigest()
        relative = Path("fdic-annual-history-v2") / identity
        destination = self.runtime / relative
        if not destination.exists() and not destination.is_symlink():
            _require_directory(self.root)
            staging = self.root / f".{identity}.staging-{uuid4().hex}"
            os.mkdir(staging, 0o700)
            try:
                _write(staging / "manifest.json", _canonical(payload))
                for index in indexes:
                    _write(staging / f"{index.reference.ticker}-index.json", index.raw)
                _fsync_directory(staging)
                os.replace(staging, destination)
                _fsync_directory(self.root)
            finally:
                _cleanup(staging)
        if _canonical(self.verify(relative)) != _canonical(payload):
            raise ValueError("FDIC annual history existing receipt disagrees")
        return relative

    def verify(self, relative: Path) -> dict:
        try:
            if (
                relative.parts != ("fdic-annual-history-v2", relative.name)
                or _HASH.fullmatch(relative.name) is None
            ):
                raise ValueError("invalid relative receipt")
            root = self.runtime / relative
            _require_directory(root)
            payload = _decode_json(_read(root / "manifest.json", 8 * 1024 * 1024))
            indexes = []
            receipts = {}
            for bank in payload["banks"]:
                reference = fdic_reporting_reference(bank["ticker"])
                indexes.append(
                    parse_fdic_annual_index(
                        reference, _read(root / f"{reference.ticker}-index.json", 32 * 1024 * 1024)
                    )
                )
                for report in bank["reports"]:
                    receipts[f"{reference.ticker}/{report['filing_id']}"] = report[
                        "original_checksum"
                    ]
            if len({index.reference.ticker for index in indexes}) != len(indexes) or not indexes:
                raise ValueError("duplicate or missing bank index")
            expected = _payload(
                indexes,
                receipts,
                self.originals,
                start=payload["start_year"],
                end=payload["end_year"],
                observed=datetime.fromisoformat(payload["observed_at"]),
                authority=payload["authority_document_checksum"],
            )
            if (
                _canonical(expected) != _canonical(payload)
                or hashlib.sha256(_canonical(payload)).hexdigest() != relative.name
            ):
                raise ValueError("manifest disagrees")
            return payload
        except (OSError, ValueError, TypeError, AttributeError, KeyError) as error:
            raise ValueError("FDIC annual history integrity validation failed") from error


def archive_fdic_annual_history(
    *,
    onboarding,
    provider,
    original_store: FdicSecuritiesOriginalStore,
    history_store: FdicAnnualHistoryStore,
    references: Sequence[FDICBankReference],
    start_year: int,
    end_year: int,
    now: datetime,
    clock: Callable[[], datetime] | None = None,
    progress: Callable[[str, int], None] | None = None,
) -> Path:
    authority = confirmed_fdic_authority(onboarding, now=now)
    if (
        not references
        or len({ref.ticker for ref in references}) != len(references)
        or any(ref != fdic_reporting_reference(ref.ticker) for ref in references)
        or type(start_year) is not int
        or type(end_year) is not int
        or not 2000 <= start_year <= end_year <= now.year
    ):
        raise ValueError("FDIC annual history request is invalid")
    check_clock = clock or (lambda: datetime.now(UTC))

    def check():
        if confirmed_fdic_authority(onboarding, now=check_clock()) != authority:
            raise PermissionError("FDIC annual history authority changed")

    indexes = []
    receipts = {}
    cached = {}
    for path in original_store.root.iterdir():
        if _HASH.fullmatch(path.name):
            record = original_store.load(path.name)
            key = (record.reference.ticker, record.filing_id)
            if key in cached:
                raise ValueError("FDIC annual history original versions are ambiguous")
            cached[key] = path.name
    for reference in references:
        check()
        index = provider.annual_index(reference)
        if index.reference != reference or parse_fdic_annual_index(reference, index.raw) != index:
            raise ValueError("FDIC annual history index capture disagrees")
        indexes.append(index)
        check()
        for identity in _selected(index, start_year, end_year):
            check()
            key = (reference.ticker, identity)
            checksum = cached.get(key)
            if checksum is None:
                original = provider.acquire(reference, identity, observed_at=check_clock())
                if original.reference != reference or original.filing_id != identity:
                    raise ValueError("FDIC annual history acquired original identity disagrees")
                check()
                checksum = original_store.publish(
                    original, authority_checksum=authority, allow_raw_storage=True
                ).name
            receipts[f"{reference.ticker}/{identity}"] = checksum
            if progress:
                progress(reference.ticker, identity)
    check()
    return history_store.publish(
        indexes,
        receipts,
        start_year=start_year,
        end_year=end_year,
        observed_at=check_clock(),
        authority_checksum=authority,
    )

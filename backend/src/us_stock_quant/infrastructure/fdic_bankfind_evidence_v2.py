"""Archive FDIC BankFind bank-level history without treating it as issuer PIT facts.

BankFind's REPDTE is a reporting-period end, not the first public disclosure
time.  A bank certificate also identifies an insured bank, not necessarily its
listed holding company.  This module deliberately has no factor conversion.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import httpx

from us_stock_quant.application.bank_reporting_sources_v2 import FDICBankReference
from us_stock_quant.infrastructure.sec_evidence_store import (
    _cleanup,
    _fsync_directory,
    _read,
    _require_directory,
    _secure_directory,
    _write,
)

_MAX_RAW_BYTES = 16 * 1024 * 1024
_MAX_RECORDS = 10_000
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_EXPECTED_BANKS = {
    "FRC": (1132979, 59017, "FIRST REPUBLIC BANK"),
    "SBNY": (1288784, 57053, "SIGNATURE BANK"),
}


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _aware(value: datetime) -> datetime:
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("FDIC evidence observation time is invalid")
    return value.astimezone(UTC)


def _content_checksum(
    ticker: str, cik: int, fdic_cert: int, raw_sha256: str, report_dates: tuple[str, ...]
) -> str:
    return hashlib.sha256(
        _canonical(
            {
                "schema_version": 1,
                "ticker": ticker,
                "cik": cik,
                "fdic_cert": fdic_cert,
                "raw_sha256": raw_sha256,
                "report_dates": report_dates,
            }
        )
    ).hexdigest()


@dataclass(frozen=True, slots=True)
class FdicBankFindEvidence:
    ticker: str
    cik: int
    fdic_cert: int
    city: str
    state: str
    source_url: str
    observed_at: datetime
    report_dates: tuple[str, ...]
    raw: bytes
    raw_sha256: str
    content_checksum: str
    first_public_at: None = None
    point_in_time_qualified: bool = False
    issuer_equivalence_qualified: bool = False


class FdicBankFindProvider:
    """Fetch one complete certificate history, rejecting ambiguous identities."""

    def __init__(self, *, transport: httpx.BaseTransport | None = None) -> None:
        self.transport = transport

    def acquire(
        self, reference: FDICBankReference, *, observed_at: datetime
    ) -> FdicBankFindEvidence:
        if not isinstance(reference, FDICBankReference):
            raise ValueError("FDIC evidence bank reference is invalid")
        timestamp = _aware(observed_at)
        expected = _EXPECTED_BANKS.get(reference.ticker)
        if expected is None or (reference.cik, reference.fdic_cert) != expected[:2]:
            raise ValueError("FDIC evidence bank reference is invalid")
        with httpx.Client(
            timeout=30,
            transport=self.transport,
            headers={"User-Agent": "Northstar/1.0 private-research contact via app settings"},
        ) as client:
            try:
                response = client.get(
                    "https://api.fdic.gov/banks/financials",
                    params={
                        "filters": f"CERT:{reference.fdic_cert}",
                        "sort_by": "REPDTE",
                        "sort_order": "ASC",
                        "limit": _MAX_RECORDS,
                        "format": "json",
                    },
                )
                response.raise_for_status()
            except httpx.HTTPError as error:
                raise ValueError("FDIC evidence source is unavailable") from error
        raw = response.content
        if not raw or len(raw) > _MAX_RAW_BYTES:
            raise ValueError("FDIC evidence response size is invalid")
        try:
            payload = json.loads(raw)
            rows = payload["data"]
            total = payload["meta"]["total"]
        except (TypeError, KeyError, ValueError, UnicodeError, json.JSONDecodeError) as error:
            raise ValueError("FDIC evidence response is invalid") from error
        if (
            type(total) is not int
            or type(rows) is not list
            or not rows
            or len(rows) != total
            or len(rows) > _MAX_RECORDS
        ):
            raise ValueError("FDIC evidence history is incomplete")
        report_dates: list[str] = []
        for item in rows:
            if not isinstance(item, dict) or not isinstance(item.get("data"), dict):
                raise ValueError("FDIC evidence row is invalid")
            row = item["data"]
            raw_date = row.get("REPDTE")
            if type(raw_date) is not str or re.fullmatch(r"\d{8}", raw_date) is None:
                raise ValueError("FDIC evidence report date is invalid")
            try:
                date = datetime.strptime(raw_date, "%Y%m%d").date()
            except ValueError as error:
                raise ValueError("FDIC evidence report date is invalid") from error
            if (
                date.strftime("%Y%m%d") != raw_date
                or (date.month, date.day) not in {(3, 31), (6, 30), (9, 30), (12, 31)}
                or type(row.get("CERT")) is not int
                or row["CERT"] != reference.fdic_cert
                or row.get("ID") != f"{reference.fdic_cert}_{raw_date}"
                or str(row.get("NAME", "")).upper() != expected[2]
                or str(row.get("CITY", "")).upper() != reference.city.upper()
                or str(row.get("STALP", "")).upper() != reference.state.upper()
            ):
                raise ValueError("FDIC evidence bank identity is invalid")
            report_dates.append(date.isoformat())
        if len(set(report_dates)) != len(report_dates):
            raise ValueError("FDIC evidence report dates are duplicated")
        dates = tuple(sorted(report_dates))
        raw_sha256 = hashlib.sha256(raw).hexdigest()
        checksum = _content_checksum(
            reference.ticker, reference.cik, reference.fdic_cert, raw_sha256, dates
        )
        return FdicBankFindEvidence(
            ticker=reference.ticker,
            cik=reference.cik,
            fdic_cert=reference.fdic_cert,
            city=reference.city,
            state=reference.state,
            source_url=str(response.request.url),
            observed_at=timestamp,
            report_dates=dates,
            raw=raw,
            raw_sha256=raw_sha256,
            content_checksum=checksum,
        )


class FdicBankFindEvidenceStore:
    """Immutable raw receipt; publication requires an independently checked grant."""

    def __init__(self, runtime_root: Path) -> None:
        self.runtime_root = _secure_directory(runtime_root)
        self.root = _secure_directory(self.runtime_root / "fdic-evidence")

    @staticmethod
    def _manifest(bundle: FdicBankFindEvidence, authority_checksum: str) -> dict[str, object]:
        return {
            "schema_version": 1,
            "ticker": bundle.ticker,
            "cik": bundle.cik,
            "fdic_cert": bundle.fdic_cert,
            "city": bundle.city,
            "state": bundle.state,
            "source_url": bundle.source_url,
            "observed_at": bundle.observed_at.isoformat(),
            "report_dates": list(bundle.report_dates),
            "raw_sha256": bundle.raw_sha256,
            "content_checksum": bundle.content_checksum,
            "authority_document_checksum": authority_checksum,
            "first_public_at": None,
            "point_in_time_qualified": False,
            "issuer_equivalence_qualified": False,
        }

    @staticmethod
    def _check_bundle(bundle: FdicBankFindEvidence) -> None:
        if (
            not isinstance(bundle, FdicBankFindEvidence)
            or not bundle.raw
            or len(bundle.raw) > _MAX_RAW_BYTES
            or _SHA256.fullmatch(bundle.content_checksum) is None
            or _SHA256.fullmatch(bundle.raw_sha256) is None
            or hashlib.sha256(bundle.raw).hexdigest() != bundle.raw_sha256
            or bundle.content_checksum
            != _content_checksum(
                bundle.ticker,
                bundle.cik,
                bundle.fdic_cert,
                bundle.raw_sha256,
                bundle.report_dates,
            )
            or bundle.first_public_at is not None
            or bundle.point_in_time_qualified is not False
            or bundle.issuer_equivalence_qualified is not False
        ):
            raise ValueError("FDIC evidence integrity validation failed")

    def publish(
        self,
        bundle: FdicBankFindEvidence,
        *,
        allow_raw_storage: bool,
        authority_checksum: str,
    ) -> Path:
        if allow_raw_storage is not True:
            raise PermissionError("FDIC raw-storage authority is required")
        if type(authority_checksum) is not str or _SHA256.fullmatch(authority_checksum) is None:
            raise PermissionError("FDIC raw-storage authority is required")
        self._check_bundle(bundle)
        relative = Path("fdic-evidence") / bundle.content_checksum
        destination = self.runtime_root / relative
        if destination.exists() or destination.is_symlink():
            self.verify(bundle, authority_checksum=authority_checksum)
            return relative
        staging = self.root / f".{bundle.content_checksum}.staging-{uuid4().hex}"
        _require_directory(self.root)
        os.mkdir(staging, 0o700)
        try:
            _write(staging / "raw.json", bundle.raw)
            _write(
                staging / "manifest.json", _canonical(self._manifest(bundle, authority_checksum))
            )
            _fsync_directory(staging)
            os.replace(staging, destination)
            _fsync_directory(self.root)
            self.verify(bundle, authority_checksum=authority_checksum)
            return relative
        finally:
            _cleanup(staging)

    def verify(self, bundle: FdicBankFindEvidence, *, authority_checksum: str) -> Path:
        self._check_bundle(bundle)
        relative = Path("fdic-evidence") / bundle.content_checksum
        stored = self.load(bundle.content_checksum)
        expected = self._manifest(bundle, authority_checksum)
        # Identical official bytes have a stable receipt. Keep the original
        # observation timestamp instead of rewriting it on a later retry.
        expected["observed_at"] = stored["observed_at"]
        if stored != expected:
            raise ValueError("FDIC evidence integrity validation failed")
        return relative

    def load(self, content_checksum: str) -> dict[str, object]:
        if type(content_checksum) is not str or _SHA256.fullmatch(content_checksum) is None:
            raise ValueError("FDIC evidence integrity validation failed")
        root = self.root / content_checksum
        _require_directory(root)
        try:
            manifest = json.loads(_read(root / "manifest.json", 64 * 1024))
            raw = _read(root / "raw.json", _MAX_RAW_BYTES)
        except (OSError, TypeError, ValueError, json.JSONDecodeError) as error:
            raise ValueError("FDIC evidence integrity validation failed") from error
        expected_keys = {
            "schema_version",
            "ticker",
            "cik",
            "fdic_cert",
            "city",
            "state",
            "source_url",
            "observed_at",
            "report_dates",
            "raw_sha256",
            "content_checksum",
            "authority_document_checksum",
            "first_public_at",
            "point_in_time_qualified",
            "issuer_equivalence_qualified",
        }
        if (
            not isinstance(manifest, dict)
            or set(manifest) != expected_keys
            or type(manifest.get("report_dates")) is not list
            or not manifest["report_dates"]
            or not all(type(value) is str for value in manifest["report_dates"])
            or type(manifest.get("ticker")) is not str
            or type(manifest.get("cik")) is not int
            or type(manifest.get("fdic_cert")) is not int
            or type(manifest.get("raw_sha256")) is not str
            or type(manifest.get("observed_at")) is not str
        ):
            raise ValueError("FDIC evidence integrity validation failed")
        try:
            _aware(datetime.fromisoformat(manifest["observed_at"]))
        except ValueError as error:
            raise ValueError("FDIC evidence integrity validation failed") from error
        if (
            manifest.get("schema_version") != 1
            or manifest.get("content_checksum") != content_checksum
            or type(manifest.get("authority_document_checksum")) is not str
            or _SHA256.fullmatch(manifest["authority_document_checksum"]) is None
            or manifest.get("raw_sha256") != hashlib.sha256(raw).hexdigest()
            or manifest.get("content_checksum")
            != _content_checksum(
                manifest.get("ticker"),
                manifest.get("cik"),
                manifest.get("fdic_cert"),
                manifest.get("raw_sha256"),
                tuple(manifest.get("report_dates", ())),
            )
            or manifest.get("first_public_at") is not None
            or manifest.get("point_in_time_qualified") is not False
            or manifest.get("issuer_equivalence_qualified") is not False
        ):
            raise ValueError("FDIC evidence integrity validation failed")
        return manifest


__all__ = ["FdicBankFindEvidence", "FdicBankFindEvidenceStore", "FdicBankFindProvider"]

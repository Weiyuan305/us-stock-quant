"""Original public FDIC 10-K/10-Q attachments, kept separate from factor inputs.

An attachment's creation/update timestamps are not interchangeable with a
Call Report submission or a fiscal quarter end. PDF financial facts and the
public-posting rule must be reconciled before a historical factor uses them.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import uuid4

import httpx

from us_stock_quant.application.bank_reporting_sources_v2 import (
    FDICBankReference,
    fdic_reporting_reference,
)
from us_stock_quant.infrastructure.sec_evidence_store import (
    _cleanup,
    _fsync_directory,
    _read,
    _require_directory,
    _secure_directory,
    _write,
)

_BASE = "https://securitiesfilings.fdicconnect.fdic.gov/api/instflng"
_MAX_BYTES = 32 * 1024 * 1024
_SHA = re.compile(r"^[0-9a-f]{64}$")


def _canonical(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()


def _decode_json(raw: bytes) -> object:
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON field")
            result[key] = value
        return result

    def invalid_constant(value):
        raise ValueError("non-finite JSON value")

    return json.loads(raw, object_pairs_hook=unique, parse_constant=invalid_constant)


def _strict_json(raw: bytes) -> dict:
    result = _decode_json(raw)
    if type(result) is not dict:
        raise ValueError("JSON object is required")
    return result


def _hash(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _time(value: object) -> datetime:
    if type(value) is not str:
        raise ValueError("FDIC original timestamp is absent")
    try:
        result = datetime.fromisoformat(value)
        if result.tzinfo is None or result.utcoffset() is None:
            raise ValueError("timezone absent")
        return result.astimezone(UTC)
    except ValueError as error:
        raise ValueError("FDIC original timestamp has no verified timezone") from error


def _attachment(reference: FDICBankReference, filing_id: int, metadata: bytes) -> dict:
    try:
        if reference != fdic_reporting_reference(reference.ticker):
            raise ValueError("unregistered identity")
        if (
            type(filing_id) is not int
            or filing_id <= 0
            or type(metadata) is not bytes
            or len(metadata) > _MAX_BYTES
        ):
            raise ValueError("invalid filing")
        item = _strict_json(metadata)
        form = item["instFlngForm"]
        if (
            type(item["instFlngId"]) is not int
            or item["instFlngId"] != filing_id
            or type(item["orgCertNum"]) is not int
            or item["orgCertNum"] != reference.fdic_cert
            or item["instFincLglName"].upper().strip()
            != ("FIRST REPUBLIC BANK" if reference.ticker == "FRC" else "SIGNATURE BANK")
            or item["locnIssrCtyNme"].upper().strip() != reference.city.upper()
            or item["locnIssrStAbbvNme"] != reference.state
            or item["instFlngCmpltCde"] != "S"
            or type(form["instFlngFormId"]) is not int
            or (form["instFlngFormId"], form["instFlngFormNme"])
            not in {(12, "Form 10-K~Annual Report"), (14, "Form 10-Q~Quarterly Report")}
        ):
            raise ValueError("identity/form disagrees")
        date.fromisoformat(item["instFyEndDte"])
        attachments = item["instFlngAtchList"]
        if type(attachments) is not list or any(type(a) is not dict for a in attachments):
            raise ValueError("attachments invalid")
        reports = [
            a
            for a in attachments
            if str(a.get("instFlngAtchOrglNme", "")).lower().endswith(".pdf")
            and a.get("instFlngAtchDnldInd") == "N"
            and a.get("instFlngAtchAmndCde") == "O"
        ]
        if len(reports) != 1:
            raise ValueError("original public PDF absent or ambiguous")
        attachment = reports[0]
        if (
            type(attachment["instFlngId"]) is not int
            or attachment["instFlngId"] != filing_id
            or type(attachment["instFlngAtchId"]) is not int
            or attachment["instFlngAtchId"] <= 0
            or attachment["instFlngAtchStatCde"] != "S"
            or type(attachment["instFlngAtchSizeQty"]) is not int
            or not 0 < attachment["instFlngAtchSizeQty"] <= _MAX_BYTES
        ):
            raise ValueError("attachment identity or size disagrees")
        return attachment
    except (ValueError, TypeError, KeyError, AttributeError) as error:
        raise ValueError("FDIC original filing identity/metadata validation failed") from error


@dataclass(frozen=True, slots=True)
class FdicSecuritiesOriginal:
    reference: FDICBankReference
    filing_id: int
    attachment_id: int
    metadata: bytes
    pdf: bytes
    created_at: datetime
    modified_at: datetime
    observed_at: datetime
    content_checksum: str
    point_in_time_qualified: bool = False
    report_period_verified: bool = False


@dataclass(frozen=True, slots=True)
class FdicAnnualIndex:
    reference: FDICBankReference
    raw: bytes
    # Event dates select acquisition candidates only, never factor availability.
    candidates: tuple[tuple[int, date], ...]
    blocked: tuple[int, ...]


def parse_fdic_annual_index(reference: FDICBankReference, raw: bytes) -> FdicAnnualIndex:
    try:
        if (
            reference != fdic_reporting_reference(reference.ticker)
            or type(raw) is not bytes
            or len(raw) > _MAX_BYTES
        ):
            raise ValueError("index identity or size")
        rows = _decode_json(raw)
        if type(rows) is not list or not rows or len(rows) > 10000:
            raise ValueError("index shape")
        seen = set()
        candidates = []
        blocked = []
        for row in rows:
            identity = row["instFlngId"]
            if (
                type(identity) is not int
                or identity <= 0
                or identity in seen
                or type(row["orgCertNum"]) is not int
                or row["orgCertNum"] != reference.fdic_cert
            ):
                raise ValueError("index bank/filing identity")
            seen.add(identity)
            form = row["instFlngForm"]
            if type(form["instFlngFormId"]) is not int:
                raise ValueError("index form identity")
            if form["instFlngFormId"] != 12:
                continue
            try:
                _attachment(reference, identity, _canonical(row))
                event = date.fromisoformat(row["instFlngEvtCausDttm"])
                candidates.append((identity, event))
            except (ValueError, TypeError, KeyError):
                blocked.append(identity)
        return FdicAnnualIndex(reference, raw, tuple(sorted(candidates)), tuple(sorted(blocked)))
    except (ValueError, TypeError, KeyError, AttributeError) as error:
        raise ValueError("FDIC annual index validation failed") from error


def _identity(evidence: FdicSecuritiesOriginal) -> dict:
    ref = evidence.reference
    return {
        "schema_version": 1,
        "ticker": ref.ticker,
        "cik": ref.cik,
        "fdic_cert": ref.fdic_cert,
        "filing_id": evidence.filing_id,
        "attachment_id": evidence.attachment_id,
        "metadata_url": f"{_BASE}/{evidence.filing_id}",
        "pdf_url": f"{_BASE}/{evidence.filing_id}/attachment/{evidence.attachment_id}",
        "metadata_sha256": _hash(evidence.metadata),
        "pdf_sha256": _hash(evidence.pdf),
        "created_at": evidence.created_at.isoformat(),
        "modified_at": evidence.modified_at.isoformat(),
        "point_in_time_qualified": False,
        "report_period_verified": False,
        "attachment_kind": "original",
        "financial_facts_reconciled": False,
    }


def _build(reference, filing_id, metadata, pdf, observed_at) -> FdicSecuritiesOriginal:
    attachment = _attachment(reference, filing_id, metadata)
    created = _time(attachment["instFlngAtchCrteDttm"])
    added = _time(attachment["sysAddRecDttm"])
    modified = _time(attachment["sysLstActDttm"])
    if (
        type(pdf) is not bytes
        or not pdf.startswith(b"%PDF-")
        or len(pdf) != attachment["instFlngAtchSizeQty"]
        or type(observed_at) is not datetime
        or observed_at.tzinfo is None
        or observed_at.utcoffset() is None
        or modified < created
        or added < created
        or max(added, modified) > observed_at
    ):
        raise ValueError("FDIC original PDF/version time validation failed")
    evidence = FdicSecuritiesOriginal(
        reference,
        filing_id,
        attachment["instFlngAtchId"],
        metadata,
        pdf,
        created,
        max(added, modified),
        observed_at.astimezone(UTC),
        "",
    )
    return replace(evidence, content_checksum=_hash(_canonical(_identity(evidence))))


class FdicSecuritiesProvider:
    def __init__(self, *, transport: httpx.BaseTransport | None = None) -> None:
        self.transport = transport

    def _get(self, url: str) -> bytes:
        with httpx.Client(timeout=40, follow_redirects=False, transport=self.transport) as client:
            with client.stream("GET", url) as response:
                response.raise_for_status()
                raw = bytearray()
                for chunk in response.iter_bytes():
                    if len(raw) + len(chunk) > _MAX_BYTES:
                        raise ValueError("FDIC original response size is invalid")
                    raw.extend(chunk)
        return bytes(raw)

    def acquire(
        self, reference: FDICBankReference, filing_id: int, *, observed_at: datetime
    ) -> FdicSecuritiesOriginal:
        if (
            not isinstance(reference, FDICBankReference)
            or reference != fdic_reporting_reference(reference.ticker)
            or type(filing_id) is not int
            or filing_id <= 0
        ):
            raise ValueError("FDIC original bank/filing identity is invalid")
        metadata = self._get(f"{_BASE}/{filing_id}")
        attachment = _attachment(reference, filing_id, metadata)
        pdf = self._get(f"{_BASE}/{filing_id}/attachment/{attachment['instFlngAtchId']}")
        return _build(reference, filing_id, metadata, pdf, observed_at)

    def annual_index(self, reference: FDICBankReference) -> FdicAnnualIndex:
        if not isinstance(reference, FDICBankReference) or reference != fdic_reporting_reference(
            reference.ticker
        ):
            raise ValueError("FDIC annual index identity is invalid")
        return parse_fdic_annual_index(reference, self._get(f"{_BASE}/cert/{reference.fdic_cert}"))


class FdicSecuritiesOriginalStore:
    def __init__(self, runtime_root: Path) -> None:
        self.runtime = _secure_directory(runtime_root)
        self.root = _secure_directory(self.runtime / "fdic-securities-evidence")

    @staticmethod
    def _validate(evidence):
        if (
            not isinstance(evidence, FdicSecuritiesOriginal)
            or evidence.point_in_time_qualified is not False
            or evidence.report_period_verified is not False
            or _build(
                evidence.reference,
                evidence.filing_id,
                evidence.metadata,
                evidence.pdf,
                evidence.observed_at,
            )
            != evidence
        ):
            raise ValueError("FDIC original evidence integrity validation failed")

    @staticmethod
    def _manifest(evidence, authority):
        return {
            **_identity(evidence),
            "content_checksum": evidence.content_checksum,
            "observed_at": evidence.observed_at.isoformat(),
            "authority_document_checksum": authority,
            "authority_requirement": "fdic_bankfind/bank_call_reports",
        }

    def publish(self, evidence, *, authority_checksum: str, allow_raw_storage: bool) -> Path:
        if (
            allow_raw_storage is not True
            or type(authority_checksum) is not str
            or _SHA.fullmatch(authority_checksum) is None
        ):
            raise PermissionError("FDIC original raw-storage authority is required")
        self._validate(evidence)
        relative = Path("fdic-securities-evidence") / evidence.content_checksum
        destination = self.runtime / relative
        if not destination.exists() and not destination.is_symlink():
            staging = self.root / f".{evidence.content_checksum}.staging-{uuid4().hex}"
            _require_directory(self.root)
            os.mkdir(staging, 0o700)
            try:
                _write(staging / "metadata.json", evidence.metadata)
                _write(staging / "report.pdf", evidence.pdf)
                _write(
                    staging / "manifest.json",
                    _canonical(self._manifest(evidence, authority_checksum)),
                )
                _fsync_directory(staging)
                os.replace(staging, destination)
                _fsync_directory(self.root)
            finally:
                _cleanup(staging)
        stored, manifest = self._load(evidence.content_checksum)
        expected = self._manifest(evidence, authority_checksum)
        expected["observed_at"] = stored.observed_at.isoformat()
        if _canonical(expected) != _canonical(manifest):
            raise ValueError("FDIC original evidence integrity validation failed")
        return relative

    def _load(self, checksum: str):
        if type(checksum) is not str or _SHA.fullmatch(checksum) is None:
            raise ValueError("FDIC original evidence integrity validation failed")
        try:
            root = self.root / checksum
            _require_directory(root)
            manifest = _strict_json(_read(root / "manifest.json", 64 * 1024))
            authority = manifest["authority_document_checksum"]
            evidence = _build(
                fdic_reporting_reference(manifest["ticker"]),
                manifest["filing_id"],
                _read(root / "metadata.json", _MAX_BYTES),
                _read(root / "report.pdf", _MAX_BYTES),
                datetime.fromisoformat(manifest["observed_at"]),
            )
            if (
                type(authority) is not str
                or _SHA.fullmatch(authority) is None
                or evidence.content_checksum != checksum
                or _canonical(manifest) != _canonical(self._manifest(evidence, authority))
            ):
                raise ValueError("manifest disagrees")
            return evidence, manifest
        except (OSError, ValueError, TypeError, AttributeError, KeyError) as error:
            raise ValueError("FDIC original evidence integrity validation failed") from error

    def load(self, checksum: str) -> FdicSecuritiesOriginal:
        return self._load(checksum)[0]


__all__ = [
    "FdicAnnualIndex",
    "FdicSecuritiesOriginal",
    "FdicSecuritiesOriginalStore",
    "FdicSecuritiesProvider",
    "parse_fdic_annual_index",
]

"""Verified, current-vintage FFIEC bank reports. Not historical PIT factor inputs.

Public PWS exposes a submission timestamp with no documented timezone and no
as-of/revision selector for the facsimile. Neither can certify original-vintage
availability. Keeping these receipts separate prevents revision look-ahead.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import uuid4
from xml.etree import ElementTree

from us_stock_quant.application.bank_reporting_sources_v2 import FDICBankReference
from us_stock_quant.infrastructure.ffiec_pws_provider import FfiecPublicResponse
from us_stock_quant.infrastructure.sec_evidence_store import (
    _cleanup,
    _fsync_directory,
    _read,
    _require_directory,
    _secure_directory,
    _write,
)

_XBRLI = "http://www.xbrl.org/2003/instance"
_CONCEPTS = "https://www.cdr.ffiec.gov/xbrl/call/concepts"
_MAX_BYTES = 8 * 1024 * 1024
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_BANKS = {
    "FRC": (1132979, 59017, "FIRST REPUBLIC BANK", "SAN FRANCISCO", "CA"),
    "SBNY": (1288784, 57053, "SIGNATURE BANK", "NEW YORK", "NY"),
}
_FILES = ("panel.json", "submissions.json", "facsimile.json")


def _canonical(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()


def _hash(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _normalized(value: object) -> str:
    return " ".join(value.upper().split()) if type(value) is str else ""


@dataclass(frozen=True, slots=True)
class FfiecBankEvidence:
    reference: FDICBankReference
    period: date
    id_rssd: int
    submitted_at_raw: str
    observed_at: datetime
    responses: tuple[FfiecPublicResponse, FfiecPublicResponse, FfiecPublicResponse]
    xml: bytes
    fact_count: int
    schema_refs: tuple[str, ...]
    content_checksum: str
    first_public_at: None = None
    point_in_time_qualified: bool = False
    revision_lineage_qualified: bool = False


def _public_parameters(
    response: FfiecPublicResponse, endpoint: str, expected: dict[str, str]
) -> None:
    if (
        not isinstance(response, FfiecPublicResponse)
        or response.endpoint != endpoint
        or response.parameters != tuple(sorted(expected.items()))
    ):
        raise ValueError("FFIEC public request parameters disagree")


def _xml_identity(raw: bytes, reference: FDICBankReference, period: date, rssd: int):
    if (
        not raw
        or len(raw) > _MAX_BYTES
        or b"\x00" in raw
        or b"<!DOCTYPE" in raw.upper()
        or b"<!ENTITY" in raw.upper()
    ):
        raise ValueError("FFIEC XBRL size or DTD is invalid")
    try:
        root = ElementTree.fromstring(raw)
    except ElementTree.ParseError as error:
        raise ValueError("FFIEC XBRL is invalid XML") from error
    if root.tag != f"{{{_XBRLI}}}xbrl":
        raise ValueError("FFIEC XBRL root is invalid")
    contexts = {}
    for context in root.findall(f"{{{_XBRLI}}}context"):
        identity = context.get("id")
        identifiers = context.findall(f"{{{_XBRLI}}}entity/{{{_XBRLI}}}identifier")
        if (
            not identity
            or identity in contexts
            or len(identifiers) != 1
            or identifiers[0].get("scheme")
            not in {"https://www.cdr.ffiec.gov/cdr", "http://www.cdr.ffiec.gov/cdr"}
            or (identifiers[0].text or "").strip() != str(rssd)
        ):
            raise ValueError("FFIEC XBRL entity disagrees")
        periods = context.findall(f"{{{_XBRLI}}}period")
        if len(periods) != 1:
            raise ValueError("FFIEC XBRL period is invalid")
        values = {child.tag.rsplit("}", 1)[-1]: child.text for child in periods[0]}
        if len(values) != len(periods[0]):
            raise ValueError("FFIEC XBRL period has duplicate fields")
        try:
            if set(values) == {"instant"}:
                end = date.fromisoformat(values["instant"] or "")
            elif set(values) == {"startDate", "endDate"}:
                start = date.fromisoformat(values["startDate"] or "")
                end = date.fromisoformat(values["endDate"] or "")
                if start != date(period.year, 1, 1):
                    raise ValueError("not YTD")
            else:
                raise ValueError("ambiguous period")
        except ValueError as error:
            raise ValueError("FFIEC XBRL period is invalid") from error
        if end != period:
            raise ValueError("FFIEC XBRL period disagrees")
        contexts[identity] = end
    if not contexts:
        raise ValueError("FFIEC XBRL contexts are absent")
    facts = [item for item in root if item.tag.startswith(f"{{{_CONCEPTS}}}")]
    if not facts or any(item.get("contextRef") not in contexts for item in facts):
        raise ValueError("FFIEC XBRL fact context is invalid")
    expected = _BANKS[reference.ticker]
    for tag, value in {
        "RSSD9050": str(reference.fdic_cert),
        "RSSD9017": expected[2],
        "RSSD9130": expected[3],
        "RSSD9200": expected[4],
    }.items():
        found = [_normalized(item.text) for item in facts if item.tag == f"{{{_CONCEPTS}}}{tag}"]
        if found != [value]:
            raise ValueError("FFIEC XBRL bank identity disagrees")
    schemas = tuple(
        sorted(
            item.get("{http://www.w3.org/1999/xlink}href", "")
            for item in root.findall("{http://www.xbrl.org/2003/linkbase}schemaRef")
        )
    )
    return len(facts), schemas


def _identity(evidence: FfiecBankEvidence) -> dict[str, object]:
    ref = evidence.reference
    return {
        "schema_version": 1,
        "ticker": ref.ticker,
        "cik": ref.cik,
        "fdic_cert": ref.fdic_cert,
        "city": ref.city,
        "state": ref.state,
        "reference_url": ref.source_url,
        "period": evidence.period.isoformat(),
        "id_rssd": evidence.id_rssd,
        "submitted_at_raw": evidence.submitted_at_raw,
        "responses": [
            {
                "filename": filename,
                "endpoint": response.endpoint,
                "parameters": dict(response.parameters),
                "sha256": _hash(response.raw),
            }
            for filename, response in zip(_FILES, evidence.responses, strict=True)
        ],
        "xml_sha256": _hash(evidence.xml),
        "fact_count": evidence.fact_count,
        "schema_refs": list(evidence.schema_refs),
        "first_public_at": None,
        "point_in_time_qualified": False,
        "revision_lineage_qualified": False,
        "vintage": "current_at_observation",
        "submission_timezone": None,
        "issuer_equivalence_qualified": False,
    }


def build_ffiec_bank_evidence(
    reference: FDICBankReference,
    period: date,
    panel: FfiecPublicResponse,
    submissions: FfiecPublicResponse,
    facsimile: FfiecPublicResponse,
    *,
    observed_at: datetime,
) -> FfiecBankEvidence:
    expected = _BANKS.get(reference.ticker) if isinstance(reference, FDICBankReference) else None
    if (
        expected is None
        or type(reference.cik) is not int
        or type(reference.fdic_cert) is not int
        or (reference.cik, reference.fdic_cert, _normalized(reference.city), reference.state)
        != (expected[0], expected[1], expected[3], expected[4])
        or type(period) is not date
        or (period.month, period.day) not in {(3, 31), (6, 30), (9, 30), (12, 31)}
        or type(observed_at) is not datetime
        or observed_at.tzinfo is None
        or observed_at.utcoffset() is None
        or period > observed_at.date()
    ):
        raise ValueError("FFIEC bank reference or observation time is invalid")
    common = {"dataSeries": "Call", "reportingPeriodEndDate": period.strftime("%m/%d/%Y")}
    _public_parameters(panel, "RetrievePanelOfReporters", common)
    _public_parameters(
        submissions,
        "RetrieveFilersSubmissionDateTime",
        {**common, "lastUpdateDateTime": period.strftime("%m/%d/%Y")},
    )
    _public_parameters(
        facsimile,
        "RetrieveFacsimile",
        {
            **common,
            "fiIdType": "FDICCertNumber",
            "fiId": str(reference.fdic_cert),
            "facsimileFormat": "XBRL",
        },
    )
    rows = panel.payload()
    if type(rows) is not list or any(type(row) is not dict for row in rows):
        raise ValueError("FFIEC reporter panel is invalid")
    selected = [row for row in rows if row.get("FDICCertNumber") == reference.fdic_cert]
    if len(selected) != 1:
        raise ValueError("FFIEC bank certificate is absent or ambiguous")
    row = selected[0]
    rssd = row.get("ID_RSSD")
    if (
        type(rssd) is not int
        or rssd <= 0
        or type(row.get("FDICCertNumber")) is not int
        or row.get("HasFiledForReportingPeriod") is not True
        or _normalized(row.get("Name")) != expected[2]
        or _normalized(row.get("City")) != expected[3]
        or row.get("State") != expected[4]
        or sum(item.get("ID_RSSD") == rssd for item in rows) != 1
    ):
        raise ValueError("FFIEC reporter identity disagrees or report is unfiled")
    rows = submissions.payload()
    if type(rows) is not list or any(type(row) is not dict for row in rows):
        raise ValueError("FFIEC submissions are invalid")
    selected = [row for row in rows if row.get("ID_RSSD") == rssd]
    if (
        len(selected) != 1
        or type(selected[0].get("ID_RSSD")) is not int
        or type(selected[0].get("DateTime")) is not str
    ):
        raise ValueError("FFIEC submission is absent or ambiguous")
    submitted = selected[0]["DateTime"]
    try:
        naive_time = datetime.strptime(submitted, "%m/%d/%Y %I:%M:%S %p")
    except ValueError as error:
        raise ValueError("FFIEC submission time is invalid") from error
    if naive_time.date() <= period or naive_time.date() > observed_at.date():
        raise ValueError("FFIEC submission time is outside the observation range")
    encoded = facsimile.payload()
    if type(encoded) is not str:
        raise ValueError("FFIEC facsimile encoding is invalid")
    try:
        xml = base64.b64decode(encoded, validate=True)
    except ValueError as error:
        raise ValueError("FFIEC facsimile encoding is invalid") from error
    count, schemas = _xml_identity(xml, reference, period, rssd)
    provisional = FfiecBankEvidence(
        reference,
        period,
        rssd,
        submitted,
        observed_at.astimezone(UTC),
        (panel, submissions, facsimile),
        xml,
        count,
        schemas,
        "",
    )
    from dataclasses import replace

    return replace(provisional, content_checksum=_hash(_canonical(_identity(provisional))))


class FfiecBankEvidenceStore:
    def __init__(self, runtime_root: Path) -> None:
        self.runtime_root = _secure_directory(runtime_root)
        self.root = _secure_directory(self.runtime_root / "ffiec-evidence")

    @staticmethod
    def _validated(evidence: FfiecBankEvidence) -> None:
        try:
            rebuilt = build_ffiec_bank_evidence(
                evidence.reference,
                evidence.period,
                *evidence.responses,
                observed_at=evidence.observed_at,
            )
        except (TypeError, AttributeError, ValueError) as error:
            raise ValueError("FFIEC evidence integrity validation failed") from error
        if (
            rebuilt != evidence
            or evidence.point_in_time_qualified is not False
            or evidence.revision_lineage_qualified is not False
            or evidence.first_public_at is not None
        ):
            raise ValueError("FFIEC evidence integrity validation failed")

    @staticmethod
    def _manifest(evidence: FfiecBankEvidence, authority_checksum: str) -> dict[str, object]:
        return {
            **_identity(evidence),
            "content_checksum": evidence.content_checksum,
            "observed_at": evidence.observed_at.isoformat(),
            "authority_document_checksum": authority_checksum,
            "authority_requirement": "fdic_bankfind/bank_call_reports",
            "acquisition_source": "ffiec_pws",
        }

    def publish(
        self,
        evidence: FfiecBankEvidence,
        *,
        authority_checksum: str,
        allow_raw_storage: bool,
    ) -> Path:
        if (
            allow_raw_storage is not True
            or type(authority_checksum) is not str
            or _SHA256.fullmatch(authority_checksum) is None
        ):
            raise PermissionError("FFIEC bank-report raw-storage authority is required")
        self._validated(evidence)
        relative = Path("ffiec-evidence") / evidence.content_checksum
        destination = self.runtime_root / relative
        if destination.exists() or destination.is_symlink():
            return self.verify(evidence, authority_checksum=authority_checksum)
        _require_directory(self.root)
        staging = self.root / f".{evidence.content_checksum}.staging-{uuid4().hex}"
        os.mkdir(staging, 0o700)
        try:
            for filename, response in zip(_FILES, evidence.responses, strict=True):
                _write(staging / filename, response.raw)
            _write(staging / "report.xml", evidence.xml)
            _write(
                staging / "manifest.json", _canonical(self._manifest(evidence, authority_checksum))
            )
            _fsync_directory(staging)
            os.replace(staging, destination)
            _fsync_directory(self.root)
        finally:
            _cleanup(staging)
        return self.verify(evidence, authority_checksum=authority_checksum)

    def _load(self, checksum: str) -> tuple[FfiecBankEvidence, dict]:
        if type(checksum) is not str or _SHA256.fullmatch(checksum) is None:
            raise ValueError("FFIEC evidence integrity validation failed")
        root = self.root / checksum
        try:
            _require_directory(root)
            manifest = FfiecPublicResponse(
                "archive_manifest", (), _read(root / "manifest.json", 64 * 1024)
            ).payload()
            reference = FDICBankReference(
                manifest["ticker"],
                manifest["cik"],
                manifest["fdic_cert"],
                manifest["city"],
                manifest["state"],
                manifest["reference_url"],
            )
            captures = []
            for filename, response in zip(_FILES, manifest["responses"], strict=True):
                if response["filename"] != filename:
                    raise ValueError("filename disagrees")
                captures.append(
                    FfiecPublicResponse(
                        response["endpoint"],
                        tuple(sorted(response["parameters"].items())),
                        _read(root / filename, _MAX_BYTES),
                    )
                )
            evidence = build_ffiec_bank_evidence(
                reference,
                date.fromisoformat(manifest["period"]),
                *captures,
                observed_at=datetime.fromisoformat(manifest["observed_at"]),
            )
            authority = manifest["authority_document_checksum"]
            if (
                type(authority) is not str
                or _SHA256.fullmatch(authority) is None
                or evidence.content_checksum != checksum
                or _canonical(manifest) != _canonical(self._manifest(evidence, authority))
                or _read(root / "report.xml", _MAX_BYTES) != evidence.xml
            ):
                raise ValueError("manifest or XML disagrees")
            return evidence, manifest
        except (OSError, TypeError, KeyError, AttributeError, ValueError) as error:
            raise ValueError("FFIEC evidence integrity validation failed") from error

    def load(self, checksum: str) -> FfiecBankEvidence:
        return self._load(checksum)[0]

    def verify(self, evidence: FfiecBankEvidence, *, authority_checksum: str) -> Path:
        self._validated(evidence)
        stored, manifest = self._load(evidence.content_checksum)
        expected = self._manifest(evidence, authority_checksum)
        expected["observed_at"] = stored.observed_at.isoformat()
        if _canonical(expected) != _canonical(manifest):
            raise ValueError("FFIEC evidence integrity validation failed")
        return Path("ffiec-evidence") / evidence.content_checksum


__all__ = ["FfiecBankEvidence", "FfiecBankEvidenceStore", "build_ffiec_bank_evidence"]

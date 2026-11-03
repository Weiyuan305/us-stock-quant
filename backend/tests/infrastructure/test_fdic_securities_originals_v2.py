import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from us_stock_quant.application.bank_reporting_sources_v2 import fdic_reporting_reference
from us_stock_quant.infrastructure.fdic_securities_originals_v2 import (
    FdicSecuritiesOriginalStore,
    FdicSecuritiesProvider,
)

NOW = datetime(2026, 10, 9, tzinfo=UTC)
REFERENCE = fdic_reporting_reference("FRC")
PDF = b"%PDF-1.7\nfixture public report\n%%EOF"


def metadata():
    return {
        "instFlngId": 11265,
        "orgCertNum": 59017,
        "instFincLglName": "First Republic Bank",
        "locnIssrCtyNme": "SAN FRANCISCO",
        "locnIssrStAbbvNme": "CA",
        "instFlngCmpltCde": "S",
        "instFyEndDte": "2022-12-31",
        "instFlngForm": {"instFlngFormId": 12, "instFlngFormNme": "Form 10-K~Annual Report"},
        "sysAddRecDttm": "2023-02-28",
        "sysLstActDttm": "2023-02-28",
        "instFlngAtchList": [
            {
                "instFlngId": 11265,
                "instFlngAtchId": 1,
                "instFlngAtchAmndCde": "O",
                "instFlngAtchDnldInd": "N",
                "instFlngAtchStatCde": "S",
                "instFlngAtchOrglNme": "FRB 10-K 2022.pdf",
                "instFlngAtchSizeQty": len(PDF),
                "instFlngAtchCrteDttm": "2023-03-01T03:21:13.000+00:00",
                "sysAddRecDttm": "2023-03-01T03:21:13.000+00:00",
                "sysLstActDttm": "2023-02-28T22:23:22-05:00",
            }
        ],
    }


def acquire(payload=None, pdf=PDF):
    data = metadata() if payload is None else payload

    def respond(request):
        assert request.url.host == "securitiesfilings.fdicconnect.fdic.gov"
        if "/attachment/" in request.url.path:
            return httpx.Response(200, content=pdf)
        return httpx.Response(200, json=data)

    return FdicSecuritiesProvider(transport=httpx.MockTransport(respond)).acquire(
        REFERENCE,
        11265,
        observed_at=NOW,
    )


def test_keeps_full_timezone_and_original_attachment_without_claiming_parsed_factor_input():
    evidence = acquire()
    assert evidence.created_at == datetime(2023, 3, 1, 3, 21, 13, tzinfo=UTC)
    assert evidence.modified_at == datetime(2023, 3, 1, 3, 23, 22, tzinfo=UTC)
    assert evidence.pdf == PDF
    assert evidence.point_in_time_qualified is False
    assert evidence.report_period_verified is False


@pytest.mark.parametrize(
    "key,value",
    [
        ("orgCertNum", 58264),
        ("locnIssrCtyNme", "CHICAGO"),
        ("instFlngId", 11266),
        ("instFincLglName", "Another bank"),
        ("instFlngCmpltCde", "D"),
    ],
)
def test_rejects_wrong_bank_filing_or_draft(key, value):
    payload = metadata()
    payload[key] = value
    with pytest.raises(ValueError, match="FDIC original"):
        acquire(payload)


@pytest.mark.parametrize("key,value", [("orgCertNum", 59017.0), ("instFlngId", 11265.0)])
def test_rejects_coerced_numeric_identity(key, value):
    payload = metadata()
    payload[key] = value
    with pytest.raises(ValueError, match="FDIC original"):
        acquire(payload)


def test_rejects_duplicate_json_fields_even_when_last_value_matches():
    raw = (
        json.dumps(metadata())
        .replace('"orgCertNum": 59017', '"orgCertNum": 58264, "orgCertNum": 59017')
        .encode()
    )

    def respond(request):
        if "/attachment/" in request.url.path:
            return httpx.Response(200, content=PDF)
        return httpx.Response(200, content=raw)

    with pytest.raises(ValueError, match="FDIC original"):
        FdicSecuritiesProvider(transport=httpx.MockTransport(respond)).acquire(
            REFERENCE, 11265, observed_at=NOW
        )


@pytest.mark.parametrize(
    "key,value",
    [
        ("instFlngId", 11266),
        ("instFlngAtchDnldInd", "Y"),
        ("instFlngAtchAmndCde", "A"),
        ("instFlngAtchCrteDttm", "2023-03-01T03:21:13"),
        ("sysLstActDttm", None),
        ("instFlngAtchSizeQty", 1),
    ],
)
def test_rejects_mismatched_confidential_revised_or_unversioned_attachment(key, value):
    payload = metadata()
    payload["instFlngAtchList"][0][key] = value
    with pytest.raises(ValueError, match="FDIC original"):
        acquire(payload)


def test_rejects_html_error_page_or_ambiguous_primary_pdf():
    with pytest.raises(ValueError, match="FDIC original"):
        acquire(pdf=b"<html>error</html>")
    payload = metadata()
    payload["instFlngAtchList"] *= 2
    with pytest.raises(ValueError, match="FDIC original"):
        acquire(payload)


def test_storage_authority_idempotence_and_independent_reload(tmp_path: Path):
    evidence = acquire()
    store = FdicSecuritiesOriginalStore(tmp_path)
    with pytest.raises(PermissionError):
        store.publish(evidence, authority_checksum="a" * 64, allow_raw_storage=False)
    receipt = store.publish(evidence, authority_checksum="a" * 64, allow_raw_storage=True)
    assert store.load(receipt.name) == evidence
    later = replace(evidence, observed_at=datetime(2026, 10, 10, tzinfo=UTC))
    assert store.publish(later, authority_checksum="a" * 64, allow_raw_storage=True) == receipt
    manifest = json.loads((tmp_path / receipt / "manifest.json").read_bytes())
    assert manifest["point_in_time_qualified"] is False


@pytest.mark.parametrize("file", ["metadata.json", "report.pdf", "manifest.json"])
def test_tampering_is_not_accepted(tmp_path: Path, file):
    store = FdicSecuritiesOriginalStore(tmp_path)
    receipt = store.publish(acquire(), authority_checksum="a" * 64, allow_raw_storage=True)
    (tmp_path / receipt / file).write_bytes(b"{}")
    with pytest.raises(ValueError, match="FDIC original"):
        store.load(receipt.name)


@pytest.mark.parametrize("field", ["point_in_time_qualified", "report_period_verified"])
def test_numeric_flags_cannot_replace_false_in_manifest(tmp_path: Path, field):
    store = FdicSecuritiesOriginalStore(tmp_path)
    receipt = store.publish(acquire(), authority_checksum="a" * 64, allow_raw_storage=True)
    path = tmp_path / receipt / "manifest.json"
    payload = json.loads(path.read_bytes())
    payload[field] = 0
    path.write_bytes(json.dumps(payload).encode())
    with pytest.raises(ValueError, match="FDIC original"):
        store.load(receipt.name)


@pytest.mark.parametrize("field", ["point_in_time_qualified", "report_period_verified"])
def test_numeric_flags_cannot_replace_false_in_evidence(tmp_path: Path, field):
    store = FdicSecuritiesOriginalStore(tmp_path)
    evidence = replace(acquire(), **{field: 0})
    with pytest.raises(ValueError, match="FDIC original"):
        store.publish(evidence, authority_checksum="a" * 64, allow_raw_storage=True)

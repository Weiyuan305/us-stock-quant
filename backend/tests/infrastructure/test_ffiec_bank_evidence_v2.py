import base64
import json
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from us_stock_quant.application.bank_reporting_sources_v2 import FDICBankReference
from us_stock_quant.infrastructure.ffiec_bank_evidence_v2 import (
    FfiecBankEvidenceStore,
    build_ffiec_bank_evidence,
)
from us_stock_quant.infrastructure.ffiec_pws_provider import (
    FfiecPublicResponse,
    FfiecPwsProvider,
)

REFERENCE = FDICBankReference(
    "SBNY", 1288784, 57053, "New York", "NY", "https://www.fdic.gov/bank-failures/failed-bank-list"
)
PERIOD = date(2022, 12, 31)
NOW = datetime(2026, 10, 9, tzinfo=UTC)
AUTHORITY = "a" * 64


def xml(*, rssd: int = 2942690, period: str = "2022-12-31", cert: int = 57053) -> bytes:
    return f"""<?xml version="1.0" encoding="utf-8"?>
<xbrl xmlns="http://www.xbrl.org/2003/instance"
 xmlns:c="https://www.cdr.ffiec.gov/xbrl/call/concepts">
 <context id="instant"><entity><identifier scheme="https://www.cdr.ffiec.gov/cdr">{rssd}</identifier>
 </entity><period><instant>{period}</instant></period></context>
 <context id="duration"><entity><identifier scheme="https://www.cdr.ffiec.gov/cdr">{rssd}</identifier>
 </entity><period><startDate>2022-01-01</startDate><endDate>{period}</endDate></period></context>
 <c:RSSD9050 contextRef="instant">{cert}</c:RSSD9050>
 <c:RSSD9017 contextRef="instant">SIGNATURE BANK</c:RSSD9017>
 <c:RSSD9130 contextRef="instant">NEW YORK</c:RSSD9130>
 <c:RSSD9200 contextRef="instant">NY</c:RSSD9200>
 <c:RCON2170 contextRef="instant" unitRef="USD">110363650000</c:RCON2170>
</xbrl>""".encode()


def responses(*, xbrl: bytes | None = None, panel_changes: dict | None = None):
    common = {"dataSeries": "Call", "reportingPeriodEndDate": "12/31/2022"}

    def capture(endpoint: str, payload: object, **extra: str) -> FfiecPublicResponse:
        return FfiecPublicResponse(
            endpoint, tuple(sorted({**common, **extra}.items())), json.dumps(payload).encode()
        )

    panel = capture(
        "RetrievePanelOfReporters",
        [
            {
                "ID_RSSD": 2942690,
                "FDICCertNumber": 57053,
                "Name": "SIGNATURE BANK  ",
                "City": "NEW YORK  ",
                "State": "NY",
                "HasFiledForReportingPeriod": True,
                **(panel_changes or {}),
            }
        ],
    )
    submissions = capture(
        "RetrieveFilersSubmissionDateTime",
        [{"ID_RSSD": 2942690, "DateTime": "2/28/2023 1:12:02 PM"}],
        lastUpdateDateTime="12/31/2022",
    )
    facsimile = capture(
        "RetrieveFacsimile",
        base64.b64encode(xml() if xbrl is None else xbrl).decode(),
        fiIdType="FDICCertNumber",
        fiId="57053",
        facsimileFormat="XBRL",
    )
    return panel, submissions, facsimile


def bundle(**kwargs):
    return build_ffiec_bank_evidence(REFERENCE, PERIOD, *responses(**kwargs), observed_at=NOW)


def test_raw_capture_retains_official_parameters_but_not_authentication() -> None:
    provider = FfiecPwsProvider(
        "private-user",
        SecretStr("private-token"),
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=[])),
    )
    response = provider.reporter_panel_response(PERIOD)
    assert response.endpoint == "RetrievePanelOfReporters"
    assert dict(response.parameters) == {
        "dataSeries": "Call",
        "reportingPeriodEndDate": "12/31/2022",
    }
    assert "private" not in repr(response)


def test_real_base64_shape_and_bank_identity_do_not_establish_historical_availability() -> None:
    evidence = bundle()
    assert evidence.id_rssd == 2942690
    assert evidence.submitted_at_raw == "2/28/2023 1:12:02 PM"
    assert evidence.xml == xml()
    assert evidence.fact_count == 5
    assert evidence.first_public_at is None
    assert evidence.point_in_time_qualified is False
    assert evidence.revision_lineage_qualified is False


@pytest.mark.parametrize(
    "changes",
    [
        {"ID_RSSD": 123},
        {"FDICCertNumber": 58264},
        {"City": "CHICAGO"},
        {"State": "IL"},
        {"Name": "ANOTHER BANK"},
        {"HasFiledForReportingPeriod": False},
    ],
)
def test_rejects_wrong_bank_or_unfiled_period(changes: dict) -> None:
    with pytest.raises(ValueError, match="FFIEC"):
        bundle(panel_changes=changes)


@pytest.mark.parametrize(
    "xbrl",
    [
        xml(rssd=123),
        xml(cert=58264),
        xml(period="2021-12-31"),
        b"<broken>",
        b'<!DOCTYPE x [<!ENTITY x "unsafe">]><x/>',
        xml().replace(b'contextRef="instant"', b'contextRef="missing"'),
    ],
)
def test_rejects_mismatched_entity_period_or_unsafe_xml(xbrl: bytes) -> None:
    with pytest.raises(ValueError, match="FFIEC"):
        bundle(xbrl=xbrl)


@pytest.mark.parametrize(
    "payload",
    [
        [],
        [{"ID_RSSD": 2942690, "DateTime": "not a date"}],
        [{"ID_RSSD": 2942690, "DateTime": "2/28/2023 1:12:02 PM"}] * 2,
    ],
)
def test_requires_one_valid_submission_without_guessing_timezone(payload: object) -> None:
    panel, submissions, facsimile = responses()
    with pytest.raises(ValueError, match="FFIEC"):
        build_ffiec_bank_evidence(
            REFERENCE,
            PERIOD,
            panel,
            replace(submissions, raw=json.dumps(payload).encode()),
            facsimile,
            observed_at=NOW,
        )


def test_no_secret_headers_or_cross_period_response_is_accepted() -> None:
    panel, submissions, facsimile = responses()
    for parameters in [
        (*panel.parameters, ("Authentication", "secret")),
        (("dataSeries", "Call"), ("reportingPeriodEndDate", "09/30/2022")),
    ]:
        with pytest.raises(ValueError, match="FFIEC"):
            build_ffiec_bank_evidence(
                REFERENCE,
                PERIOD,
                replace(panel, parameters=parameters),
                submissions,
                facsimile,
                observed_at=NOW,
            )


def test_receipt_is_immutable_reloadable_and_idempotent(tmp_path: Path) -> None:
    store = FfiecBankEvidenceStore(tmp_path)
    evidence = bundle()
    receipt = store.publish(evidence, authority_checksum=AUTHORITY, allow_raw_storage=True)
    assert store.verify(evidence, authority_checksum=AUTHORITY) == receipt
    assert store.load(evidence.content_checksum).xml == evidence.xml
    later = replace(evidence, observed_at=datetime(2026, 10, 10, tzinfo=UTC))
    assert store.publish(later, authority_checksum=AUTHORITY, allow_raw_storage=True) == receipt
    assert store.load(evidence.content_checksum).observed_at == NOW
    manifest = json.loads((tmp_path / receipt / "manifest.json").read_bytes())
    assert manifest["point_in_time_qualified"] is False
    assert "private" not in json.dumps(manifest)


@pytest.mark.parametrize(
    "filename", ["panel.json", "submissions.json", "facsimile.json", "report.xml", "manifest.json"]
)
def test_detects_every_archived_file_tampering(tmp_path: Path, filename: str) -> None:
    store = FfiecBankEvidenceStore(tmp_path)
    evidence = bundle()
    receipt = store.publish(evidence, authority_checksum=AUTHORITY, allow_raw_storage=True)
    (tmp_path / receipt / filename).write_bytes(b"{}")
    with pytest.raises(ValueError, match="FFIEC"):
        store.verify(evidence, authority_checksum=AUTHORITY)


def test_refuses_ungranted_storage_and_forged_qualification(tmp_path: Path) -> None:
    store = FfiecBankEvidenceStore(tmp_path)
    with pytest.raises(PermissionError):
        store.publish(bundle(), authority_checksum=AUTHORITY, allow_raw_storage=False)
    with pytest.raises(ValueError, match="FFIEC"):
        store.publish(
            replace(bundle(), point_in_time_qualified=True),
            authority_checksum=AUTHORITY,
            allow_raw_storage=True,
        )


def test_refuses_symlink_receipt(tmp_path: Path) -> None:
    store = FfiecBankEvidenceStore(tmp_path)
    evidence = bundle()
    external = tmp_path / "elsewhere"
    external.mkdir()
    (tmp_path / "ffiec-evidence" / evidence.content_checksum).symlink_to(external)
    with pytest.raises((ValueError, OSError)):
        store.publish(evidence, authority_checksum=AUTHORITY, allow_raw_storage=True)


def test_real_client_to_archive_flow_uses_grant_and_reloads_exact_raw_bytes(tmp_path: Path) -> None:
    from us_stock_quant.application.ffiec_archive_v2 import archive_ffiec_bank_period

    captures = {response.endpoint: response for response in responses()}
    seen = []

    def respond(request):
        seen.append(request.url.path.rsplit("/", 1)[-1])
        return httpx.Response(200, content=captures[seen[-1]].raw)

    class Onboarding:
        def status(self):
            return (
                {
                    "requirement_id": "fdic_bankfind/bank_call_reports",
                    "provider": "fdic_bankfind",
                    "confirmed_until": datetime(2027, 10, 9, tzinfo=UTC),
                    "document_checksum": AUTHORITY,
                    "permissions": ["historical_backtest", "raw_storage"],
                },
            )

    provider = FfiecPwsProvider(
        "private-user", SecretStr("private-token"), transport=httpx.MockTransport(respond)
    )
    store = FfiecBankEvidenceStore(tmp_path)
    receipts = archive_ffiec_bank_period(
        onboarding=Onboarding(),
        provider=provider,
        store=store,
        references=(REFERENCE,),
        period=PERIOD,
        now=NOW,
        clock=lambda: NOW,
    )
    evidence = store.load(receipts[0].name)
    assert evidence == bundle()
    assert seen == [
        "RetrievePanelOfReporters",
        "RetrieveFilersSubmissionDateTime",
        "RetrieveFacsimile",
    ]
    for path in (tmp_path / receipts[0]).iterdir():
        assert b"private-token" not in path.read_bytes()
        assert b"private-user" not in path.read_bytes()


def test_client_rejects_oversized_stream_without_consuming_the_rest() -> None:
    class Stream(httpx.SyncByteStream):
        def __iter__(self):
            yield b"x" * (8 * 1024 * 1024)
            yield b"overflow"
            raise AssertionError("must stop reading when limit is exceeded")

    provider = FfiecPwsProvider(
        "private-user",
        SecretStr("private-token"),
        transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=Stream())),
    )
    with pytest.raises(ValueError, match="FFIEC response size"):
        provider.reporter_panel_response(PERIOD)


def test_live_requests_use_official_pacing_without_delaying_mock_tests(monkeypatch) -> None:
    from us_stock_quant.infrastructure import ffiec_pws_provider as module

    original_client = httpx.Client
    clock = [100.0]
    delays = []

    def sleep(seconds):
        delays.append(seconds)
        clock[0] += seconds

    def client(**kwargs):
        kwargs["transport"] = httpx.MockTransport(lambda _: httpx.Response(200, json=[]))
        return original_client(**kwargs)

    monkeypatch.setattr(module, "monotonic", lambda: clock[0])
    monkeypatch.setattr(module, "sleep", sleep)
    monkeypatch.setattr(module.httpx, "Client", client)
    provider = FfiecPwsProvider("private-user", SecretStr("private-token"))
    provider.reporter_panel_response(PERIOD)
    provider.reporter_panel_response(PERIOD)
    assert delays == [0.0, 1.5]


def test_duplicate_json_identity_fields_are_rejected():
    panel, submissions, facsimile = responses()
    raw = panel.raw.replace(
        b'"FDICCertNumber": 57053', b'"FDICCertNumber": 58264, "FDICCertNumber": 57053'
    )
    with pytest.raises(ValueError, match="FFIEC"):
        build_ffiec_bank_evidence(
            REFERENCE,
            PERIOD,
            replace(panel, raw=raw),
            submissions,
            facsimile,
            observed_at=NOW,
        )


def test_floating_point_certificate_cannot_pass_integer_identity_check():
    with pytest.raises(ValueError, match="FFIEC"):
        bundle(panel_changes={"FDICCertNumber": 57053.0})


def test_floating_point_submission_rssd_cannot_pass_integer_identity_check():
    panel, submissions, facsimile = responses()
    with pytest.raises(ValueError, match="FFIEC"):
        build_ffiec_bank_evidence(
            REFERENCE,
            PERIOD,
            panel,
            replace(submissions, raw=submissions.raw.replace(b"2942690", b"2942690.0")),
            facsimile,
            observed_at=NOW,
        )


@pytest.mark.parametrize("field", ["point_in_time_qualified", "revision_lineage_qualified"])
def test_numeric_flags_cannot_replace_false_in_manifest(tmp_path: Path, field):
    store = FfiecBankEvidenceStore(tmp_path)
    receipt = store.publish(bundle(), authority_checksum=AUTHORITY, allow_raw_storage=True)
    path = tmp_path / receipt / "manifest.json"
    manifest = json.loads(path.read_bytes())
    manifest[field] = 0
    path.write_bytes(json.dumps(manifest).encode())
    with pytest.raises(ValueError, match="FFIEC"):
        store.load(receipt.name)


@pytest.mark.parametrize("field", ["point_in_time_qualified", "revision_lineage_qualified"])
def test_numeric_flags_cannot_replace_false_in_evidence(tmp_path: Path, field):
    store = FfiecBankEvidenceStore(tmp_path)
    with pytest.raises(ValueError, match="FFIEC"):
        store.publish(
            replace(bundle(), **{field: 0}),
            authority_checksum=AUTHORITY,
            allow_raw_storage=True,
        )


def test_duplicate_manifest_flags_are_not_last_value_wins(tmp_path: Path):
    store = FfiecBankEvidenceStore(tmp_path)
    receipt = store.publish(bundle(), authority_checksum=AUTHORITY, allow_raw_storage=True)
    path = tmp_path / receipt / "manifest.json"
    raw = path.read_bytes().replace(
        b'"point_in_time_qualified":false',
        b'"point_in_time_qualified":true,"point_in_time_qualified":false',
    )
    path.write_bytes(raw)
    with pytest.raises(ValueError, match="FFIEC"):
        store.load(receipt.name)

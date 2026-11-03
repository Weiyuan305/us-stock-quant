from __future__ import annotations

import json
from datetime import UTC, date, datetime

import httpx
import pytest

from us_stock_quant.infrastructure.provider_errors import ProviderError
from us_stock_quant.infrastructure.sec_filing_shares_v2 import (
    SecFilingSharesProvider,
    parse_extracted_xbrl_shares,
    resolve_filing_share_count,
)

_ACCEPTED = datetime(2024, 2, 2, 21, tzinfo=UTC)
_RECEIVED = datetime(2026, 10, 8, 7, tzinfo=UTC)
_URL = "https://www.sec.gov/Archives/edgar/data/1326801/000132680124000012/meta-20231231_htm.xml"


def _xml(*, second_class: bool = True, other_axis: bool = False) -> bytes:
    extra = (
        '<xbrldi:explicitMember dimension="us-gaap:BusinessSegmentsAxis">'
        "meta:OtherMember</xbrldi:explicitMember>"
        if other_axis
        else ""
    )
    second = (
        '<xbrli:context id="class-b"><xbrli:entity><xbrli:identifier scheme="http://www.sec.gov/CIK">1326801</xbrli:identifier>'
        '<xbrli:segment><xbrldi:explicitMember dimension="us-gaap:StatementClassOfStockAxis">'
        "meta:ClassBMember</xbrldi:explicitMember>"
        f"{extra}</xbrli:segment></xbrli:entity><xbrli:period><xbrli:instant>2023-12-31</xbrli:instant></xbrli:period></xbrli:context>"
        '<dei:EntityCommonStockSharesOutstanding contextRef="class-b" '
        'unitRef="shares" decimals="INF">200</dei:EntityCommonStockSharesOutstanding>'
        if second_class
        else ""
    )
    return (
        '<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" '
        'xmlns:xbrldi="http://xbrl.org/2006/xbrldi" '
        'xmlns:us-gaap="http://fasb.org/us-gaap/2023" '
        'xmlns:dei="http://xbrl.sec.gov/dei/2023" xmlns:meta="http://meta.com/2023">'
        '<xbrli:context id="class-a"><xbrli:entity><xbrli:identifier scheme="http://www.sec.gov/CIK">1326801</xbrli:identifier>'
        '<xbrli:segment><xbrldi:explicitMember dimension="us-gaap:StatementClassOfStockAxis">'
        "meta:ClassAMember</xbrldi:explicitMember>"
        "</xbrli:segment></xbrli:entity><xbrli:period><xbrli:instant>2023-12-31</xbrli:instant></xbrli:period></xbrli:context>"
        '<xbrli:unit id="shares"><xbrli:measure>xbrli:shares</xbrli:measure></xbrli:unit>'
        '<dei:EntityCommonStockSharesOutstanding contextRef="class-a" '
        'unitRef="shares" decimals="INF">100</dei:EntityCommonStockSharesOutstanding>'
        f"{second}</xbrli:xbrl>"
    ).encode()


def _parse(payload: bytes):  # type: ignore[no-untyped-def]
    return parse_extracted_xbrl_shares(
        payload,
        cik=1326801,
        accession="0001326801-24-000012",
        accepted_at=_ACCEPTED,
        received_at=_RECEIVED,
        source_url=_URL,
    )


def test_class_facts_keep_distinct_members_original_filing_and_publication_time() -> None:
    record = _parse(_xml())
    assert record.cik == 1326801
    assert record.accession == "0001326801-24-000012"
    assert record.accepted_at == _ACCEPTED
    assert record.received_at == _RECEIVED
    assert record.source_url == _URL
    assert len(record.source_sha256) == 64
    assert {(fact.class_member, fact.shares) for fact in record.facts} == {
        ("meta:ClassAMember", 100),
        ("meta:ClassBMember", 200),
    }
    assert all(fact.period_end == date(2023, 12, 31) for fact in record.facts)
    assert resolve_filing_share_count(record, decision_at=_ACCEPTED) is None


def test_a_lone_class_member_does_not_prove_total_common_shares() -> None:
    record = _parse(_xml(second_class=False))
    assert resolve_filing_share_count(record, decision_at=_ACCEPTED) is None


def test_undimensioned_total_is_usable_only_after_filing_acceptance() -> None:
    record = _parse(
        _xml(second_class=False).replace(
            b'<xbrldi:explicitMember dimension="us-gaap:StatementClassOfStockAxis">'
            b"meta:ClassAMember</xbrldi:explicitMember>",
            b"",
        )
    )
    assert resolve_filing_share_count(record, decision_at=_ACCEPTED).shares == 100
    assert (
        resolve_filing_share_count(record, decision_at=datetime(2024, 2, 2, 20, tzinfo=UTC)) is None
    )


def test_additional_axis_does_not_silently_turn_into_another_stock_class() -> None:
    with pytest.raises(ValueError, match="unsupported dimension"):
        _parse(_xml(other_axis=True))


def test_wrong_cik_conflicting_or_rounded_shares_are_rejected() -> None:
    with pytest.raises(ValueError, match="CIK"):
        _parse(_xml().replace(b">1326801<", b">1326802<"))
    with pytest.raises(ValueError, match="rounded"):
        _parse(_xml().replace(b'decimals="INF"', b'decimals="-3"'))
    with pytest.raises(ValueError, match="conflicting"):
        _parse(
            _xml(second_class=False).replace(
                b"</xbrli:xbrl>",
                b'<dei:EntityCommonStockSharesOutstanding contextRef="class-a" '
                b'unitRef="shares" decimals="INF">101</dei:EntityCommonStockSharesOutstanding>'
                b"</xbrli:xbrl>",
            )
        )


def test_doctype_and_non_sec_source_are_rejected() -> None:
    with pytest.raises(ValueError, match="DTD"):
        _parse(b"<!DOCTYPE x [<!ENTITY a '100'>]>" + _xml())
    with pytest.raises(ValueError, match="source URL"):
        parse_extracted_xbrl_shares(
            _xml(),
            cik=1326801,
            accession="0001326801-24-000012",
            accepted_at=_ACCEPTED,
            received_at=_RECEIVED,
            source_url="https://example.com/not-sec.xml",
        )


def _collector_transport(
    *,
    ambiguous_instance: bool = False,
    overlapping_year: bool = False,
    legacy_instance: bool = False,
    one_day_page_gap: bool = False,
) -> httpx.MockTransport:
    main = {
        "filings": {
            "recent": {
                "accessionNumber": [],
                "acceptanceDateTime": [],
                "filingDate": [],
                "reportDate": [],
                "form": [],
            },
            "files": [
                {
                    "name": "CIK0001326801-submissions-001.json",
                    "filingFrom": "2017-05-17",
                    "filingTo": "2024-06-16",
                }
            ],
        }
    }
    old = {
        "accessionNumber": ["0001326801-24-000012"],
        "acceptanceDateTime": ["2024-02-02T05:39:02.000Z"],
        "filingDate": ["2024-02-02"],
        "reportDate": ["2023-12-31"],
        "form": ["10-K"],
    }
    if overlapping_year:
        main["filings"]["files"].extend(
            {
                "name": f"CIK0001326801-submissions-{index:03d}.json",
                "filingFrom": f"2024-0{index}-01",
                "filingTo": f"2024-0{index}-31",
            }
            for index in (3, 4, 5)
        )
    if one_day_page_gap:
        main["filings"]["files"] = [
            {
                "name": "CIK0001326801-submissions-001.json",
                "filingFrom": "2024-01-01",
                "filingTo": "2024-02-01",
            },
            {
                "name": "CIK0001326801-submissions-002.json",
                "filingFrom": "2024-02-03",
                "filingTo": "2024-06-16",
            },
        ]
    instance_name = "meta-20231231.xml" if legacy_instance else "meta-20231231_htm.xml"
    listing = {"directory": {"item": [{"name": instance_name}]}}
    if legacy_instance:
        listing["directory"]["item"].extend(
            [{"name": "meta-20231231.xsd"}, {"name": "meta-20231231_cal.xml"}]
        )
    if ambiguous_instance:
        listing["directory"]["item"].append({"name": "other_htm.xml"})
    responses = {
        "https://data.sec.gov/submissions/CIK0001326801.json": json.dumps(main).encode(),
        "https://data.sec.gov/submissions/CIK0001326801-submissions-001.json": json.dumps(
            {key: [] for key in old} if one_day_page_gap else old
        ).encode(),
        "https://data.sec.gov/submissions/CIK0001326801-submissions-002.json": json.dumps(
            old if one_day_page_gap else {key: [] for key in old}
        ).encode(),
        "https://www.sec.gov/Archives/edgar/data/1326801/000132680124000012/index.json": json.dumps(
            listing
        ).encode(),
        _URL.rsplit("/", 1)[0] + "/" + instance_name: _xml(),
    }

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.headers["User-Agent"] == "Test Analyst analyst@example.com"
        return httpx.Response(200, content=responses[str(request.url)], request=request)

    return httpx.MockTransport(respond)


def test_collector_uses_historical_submissions_acceptance_not_current_knowledge() -> None:
    provider = SecFilingSharesProvider(
        "Test Analyst analyst@example.com",
        transport=_collector_transport(),
        clock=lambda: _RECEIVED,
        sleeper=lambda _seconds: None,
    )
    result = provider.collect(cik=1326801, accession="0001326801-24-000012")
    assert result.evidence.accepted_at == datetime(2024, 2, 2, 5, 39, 2, tzinfo=UTC)
    assert result.report_date == date(2023, 12, 31)
    assert result.filing_date == date(2024, 2, 2)
    assert [page.kind for page in result.pages] == [
        "submissions",
        "historical_submissions",
        "filing_index",
        "extracted_xbrl",
    ]
    assert result.pages[-1].sha256 == result.evidence.source_sha256


def test_collector_refuses_ambiguous_raw_instance() -> None:
    provider = SecFilingSharesProvider(
        "Test Analyst analyst@example.com",
        transport=_collector_transport(ambiguous_instance=True),
        clock=lambda: _RECEIVED,
        sleeper=lambda _seconds: None,
    )
    with pytest.raises(ValueError, match="missing or ambiguous"):
        provider.collect(cik=1326801, accession="0001326801-24-000012")


def test_collector_accepts_unique_legacy_xbrl_instance_with_matching_schema() -> None:
    provider = SecFilingSharesProvider(
        "Test Analyst analyst@example.com",
        transport=_collector_transport(legacy_instance=True),
        clock=lambda: _RECEIVED,
        sleeper=lambda _seconds: None,
    )
    result = provider.collect(cik=1326801, accession="0001326801-24-000012")
    assert result.evidence.source_url.endswith("/meta-20231231.xml")
    assert result.evidence.facts


def test_sec_get_retries_transient_503_with_bounded_backoff() -> None:
    attempts = 0
    sleeps: list[float] = []

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(503 if attempts < 3 else 200, content=b"ok", request=request)

    provider = SecFilingSharesProvider(
        "Test Analyst analyst@example.com",
        transport=httpx.MockTransport(respond),
        clock=lambda: _RECEIVED,
        sleeper=sleeps.append,
    )
    with httpx.Client(transport=provider.transport) as client:
        page = provider._get(client, "filing_index", "https://www.sec.gov/example")
    assert page.content == b"ok"
    assert attempts == 3
    assert sleeps == [0.12, 1.0, 0.12, 2.0, 0.12]


def test_sec_get_does_not_retry_permanent_403() -> None:
    attempts = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(403, request=request)

    provider = SecFilingSharesProvider(
        "Test Analyst analyst@example.com",
        transport=httpx.MockTransport(respond),
        clock=lambda: _RECEIVED,
        sleeper=lambda _seconds: None,
    )
    with httpx.Client(transport=provider.transport) as client:
        with pytest.raises(ProviderError, match="request was rejected"):
            provider._get(client, "filing_index", "https://www.sec.gov/example")
    assert attempts == 1


def test_collector_uses_frozen_filing_date_to_select_exact_historical_page() -> None:
    provider = SecFilingSharesProvider(
        "Test Analyst analyst@example.com",
        transport=_collector_transport(overlapping_year=True),
        clock=lambda: _RECEIVED,
        sleeper=lambda _seconds: None,
    )
    result = provider.collect(
        cik=1326801,
        accession="0001326801-24-000012",
        filing_date=date(2024, 2, 2),
    )
    assert result.evidence.accepted_at == datetime(2024, 2, 2, 5, 39, 2, tzinfo=UTC)
    assert len(result.pages) == 4


def test_collector_checks_adjacent_page_when_sec_range_has_one_day_gap() -> None:
    provider = SecFilingSharesProvider(
        "Test Analyst analyst@example.com",
        transport=_collector_transport(one_day_page_gap=True),
        clock=lambda: _RECEIVED,
        sleeper=lambda _seconds: None,
    )
    result = provider.collect(
        cik=1326801,
        accession="0001326801-24-000012",
        filing_date=date(2024, 2, 2),
    )
    assert result.filing_date == date(2024, 2, 2)
    assert len(result.pages) == 4

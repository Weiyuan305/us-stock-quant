from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime

import pytest

from us_stock_quant.infrastructure.sec_filing_shares_v2 import (
    CollectedFilingShares,
    FilingSharesEvidence,
    RawFilingPage,
)
from us_stock_quant.infrastructure.sec_original_financial_v2 import parse_original_financial_facts

ACCEPTED = datetime(2024, 2, 2, 21, tzinfo=UTC)
ACCESSION = "0001326801-24-000012"


def collected(*facts: str, context: str = "", unit: str = "iso4217:USD") -> CollectedFilingShares:
    xml = (
        '<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" '
        'xmlns:us-gaap="http://fasb.org/us-gaap/2023" '
        'xmlns:iso4217="http://www.xbrl.org/2003/iso4217" '
        'xmlns:xbrldi="http://xbrl.org/2006/xbrldi">'
        '<xbrli:context id="c1"><xbrli:entity>'
        '<xbrli:identifier scheme="http://www.sec.gov/CIK">1326801</xbrli:identifier>'
        f"{context}</xbrli:entity><xbrli:period><xbrli:instant>2023-12-31</xbrli:instant>"
        "</xbrli:period></xbrli:context>"
        f'<xbrli:unit id="usd"><xbrli:measure>{unit}</xbrli:measure></xbrli:unit>'
        + "".join(facts)
        + "</xbrli:xbrl>"
    ).encode()
    digest = hashlib.sha256(xml).hexdigest()
    url = f"https://www.sec.gov/Archives/edgar/data/1326801/{ACCESSION.replace('-', '')}/x.xml"
    evidence = FilingSharesEvidence(1326801, ACCESSION, ACCEPTED, ACCEPTED, url, digest, ())
    return CollectedFilingShares(
        evidence,
        date(2023, 12, 31),
        "10-K",
        (RawFilingPage("extracted_xbrl", url, xml, digest, ACCEPTED),),
    )


def asset(value: str = "100") -> str:
    return f'<us-gaap:Assets contextRef="c1" unitRef="usd" decimals="-6">{value}</us-gaap:Assets>'


def test_exact_issuer_usd_fact_and_identical_duplicate_collapse() -> None:
    filing = collected(asset(), asset())
    facts = parse_original_financial_facts(filing)
    assert len(facts) == 1
    fact = facts[0]
    assert (fact.cik, fact.accession, fact.tag, fact.value) == (1326801, ACCESSION, "Assets", 100)
    assert (fact.period_start, fact.period_end, fact.unit) == (None, date(2023, 12, 31), "USD")
    assert fact.accepted_at == ACCEPTED
    assert fact.source_sha256 == filing.evidence.source_sha256


def test_dimensioned_fact_is_not_issuer_total() -> None:
    segment = (
        '<xbrli:segment><xbrldi:explicitMember dimension="us-gaap:BusinessSegmentsAxis">'
        "us-gaap:OtherMember</xbrldi:explicitMember></xbrli:segment>"
    )
    assert parse_original_financial_facts(collected(asset(), context=segment)) == ()


def test_explicit_nil_fact_is_absent_not_a_number() -> None:
    nil_asset = (
        '<us-gaap:Assets xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
        'contextRef="c1" unitRef="usd" xsi:nil="true"/>'
    )
    assert parse_original_financial_facts(collected(nil_asset)) == ()


@pytest.mark.parametrize(
    ("filing", "reason"),
    [
        (collected(asset(), unit="iso4217:EUR"), "USD"),
        (collected(asset("NaN")), "numeric"),
        (collected(asset("100"), asset("101")), "conflicting"),
    ],
)
def test_invalid_or_conflicting_amounts_fail_closed(
    filing: CollectedFilingShares, reason: str
) -> None:
    with pytest.raises(ValueError, match=reason):
        parse_original_financial_facts(filing)


def test_wrong_cik_and_future_period_fail_closed() -> None:
    filing = collected(asset())
    wrong_cik = filing.pages[-1].content.replace(b">1326801<", b">1326802<")
    wrong_date = filing.pages[-1].content.replace(b">2023-12-31<", b">2025-12-31<")
    for payload, reason in ((wrong_cik, "CIK"), (wrong_date, "period")):
        digest = hashlib.sha256(payload).hexdigest()
        changed = CollectedFilingShares(
            FilingSharesEvidence(
                1326801, ACCESSION, ACCEPTED, ACCEPTED, filing.evidence.source_url, digest, ()
            ),
            filing.report_date,
            filing.form,
            (
                RawFilingPage(
                    "extracted_xbrl", filing.evidence.source_url, payload, digest, ACCEPTED
                ),
            ),
        )
        with pytest.raises(ValueError, match=reason):
            parse_original_financial_facts(changed)

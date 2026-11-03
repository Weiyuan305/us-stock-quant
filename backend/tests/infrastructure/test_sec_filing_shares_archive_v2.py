from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from us_stock_quant.infrastructure.sec_filing_shares_v2 import (
    CollectedFilingShares,
    RawFilingPage,
    SecFilingSharesArchive,
    parse_extracted_xbrl_shares,
)


def _collected() -> CollectedFilingShares:
    accepted = datetime(2024, 2, 2, 5, 39, 2, tzinfo=UTC)
    received = datetime(2026, 10, 8, 7, tzinfo=UTC)
    url = "https://www.sec.gov/Archives/edgar/data/1326801/000132680124000012/meta-20231231_htm.xml"
    content = (
        b'<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" '
        b'xmlns:dei="http://xbrl.sec.gov/dei/2023"><xbrli:context id="c">'
        b'<xbrli:entity><xbrli:identifier scheme="http://www.sec.gov/CIK">1326801</xbrli:identifier>'
        b"</xbrli:entity><xbrli:period><xbrli:instant>2023-12-31</xbrli:instant>"
        b'</xbrli:period></xbrli:context><xbrli:unit id="shares">'
        b"<xbrli:measure>xbrli:shares</xbrli:measure></xbrli:unit>"
        b'<dei:EntityCommonStockSharesOutstanding contextRef="c" '
        b'unitRef="shares" decimals="INF">100</dei:EntityCommonStockSharesOutstanding>'
        b"</xbrli:xbrl>"
    )
    evidence = parse_extracted_xbrl_shares(
        content,
        cik=1326801,
        accession="0001326801-24-000012",
        accepted_at=accepted,
        received_at=received,
        source_url=url,
    )
    main_url = "https://data.sec.gov/submissions/CIK0001326801.json"
    main = json.dumps(
        {
            "filings": {
                "recent": {
                    "accessionNumber": [evidence.accession],
                    "acceptanceDateTime": [accepted.isoformat()],
                    "filingDate": ["2024-02-02"],
                    "reportDate": ["2023-12-31"],
                    "form": ["10-K"],
                },
                "files": [],
            }
        }
    ).encode()
    index_url = "https://www.sec.gov/Archives/edgar/data/1326801/000132680124000012/index.json"
    index = json.dumps({"directory": {"item": [{"name": "meta-20231231_htm.xml"}]}}).encode()
    pages = tuple(
        RawFilingPage(kind, page_url, payload, hashlib.sha256(payload).hexdigest(), received)
        for kind, page_url, payload in (
            ("submissions", main_url, main),
            ("filing_index", index_url, index),
            ("extracted_xbrl", url, content),
        )
    )
    return CollectedFilingShares(evidence, evidence.facts[0].period_end, "10-K", pages)


def test_original_filing_archive_is_explicit_append_only_and_verified(tmp_path) -> None:  # type: ignore[no-untyped-def]
    archive = SecFilingSharesArchive(tmp_path)
    collected = _collected()
    with pytest.raises(PermissionError, match="raw-storage authority"):
        archive.publish(collected, allow_raw_storage=False)
    relative = archive.publish(collected, allow_raw_storage=True)
    assert archive.verify(relative).evidence == collected.evidence
    assert archive.publish(collected, allow_raw_storage=True) == relative
    (tmp_path / relative / "page-0001.bin").write_bytes(b"forged")
    with pytest.raises(ValueError, match="integrity"):
        archive.verify(relative)


def test_original_filing_archive_finds_verified_existing_accession(tmp_path) -> None:  # type: ignore[no-untyped-def]
    archive = SecFilingSharesArchive(tmp_path)
    collected = _collected()
    relative = archive.publish(collected, allow_raw_storage=True)

    assert (
        archive.find(cik=collected.evidence.cik, accession=collected.evidence.accession) == relative
    )
    assert archive.find(cik=19617, accession=collected.evidence.accession) is None

    (tmp_path / relative / "page-0001.bin").write_bytes(b"forged")
    with pytest.raises(ValueError, match="integrity"):
        archive.find(cik=collected.evidence.cik, accession=collected.evidence.accession)


def test_archive_verifies_unique_legacy_xbrl_instance_with_matching_schema(tmp_path) -> None:  # type: ignore[no-untyped-def]
    archive = SecFilingSharesArchive(tmp_path)
    collected = _collected()
    legacy_url = collected.evidence.source_url.replace("_htm.xml", ".xml")
    index = json.dumps(
        {
            "directory": {
                "item": [
                    {"name": "meta-20231231.xml"},
                    {"name": "meta-20231231.xsd"},
                    {"name": "meta-20231231_cal.xml"},
                ]
            }
        }
    ).encode()
    legacy = replace(
        collected,
        evidence=replace(collected.evidence, source_url=legacy_url),
        pages=(
            collected.pages[0],
            replace(collected.pages[1], content=index, sha256=hashlib.sha256(index).hexdigest()),
            replace(collected.pages[2], url=legacy_url),
        ),
    )
    relative = archive.publish(legacy, allow_raw_storage=True)
    assert archive.verify(relative).evidence.source_url == legacy_url


def test_archive_rejects_forged_acceptance_even_with_matching_xml_projection(tmp_path) -> None:  # type: ignore[no-untyped-def]
    archive = SecFilingSharesArchive(tmp_path)
    collected = _collected()
    forged_at = collected.evidence.accepted_at.replace(day=3)
    forged = replace(collected, evidence=replace(collected.evidence, accepted_at=forged_at))
    with pytest.raises(ValueError, match="source lineage"):
        archive.publish(forged, allow_raw_storage=True)


def test_archive_rejects_forged_index_membership(tmp_path) -> None:  # type: ignore[no-untyped-def]
    archive = SecFilingSharesArchive(tmp_path)
    collected = _collected()
    forged_index = b'{"directory":{"item":[]}}'
    forged_page = replace(
        collected.pages[1],
        content=forged_index,
        sha256=hashlib.sha256(forged_index).hexdigest(),
    )
    forged = replace(collected, pages=(collected.pages[0], forged_page, collected.pages[2]))
    with pytest.raises(ValueError, match="source lineage"):
        archive.publish(forged, allow_raw_storage=True)


def test_archive_rejects_a_symlinked_content_addressed_folder(tmp_path) -> None:  # type: ignore[no-untyped-def]
    archive = SecFilingSharesArchive(tmp_path / "runtime")
    collected = _collected()
    relative = archive.publish(collected, allow_raw_storage=True)
    original = tmp_path / "runtime" / relative
    moved = tmp_path / "moved-evidence"
    original.rename(moved)
    original.symlink_to(moved, target_is_directory=True)
    with pytest.raises(ValueError, match="integrity"):
        archive.verify(relative)
    with pytest.raises(ValueError, match="integrity"):
        archive.find(cik=collected.evidence.cik, accession=collected.evidence.accession)

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
import pytest

from us_stock_quant.infrastructure.sec_provider import (
    SecEvidenceBundle,
    SecEvidenceGap,
    SecEvidencePage,
)

NOW = datetime(2026, 8, 27, 12, tzinfo=UTC)
TICKER_PAGE = b'{"0":{"cik_str":320193,"ticker":"AAPL"}}'
FACTS_PAGE = b'{"cik":320193,"facts":{}}'
PAGES = (
    SecEvidencePage.create("ticker_map", None, TICKER_PAGE, NOW),
    SecEvidencePage.create("company_facts", 320193, FACTS_PAGE, NOW),
)
FUNDAMENTALS = pd.DataFrame(
    [{"ticker": "AAPL", "observed_at": NOW, "available_at": NOW, "provider": "sec-edgar"}]
)
FACTS = pd.DataFrame(
    columns=[
        "ticker",
        "tag",
        "value",
        "unit",
        "period_start",
        "period_end",
        "fiscal_year",
        "fiscal_period",
        "form",
        "filing_date",
        "accepted_at",
        "available_at",
        "accession",
    ]
)
BUNDLE = SecEvidenceBundle.create(FUNDAMENTALS, FACTS, PAGES, NOW)


def test_missing_companyfacts_gap_is_bound_into_the_evidence_manifest(tmp_path: Path) -> None:
    from us_stock_quant.infrastructure.sec_evidence_store import SecEvidenceStore

    gap = SecEvidenceGap.create(1_132_979, ("FRC",), 404, NOW)
    bundle = SecEvidenceBundle.create(FUNDAMENTALS, FACTS, PAGES, NOW, gaps=(gap,))
    store = SecEvidenceStore(tmp_path)

    relative = store.publish(bundle, allow_raw_storage=False)
    manifest = json.loads((tmp_path / relative / "manifest.json").read_bytes())

    assert manifest["schema_version"] == 2
    assert manifest["gaps"] == [
        {
            "cik": 1_132_979,
            "kind": "company_facts_not_found",
            "received_at": NOW.isoformat(),
            "status_code": 404,
            "tickers": ["FRC"],
        }
    ]
    assert store.verify_identity(bundle.content_checksum)["gaps"] == manifest["gaps"]

    manifest["gaps"][0]["tickers"] = ["AAPL"]
    (tmp_path / relative / "manifest.json").write_bytes(
        json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    )
    with pytest.raises(ValueError, match="invalid"):
        store.verify_identity(bundle.content_checksum)


def test_raw_pages_are_persisted_only_with_exact_storage_authority(tmp_path: Path) -> None:
    from us_stock_quant.infrastructure.sec_evidence_store import SecEvidenceStore

    raw_store = SecEvidenceStore(tmp_path / "raw")
    raw_relative = raw_store.publish(BUNDLE, allow_raw_storage=True)
    raw_root = tmp_path / "raw" / raw_relative
    assert {item.name for item in raw_root.iterdir()} == {
        "manifest.json",
        "page-0001.json",
        "page-0002.json",
    }
    assert (raw_root / "page-0001.json").read_bytes() == TICKER_PAGE
    assert raw_store.verify(BUNDLE) == raw_relative
    identity = raw_store.verify_identity(BUNDLE.content_checksum)
    assert identity["facts_checksum"] == BUNDLE.facts_checksum
    assert identity["raw_stored"] is True

    manifest_store = SecEvidenceStore(tmp_path / "manifest")
    manifest_relative = manifest_store.publish(BUNDLE, allow_raw_storage=False)
    manifest_root = tmp_path / "manifest" / manifest_relative
    assert {item.name for item in manifest_root.iterdir()} == {"manifest.json"}
    manifest = json.loads((manifest_root / "manifest.json").read_bytes())
    assert [page["endpoint"] for page in manifest["pages"]] == [
        {"kind": "ticker_map", "cik": None},
        {"kind": "company_facts", "cik": 320193},
    ]
    assert manifest_store.verify(BUNDLE) == manifest_relative
    assert manifest_store.verify_identity(BUNDLE.content_checksum)["raw_stored"] is False


def test_sec_evidence_detects_raw_tampering_and_link_substitution(tmp_path: Path) -> None:
    from us_stock_quant.infrastructure.sec_evidence_store import SecEvidenceStore

    store = SecEvidenceStore(tmp_path)
    relative = store.publish(BUNDLE, allow_raw_storage=True)
    page = tmp_path / relative / "page-0002.json"
    page.write_bytes(b"changed")
    with pytest.raises(ValueError, match="integrity"):
        store.verify(BUNDLE)

    clean_store = SecEvidenceStore(tmp_path / "links")
    clean_relative = clean_store.publish(BUNDLE, allow_raw_storage=True)
    target = tmp_path / "links" / clean_relative / "page-0001.json"
    saved = tmp_path / "saved-sec-page.json"
    target.rename(saved)
    os.link(saved, target)
    with pytest.raises(ValueError, match="integrity"):
        clean_store.verify(BUNDLE)


def test_sec_evidence_rejects_oversized_or_forged_page(tmp_path: Path) -> None:
    from us_stock_quant.infrastructure.sec_evidence_store import SecEvidenceStore

    oversized = b"x" * (16 * 1024 * 1024 + 1)
    page = SecEvidencePage(
        kind="ticker_map",
        cik=None,
        content=oversized,
        sha256=hashlib.sha256(oversized).hexdigest(),
        received_at=NOW,
    )
    bundle = SecEvidenceBundle.create(FUNDAMENTALS, FACTS, (page,), NOW)

    with pytest.raises(ValueError, match="page"):
        SecEvidenceStore(tmp_path).publish(bundle, allow_raw_storage=True)


def test_sec_evidence_accepts_a_bounded_1024_page_capture(tmp_path: Path) -> None:
    from us_stock_quant.infrastructure.sec_evidence_store import SecEvidenceStore

    pages = (
        SecEvidencePage.create("ticker_map", None, TICKER_PAGE, NOW),
        *(
            SecEvidencePage.create(
                "company_facts",
                cik,
                f'{{"cik":{cik},"facts":{{}}}}'.encode(),
                NOW,
            )
            for cik in range(1, 1_024)
        ),
    )
    bundle = SecEvidenceBundle.create(FUNDAMENTALS, FACTS, pages, NOW)
    store = SecEvidenceStore(tmp_path)

    relative = store.publish(bundle, allow_raw_storage=False)

    assert len(store.verify_identity(bundle.content_checksum)["pages"]) == 1_024
    assert store.verify(bundle) == relative


def test_sec_evidence_rejects_more_than_1024_pages(tmp_path: Path) -> None:
    from us_stock_quant.infrastructure.sec_evidence_store import SecEvidenceStore

    pages = (
        SecEvidencePage.create("ticker_map", None, TICKER_PAGE, NOW),
        *(
            SecEvidencePage.create(
                "company_facts",
                cik,
                f'{{"cik":{cik},"facts":{{}}}}'.encode(),
                NOW,
            )
            for cik in range(1, 1_025)
        ),
    )
    bundle = SecEvidenceBundle.create(FUNDAMENTALS, FACTS, pages, NOW)

    with pytest.raises(ValueError, match="publication"):
        SecEvidenceStore(tmp_path).publish(bundle, allow_raw_storage=False)

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from us_stock_quant.domain.market_evidence import (
    EvidenceReceipt,
    EvidenceRequest,
    MarketEvidenceRow,
)
from us_stock_quant.infrastructure.alpaca_sip_provider import CapturedEvidence, CapturedPage

NOW = datetime(2026, 8, 24, 12, tzinfo=UTC)
REQUEST = EvidenceRequest.sip_daily_bars(("AAPL",), date(2026, 8, 20), date(2026, 8, 20))
PAGE = b'{"bars":{"AAPL":[]},"next_page_token":null}'
ROW = MarketEvidenceRow.daily_bar(
    session=date(2026, 8, 20),
    ticker="AAPL",
    open=226.1,
    high=228.0,
    low=225.0,
    close=227.4,
    volume=45_000_000,
    trade_count=700_000,
    vwap=226.9,
    available_at=NOW,
)
CAPTURED = CapturedEvidence(
    request=REQUEST,
    pages=(CapturedPage(1, PAGE, hashlib.sha256(PAGE).hexdigest()),),
    rows=(ROW,),
    received_at=NOW,
)
RECEIPT = EvidenceReceipt.create(
    request=REQUEST,
    page_checksums=tuple(page.sha256 for page in CAPTURED.pages),
    rows=CAPTURED.rows,
    received_at=NOW,
    parser_version=CAPTURED.parser_version,
)


def _store(tmp_path: Path):  # type: ignore[no-untyped-def]
    from us_stock_quant.infrastructure.market_evidence_store import MarketEvidenceStore

    return MarketEvidenceStore(tmp_path)


def test_publication_is_content_addressed_canonical_and_replay_safe(tmp_path: Path) -> None:
    store = _store(tmp_path)

    first = store.publish(RECEIPT, CAPTURED)
    second = store.publish(RECEIPT, CAPTURED)

    assert first == second == Path("market-evidence") / RECEIPT.id
    root = tmp_path / first
    assert {item.name for item in root.iterdir()} == {"manifest.json", "page-0001.json"}
    assert (root / "page-0001.json").read_bytes() == PAGE
    raw = (root / "manifest.json").read_bytes()
    decoded = json.loads(raw)
    assert (
        raw
        == json.dumps(decoded, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    )
    assert decoded["schema_version"] == 2
    assert decoded["row_count"] == 1
    assert len(decoded["row_checksums_sha256"]) == 64
    assert "row_checksums" not in decoded
    assert store.verify(RECEIPT, CAPTURED.request) == first
    assert store.read_pages(RECEIPT, CAPTURED.request) == (PAGE,)


def test_publication_accepts_bounded_multi_batch_page_count(tmp_path: Path) -> None:
    store = _store(tmp_path)
    pages = tuple(
        CapturedPage.from_bytes(sequence, f'{{"page":{sequence}}}'.encode())
        for sequence in range(1, 102)
    )
    captured = CapturedEvidence(
        request=REQUEST,
        pages=pages,
        rows=(ROW,),
        received_at=NOW,
    )
    receipt = EvidenceReceipt.create(
        request=REQUEST,
        page_checksums=tuple(page.sha256 for page in pages),
        rows=captured.rows,
        received_at=NOW,
        parser_version=captured.parser_version,
    )

    relative = store.publish(receipt, captured)

    assert store.verify(receipt, REQUEST) == relative
    assert len(tuple((tmp_path / relative).glob("page-*.json"))) == 101


def test_verify_keeps_legacy_v1_manifest_compatibility(tmp_path: Path) -> None:
    store = _store(tmp_path)
    relative = store.publish(RECEIPT, CAPTURED)
    manifest_path = tmp_path / relative / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    manifest.pop("row_count")
    manifest.pop("row_checksums_sha256")
    manifest["row_checksums"] = list(RECEIPT.row_checksums)
    manifest["schema_version"] = 1
    manifest_path.write_bytes(
        json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    )

    assert store.verify(RECEIPT, REQUEST) == relative


def test_existing_publication_with_changed_bytes_is_immutable_conflict(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.publish(RECEIPT, CAPTURED)
    (tmp_path / "market-evidence" / RECEIPT.id / "page-0001.json").write_bytes(b"changed")

    with pytest.raises(ValueError, match="integrity"):
        store.publish(RECEIPT, CAPTURED)
    with pytest.raises(ValueError, match="integrity"):
        store.verify(RECEIPT, REQUEST)


@pytest.mark.parametrize("member", ["manifest.json", "page-0001.json"])
def test_read_rejects_symlink_and_hardlink_members(tmp_path: Path, member: str) -> None:
    store = _store(tmp_path)
    relative = store.publish(RECEIPT, CAPTURED)
    target = tmp_path / relative / member
    saved = tmp_path / f"saved-{member}"
    target.rename(saved)
    if member == "manifest.json":
        target.symlink_to(saved)
    else:
        os.link(saved, target)

    with pytest.raises(ValueError, match="integrity"):
        store.verify(RECEIPT, REQUEST)


def test_read_rejects_extra_special_or_path_traversal_members(tmp_path: Path) -> None:
    store = _store(tmp_path)
    relative = store.publish(RECEIPT, CAPTURED)
    (tmp_path / relative / "extra.json").write_text("{}")
    with pytest.raises(ValueError, match="members"):
        store.verify(RECEIPT, REQUEST)

    with pytest.raises(ValueError, match="identity"):
        store.path_for("../escape")


def test_file_fsync_failure_cleans_unpublished_staging(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    store = _store(tmp_path)

    def fail(_descriptor: int) -> None:
        raise OSError("injected fsync failure")

    monkeypatch.setattr(os, "fsync", fail)
    with pytest.raises(OSError, match="injected fsync"):
        store.publish(RECEIPT, CAPTURED)
    root = tmp_path / "market-evidence"
    assert not (root / RECEIPT.id).exists()
    assert [item for item in root.iterdir() if ".staging-" in item.name] == []


def test_discard_removes_only_exact_verified_publication(tmp_path: Path) -> None:
    store = _store(tmp_path)
    relative = store.publish(RECEIPT, CAPTURED)
    store.discard(RECEIPT)
    assert not (tmp_path / relative).exists()
    store.discard(RECEIPT)

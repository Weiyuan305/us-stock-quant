from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from us_stock_quant.domain.market_evidence import EvidenceRequest, MarketEvidenceRow
from us_stock_quant.infrastructure.alpaca_sip_provider import CapturedEvidence, CapturedPage
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import MarketEvidenceReceiptORM, MarketEvidenceRowORM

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


class FixedProvider:
    def __init__(self, captured: CapturedEvidence = CAPTURED) -> None:
        self.captured = captured
        self.calls = 0

    def fetch(self, request: EvidenceRequest) -> CapturedEvidence:
        self.calls += 1
        return self.captured


def _repository(tmp_path: Path, *, after_publish=None):  # type: ignore[no-untyped-def]
    from us_stock_quant.infrastructure.market_evidence_repositories import MarketEvidenceRepository
    from us_stock_quant.infrastructure.market_evidence_store import MarketEvidenceStore

    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    return MarketEvidenceRepository(
        database, MarketEvidenceStore(tmp_path / "runtime"), after_publish=after_publish
    )


def test_capture_publishes_bytes_and_commits_receipt_rows_atomically(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    receipt = repository.capture(REQUEST, FixedProvider())

    assert receipt.request_checksum == REQUEST.checksum
    assert repository.receipt(receipt.id) == receipt
    assert repository.request(receipt.id) == REQUEST
    assert repository.daily_bars(receipt.id) == (ROW,)
    assert repository.receipt_path(receipt.id).is_file()
    with repository.database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(MarketEvidenceReceiptORM)) == 1
        assert session.scalar(select(func.count()).select_from(MarketEvidenceRowORM)) == 1


def test_capture_forwards_incremental_provider_progress(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    completed: list[tuple[int, int]] = []

    class ProgressiveProvider:
        def fetch(self, request: EvidenceRequest, *, progress=None) -> CapturedEvidence:  # type: ignore[no-untyped-def]
            assert request == REQUEST
            assert callable(progress)
            progress(1, 2)
            progress(2, 2)
            return CAPTURED

    receipt = repository.capture(
        REQUEST,
        ProgressiveProvider(),
        progress=lambda done, total: completed.append((done, total)),
    )

    assert receipt.request_checksum == REQUEST.checksum
    assert completed == [(1, 2), (2, 2)]


def test_capture_bulk_inserts_market_rows_without_retaining_one_orm_object_per_row(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = _repository(tmp_path)
    request = EvidenceRequest.sip_daily_bars(
        ("AAPL", "MSFT"),
        date(2026, 8, 20),
        date(2026, 8, 20),
    )
    msft = MarketEvidenceRow.daily_bar(
        session=date(2026, 8, 20),
        ticker="MSFT",
        open=500.0,
        high=502.0,
        low=499.0,
        close=501.0,
        volume=20_000_000,
        trade_count=300_000,
        vwap=500.5,
        available_at=NOW,
    )
    captured = CapturedEvidence(
        request=request,
        pages=CAPTURED.pages,
        rows=(ROW, msft),
        received_at=NOW,
    )
    original_add = Session.add

    def reject_row_orm_retention(self: Session, instance: object, *args: object, **kwargs: object):
        if isinstance(instance, MarketEvidenceRowORM):
            raise AssertionError("market evidence rows must use a bounded bulk insert")
        return original_add(self, instance, *args, **kwargs)

    monkeypatch.setattr(Session, "add", reject_row_orm_retention)

    receipt = repository.capture(request, FixedProvider(captured))

    assert repository.daily_bars(receipt.id) == (ROW, msft)


def test_daily_bar_coverage_uses_bounded_metadata_without_loading_the_receipt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = _repository(tmp_path)
    request = EvidenceRequest.sip_daily_bars(
        ("AAPL", "MSFT"),
        date(2026, 8, 19),
        date(2026, 8, 20),
    )
    prior = MarketEvidenceRow.daily_bar(
        session=date(2026, 8, 19),
        ticker="MSFT",
        open=500.0,
        high=502.0,
        low=499.0,
        close=501.0,
        volume=20_000_000,
        trade_count=300_000,
        vwap=500.5,
        available_at=NOW,
    )
    captured = CapturedEvidence(
        request=request,
        pages=CAPTURED.pages,
        rows=(ROW, prior),
        received_at=NOW,
    )
    receipt = repository.capture(request, FixedProvider(captured))

    def fail_if_full_receipt_is_loaded(_receipt_id: str):  # type: ignore[no-untyped-def]
        raise AssertionError("coverage query loaded the complete receipt")

    monkeypatch.setattr(repository, "_load_receipt", fail_if_full_receipt_is_loaded)

    stored_request, covered = repository.daily_bar_coverage(
        receipt.id,
        date(2026, 8, 20),
        ("AAPL", "MSFT", "QQQ"),
    )

    assert stored_request == request
    assert covered == frozenset({"AAPL"})


def test_idempotent_recapture_returns_stored_identity_without_duplicate_rows(
    tmp_path: Path,
) -> None:
    repository = _repository(tmp_path)
    provider = FixedProvider()
    first = repository.capture(REQUEST, provider)
    second = repository.capture(REQUEST, provider)

    assert second == first
    with repository.database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(MarketEvidenceReceiptORM)) == 1
        assert session.scalar(select(func.count()).select_from(MarketEvidenceRowORM)) == 1


def test_equivalent_recapture_with_later_received_at_reuses_first_receipt(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    first = repository.capture(REQUEST, FixedProvider())
    repeated = CapturedEvidence(
        request=REQUEST,
        pages=CAPTURED.pages,
        rows=CAPTURED.rows,
        received_at=NOW + timedelta(minutes=5),
    )

    second = repository.capture(REQUEST, FixedProvider(repeated))

    assert second == first
    with repository.database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(MarketEvidenceReceiptORM)) == 1
        assert session.scalar(select(func.count()).select_from(MarketEvidenceRowORM)) == 1


def test_equivalent_recapture_with_different_raw_page_reuses_canonical_receipt(
    tmp_path: Path,
) -> None:
    repository = _repository(tmp_path)
    first_page = b'{"bars":{"AAPL":[]},"next_page_token":"page-2-token-a"}'
    initial = CapturedEvidence(
        request=REQUEST,
        pages=(
            CapturedPage(1, first_page, hashlib.sha256(first_page).hexdigest()),
            CapturedPage(2, PAGE, hashlib.sha256(PAGE).hexdigest()),
        ),
        rows=CAPTURED.rows,
        received_at=NOW,
    )
    first = repository.capture(REQUEST, FixedProvider(initial))
    changed_page = b'{"bars":{"AAPL":[]},"next_page_token":"page-2-token-b"}'
    repeated = CapturedEvidence(
        request=REQUEST,
        pages=(
            CapturedPage(1, changed_page, hashlib.sha256(changed_page).hexdigest()),
            CapturedPage(2, PAGE, hashlib.sha256(PAGE).hexdigest()),
        ),
        rows=CAPTURED.rows,
        received_at=NOW + timedelta(minutes=5),
    )

    second = repository.capture(REQUEST, FixedProvider(repeated))

    assert second == first
    assert repository.store.read_pages(second, REQUEST) == (first_page, PAGE)
    assert len(list((tmp_path / "runtime" / "market-evidence").glob("*/manifest.json"))) == 1
    with repository.database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(MarketEvidenceReceiptORM)) == 1
        assert session.scalar(select(func.count()).select_from(MarketEvidenceRowORM)) == 1


def test_recapture_with_one_changed_row_does_not_reuse_canonical_receipt(
    tmp_path: Path,
) -> None:
    repository = _repository(tmp_path)
    first = repository.capture(REQUEST, FixedProvider())
    changed_row = MarketEvidenceRow.daily_bar(
        session=ROW.session,
        ticker=ROW.ticker,
        open=ROW.open,
        high=ROW.high,
        low=ROW.low,
        close=227.5,
        volume=ROW.volume,
        trade_count=ROW.trade_count,
        vwap=ROW.vwap,
        available_at=ROW.available_at,
    )
    repeated = CapturedEvidence(
        request=REQUEST,
        pages=CAPTURED.pages,
        rows=(changed_row,),
        received_at=NOW + timedelta(minutes=5),
    )

    second = repository.capture(REQUEST, FixedProvider(repeated))

    assert second.id != first.id
    assert repository.daily_bars(second.id) == (changed_row,)
    assert len(list((tmp_path / "runtime" / "market-evidence").glob("*/manifest.json"))) == 2
    with repository.database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(MarketEvidenceReceiptORM)) == 2
        assert session.scalar(select(func.count()).select_from(MarketEvidenceRowORM)) == 2


def test_equivalent_recapture_does_not_reload_every_stored_row(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = _repository(tmp_path)
    first = repository.capture(REQUEST, FixedProvider())
    assert repository.daily_bars(first.id) == (ROW,)
    repeated = CapturedEvidence(
        request=REQUEST,
        pages=CAPTURED.pages,
        rows=CAPTURED.rows,
        received_at=NOW + timedelta(minutes=5),
    )

    def fail_if_reloaded(_row: object) -> MarketEvidenceRow:
        raise AssertionError("equivalent receipt reloaded stored rows")

    monkeypatch.setattr(repository, "_domain_row", fail_if_reloaded)

    second = repository.capture(REQUEST, FixedProvider(repeated))

    assert second == first
    assert repository.daily_bars(second.id) == (ROW,)


def test_equivalent_raw_corporate_action_recapture_reuses_first_receipt(
    tmp_path: Path,
) -> None:
    repository = _repository(tmp_path)
    request = EvidenceRequest.corporate_actions(
        "alpaca_corporate_actions",
        ("AAPL",),
        date(2026, 8, 1),
        date(2026, 8, 20),
    )
    first_capture = CapturedEvidence(
        request=request,
        pages=CAPTURED.pages,
        rows=(),
        received_at=NOW,
        parser_version="alpaca-corporate-actions-v1",
    )
    repeated_capture = CapturedEvidence(
        request=request,
        pages=CAPTURED.pages,
        rows=(),
        received_at=NOW + timedelta(minutes=5),
        parser_version="alpaca-corporate-actions-v1",
    )

    first = repository.capture_raw(first_capture)
    second = repository.capture_raw(repeated_capture)

    assert second == first
    with repository.database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(MarketEvidenceReceiptORM)) == 1


def test_overlapping_request_can_reference_the_same_economic_row(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    first = repository.capture(REQUEST, FixedProvider())
    overlapping = EvidenceRequest.sip_daily_bars(
        ("AAPL",),
        date(2026, 8, 19),
        date(2026, 8, 20),
    )
    captured = CapturedEvidence(
        request=overlapping,
        pages=CAPTURED.pages,
        rows=CAPTURED.rows,
        received_at=NOW + timedelta(minutes=5),
    )

    second = repository.capture(overlapping, FixedProvider(captured))

    assert second.id != first.id
    assert repository.daily_bars(first.id) == (ROW,)
    assert repository.daily_bars(second.id) == (ROW,)
    with repository.database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(MarketEvidenceReceiptORM)) == 2
        assert session.scalar(select(func.count()).select_from(MarketEvidenceRowORM)) == 2


def test_late_database_failure_discards_orphan_publication(tmp_path: Path) -> None:
    def fail() -> None:
        raise RuntimeError("injected database boundary failure")

    repository = _repository(tmp_path, after_publish=fail)
    with pytest.raises(RuntimeError, match="injected database"):
        repository.capture(REQUEST, FixedProvider())

    assert list((tmp_path / "runtime" / "market-evidence").glob("*/manifest.json")) == []
    with repository.database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(MarketEvidenceReceiptORM)) == 0
        assert session.scalar(select(func.count()).select_from(MarketEvidenceRowORM)) == 0


def test_capture_rejects_provider_request_or_page_checksum_mismatch(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    other = EvidenceRequest.sip_daily_bars(("MSFT",), REQUEST.start, REQUEST.end)
    wrong_request = CapturedEvidence(other, CAPTURED.pages, CAPTURED.rows, NOW)
    with pytest.raises(ValueError, match="request"):
        repository.capture(REQUEST, FixedProvider(wrong_request))

    wrong_page = CapturedEvidence(REQUEST, (CapturedPage(1, PAGE, "0" * 64),), CAPTURED.rows, NOW)
    with pytest.raises(ValueError, match="page"):
        repository.capture(REQUEST, FixedProvider(wrong_page))


def test_database_row_or_published_byte_tampering_is_rejected_on_read(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    receipt = repository.capture(REQUEST, FixedProvider())
    repository.receipt_path(receipt.id).with_name("page-0001.json").write_bytes(b"changed")
    with pytest.raises(ValueError, match="integrity"):
        repository.daily_bars(receipt.id)


def test_unknown_receipt_and_noncanonical_identity_fail_closed(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    with pytest.raises(ValueError, match="identity"):
        repository.daily_bars("../escape")
    with pytest.raises(LookupError, match="not found"):
        repository.daily_bars("0" * 64)


def test_massive_raw_bars_round_trip_through_the_same_receipt_store(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    request = EvidenceRequest.massive_daily_bars(("AAPL",), REQUEST.start, REQUEST.end)
    captured = CapturedEvidence(
        request=request,
        pages=CAPTURED.pages,
        rows=CAPTURED.rows,
        received_at=NOW,
        parser_version="massive-raw-bars-v1",
    )

    receipt = repository.capture(request, FixedProvider(captured))

    assert repository.request(receipt.id) == request
    assert repository.daily_bars(receipt.id) == (ROW,)
    assert receipt.parser_version == "massive-raw-bars-v1"


def test_receipt_repository_rejects_noncanonical_parser_versions(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    captured = CapturedEvidence(
        request=REQUEST,
        pages=CAPTURED.pages,
        rows=CAPTURED.rows,
        received_at=NOW,
        parser_version="../../unsafe parser",
    )

    with pytest.raises(ValueError, match="parser version"):
        repository.capture(REQUEST, FixedProvider(captured))

import json
from dataclasses import replace
from datetime import UTC, date, datetime

import pytest

from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.market_evidence import (
    EvidenceReceipt,
    EvidenceRequest,
    MarketEvidenceRow,
)
from us_stock_quant.infrastructure.alpaca_sip_provider import CapturedPage
from us_stock_quant.infrastructure.massive_evidence_window import (
    MassiveEvidencePart,
    combine_massive_evidence,
)

AS_OF = datetime(2026, 9, 7, 4, tzinfo=UTC)
REQUEST = EvidenceRequest.massive_daily_bars(("AAPL",), date(2024, 9, 5), date(2024, 9, 6))


def part(values, *, received_at=AS_OF, request=REQUEST):  # type: ignore[no-untyped-def]
    rows = tuple(
        MarketEvidenceRow.daily_bar(
            ticker="AAPL",
            session=session,
            open=value,
            high=value,
            low=value,
            close=value,
            volume=100,
            trade_count=10,
            vwap=value,
            available_at=TradingCalendar().session_close(session),
        )
        for session, value in values
    )
    payload = {
        "ticker": "AAPL",
        "status": "OK",
        "adjusted": False,
        "results": [
            {
                "t": int(datetime.combine(row.session, datetime.min.time(), UTC).timestamp() * 1000)
                + 4 * 3600 * 1000,
                "o": row.open,
                "h": row.high,
                "l": row.low,
                "c": row.close,
                "v": row.volume,
                "n": row.trade_count,
                "vw": row.vwap,
            }
            for row in rows
        ],
    }
    page = CapturedPage.from_bytes(1, json.dumps(payload).encode())
    receipt = EvidenceReceipt.create(
        request=request,
        page_checksums=(page.sha256,),
        rows=rows,
        received_at=received_at,
        parser_version="massive-raw-bars-v1",
    )
    return MassiveEvidencePart(receipt, request, rows, (page.content,))


def test_archived_receipt_fills_only_missing_day_without_overwriting_current_response():
    current = part([(date(2024, 9, 6), 20)])
    archived = part(
        [(date(2024, 9, 5), 10), (date(2024, 9, 6), 19)],
        received_at=datetime(2026, 9, 4, tzinfo=UTC),
    )
    result = combine_massive_evidence((current, archived), as_of=AS_OF)
    assert [(row.session, row.close) for row in result.rows] == [
        (date(2024, 9, 5), 10),
        (date(2024, 9, 6), 20),
    ]
    assert result.receipt_ids == (current.receipt.id, archived.receipt.id)
    assert result.source_row_count == 3
    assert result.received_at == AS_OF
    assert result.parser_version == "massive-archive-window-v1"


def test_complete_single_receipt_preserves_its_existing_identity():
    current = part([(date(2024, 9, 5), 10), (date(2024, 9, 6), 20)])
    result = combine_massive_evidence((current,), as_of=AS_OF)
    assert result.reconciliation_receipt_id == current.receipt.id
    assert result.content_checksum == current.receipt.content_checksum
    assert result.parser_version == current.receipt.parser_version


def test_archive_window_crops_old_scope_and_does_not_invent_an_unobserved_day():
    current = part([(date(2024, 9, 6), 20)])
    archived = part(
        [(date(2024, 9, 4), 8)],
        request=EvidenceRequest.massive_daily_bars(("AAPL",), date(2024, 9, 4), date(2024, 9, 6)),
        received_at=datetime(2026, 9, 4, tzinfo=UTC),
    )
    result = combine_massive_evidence((current, archived), as_of=AS_OF)
    assert result.rows == current.rows
    assert result.receipt_ids == (current.receipt.id,)


def test_archive_window_rejects_raw_tampering_and_future_receipts():
    current = part([(date(2024, 9, 6), 20)])
    archived = part([(date(2024, 9, 5), 10)], received_at=datetime(2026, 9, 4, tzinfo=UTC))
    with pytest.raises(ValueError, match="raw"):
        combine_massive_evidence((current, replace(archived, pages=(b"{}",))), as_of=AS_OF)
    with pytest.raises(ValueError, match="future"):
        combine_massive_evidence((current,), as_of=datetime(2026, 9, 6, tzinfo=UTC))


def test_archive_window_rejects_normalized_rows_not_supported_by_raw_pages():
    current = part([(date(2024, 9, 6), 20)])
    truthful = part([(date(2024, 9, 5), 10)], received_at=datetime(2026, 9, 4, tzinfo=UTC))
    forged = part([(date(2024, 9, 5), 11)], received_at=datetime(2026, 9, 4, tzinfo=UTC))
    receipt = EvidenceReceipt.create(
        request=REQUEST,
        page_checksums=truthful.receipt.page_checksums,
        rows=forged.rows,
        received_at=forged.receipt.received_at,
        parser_version=forged.receipt.parser_version,
    )
    with pytest.raises(ValueError, match="raw"):
        combine_massive_evidence(
            (current, replace(forged, receipt=receipt, pages=truthful.pages)), as_of=AS_OF
        )


def test_repository_recovers_archived_window_without_a_new_vendor_request(tmp_path):
    from us_stock_quant.infrastructure.alpaca_sip_provider import CapturedEvidence
    from us_stock_quant.infrastructure.database import Database
    from us_stock_quant.infrastructure.market_evidence_repositories import MarketEvidenceRepository
    from us_stock_quant.infrastructure.market_evidence_store import MarketEvidenceStore

    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    repository = MarketEvidenceRepository(database, MarketEvidenceStore(tmp_path))
    archived = part(
        [(date(2024, 9, 5), 10), (date(2024, 9, 6), 19)],
        received_at=datetime(2026, 9, 4, tzinfo=UTC),
    )
    current = part([(date(2024, 9, 6), 20)])

    class Provider:
        def __init__(self, source):
            self.source = source

        def fetch(self, request):
            assert request == self.source.request
            return CapturedEvidence(
                request=request,
                rows=self.source.rows,
                pages=tuple(
                    CapturedPage.from_bytes(i + 1, raw) for i, raw in enumerate(self.source.pages)
                ),
                received_at=self.source.receipt.received_at,
                parser_version=self.source.receipt.parser_version,
            )

    try:
        repository.capture(REQUEST, Provider(archived))
        receipt = repository.capture(REQUEST, Provider(current))
        result = repository.massive_window(receipt.id, as_of=AS_OF)
        assert result.receipt_ids == (current.receipt.id, archived.receipt.id)
        assert [row.close for row in result.rows] == [10, 20]
        assert repository.massive_window(receipt.id, as_of=AS_OF) == result
        from us_stock_quant.application.authoritative_market_data import (
            AuthoritativeMarketDataService,
        )
        from us_stock_quant.application.market_reconciliation import MarketEvidenceReconciler

        service = AuthoritativeMarketDataService(
            usage_authority=object(),
            market_evidence=repository,
            corporate_actions=object(),
            reconciler=MarketEvidenceReconciler(),
            massive_provider=Provider(current),
            clock=lambda: AS_OF,
        )
        secondary = service._secondary_evidence(REQUEST)
        assert [row.close for row in secondary[1]] == [10, 20]
        assert set(secondary[2]["receipt_id"]) == {result.reconciliation_receipt_id}
        from types import SimpleNamespace

        from tests.scripts.test_verify_live_data_authority import _verifier_module

        verifier = _verifier_module()
        source = SimpleNamespace(
            grant=SimpleNamespace(provider="massive_bars", dataset="us_equity_daily_bars"),
            evidence_ids=result.receipt_ids,
            content_checksum=result.content_checksum,
            row_count=result.source_row_count,
        )
        aggregate = SimpleNamespace(
            coverage_start=REQUEST.start,
            coverage_end=REQUEST.end,
            raw_sha256=result.raw_checksum,
            parser_version=result.parser_version,
            received_at=result.received_at,
        )
        assert (
            verifier._verified_market_rows(
                source=source,
                aggregate=aggregate,
                market_repository=repository,
                database=database,
            )
            == 3
        )
        source.evidence_ids = tuple(reversed(result.receipt_ids))
        # SourceEvidence canonicalizes IDs as a set; priority comes from the
        # frozen content checksum, never from the serialized ID order.
        assert (
            verifier._verified_market_rows(
                source=source,
                aggregate=aggregate,
                market_repository=repository,
                database=database,
            )
            == 3
        )
        source.content_checksum = "0" * 64
        with pytest.raises(verifier.IntegrityFailure):
            verifier._verified_market_rows(
                source=source,
                aggregate=aggregate,
                market_repository=repository,
                database=database,
            )
    finally:
        database.engine.dispose()

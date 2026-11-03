# ruff: noqa: E402
from __future__ import annotations

import importlib.util
import json
import sys
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

BACKEND_ROOT = Path(__file__).resolve().parents[2]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from tests.authority_fixtures import FakeAuthoritativeMarketData
from tests.scripts.test_verify_live_data_authority import (
    ROOT,
    _CapturedProvider,
    _ReceiptBackedMarketData,
    _runtime_with_authority,
    _verifier_module,
)
from us_stock_quant.application.authoritative_market_data import AuthoritativeMarketDataService
from us_stock_quant.application.container import Container
from us_stock_quant.application.market_reconciliation import MarketEvidenceReconciler
from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.market_evidence import MarketEvidenceRow
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.alpaca_sip_provider import CapturedEvidence, CapturedPage
from us_stock_quant.infrastructure.orm import DataSnapshotORM


def test_archived_window_repair_is_append_only_and_independently_verifiable(tmp_path, monkeypatch):
    original_fetch = _CapturedProvider.fetch
    original_build = _ReceiptBackedMarketData.build
    original_base_build = FakeAuthoritativeMarketData.build

    def trading_session_build(self, **kwargs):
        result = original_base_build(self, **kwargs)
        calendar = TradingCalendar()
        valid = result.bars["session"].map(
            lambda value: calendar.is_session(value.date() if hasattr(value, "date") else value)
        )
        return replace(result, bars=result.bars.loc[valid].reset_index(drop=True))

    def fetch(self, request):
        if request.provider != "massive_bars":
            return original_fetch(self, request)
        calendar = TradingCalendar()
        rows = tuple(
            MarketEvidenceRow.daily_bar(
                ticker=row.ticker,
                session=row.session,
                open=row.open,
                high=row.high,
                low=row.low,
                close=row.close,
                volume=row.volume,
                trade_count=row.trade_count,
                vwap=row.vwap,
                available_at=calendar.session_close(row.session),
            )
            for row in self.rows
        )
        pages = tuple(
            CapturedPage.from_bytes(
                index + 1,
                json.dumps(
                    {
                        "ticker": ticker,
                        "adjusted": False,
                        "status": "OK",
                        "results": [
                            {
                                "t": int(
                                    datetime.combine(
                                        row.session, time(), ZoneInfo("America/New_York")
                                    ).timestamp()
                                    * 1000
                                ),
                                "o": row.open,
                                "h": row.high,
                                "l": row.low,
                                "c": row.close,
                                "v": row.volume,
                                "n": row.trade_count,
                                "vw": row.vwap,
                            }
                            for row in rows
                            if row.ticker == ticker
                        ],
                    }
                ).encode(),
            )
            for index, ticker in enumerate(request.symbols)
        )
        return CapturedEvidence(
            request=request,
            rows=rows,
            pages=pages,
            received_at=self.received_at,
            parser_version="massive-raw-bars-v1",
        )

    def rolling_build(self, **kwargs):
        result = original_build(self, **kwargs)
        old_id = result.secondary_receipt_ids[0]
        request = self.repository.request(old_id)
        rows = self.repository.daily_bars(old_id)
        first = min(row.session for row in rows)
        partial = tuple(row for row in rows if row.session != first)
        receipt = self.repository.capture(
            request, _CapturedProvider(request, partial, kwargs["as_of"])
        )
        primary = tuple(
            row
            for row in self.repository.daily_bars(result.primary_receipt_id)
            if row.ticker in request.symbols and request.start <= row.session <= request.end
        )
        frame = AuthoritativeMarketDataService._reconciliation_frame
        reconciliation = MarketEvidenceReconciler().reconcile(
            frame(primary, result.primary_receipt_id),
            frame(partial, receipt.id),
        )
        return replace(
            result,
            secondary_receipt_id=receipt.id,
            secondary_receipt_ids=(receipt.id,),
            secondary_raw_checksum=canonical_checksum(list(receipt.page_checksums)),
            secondary_parser_version=receipt.parser_version,
            secondary_received_at=receipt.received_at,
            secondary_content_checksum=receipt.content_checksum,
            secondary_row_count=len(partial),
            reconciliation=reconciliation,
        )

    monkeypatch.setattr(_CapturedProvider, "fetch", fetch)
    monkeypatch.setattr(FakeAuthoritativeMarketData, "build", trading_session_build)
    monkeypatch.setattr(_ReceiptBackedMarketData, "build", rolling_build)
    runtime = _runtime_with_authority(tmp_path)
    spec = importlib.util.spec_from_file_location(
        "repair_massive_window", ROOT / "scripts/repair-massive-window.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    container = Container.for_demo(runtime)
    try:
        with container.database.session_factory() as session:
            old = session.scalar(select(DataSnapshotORM).where(DataSnapshotORM.active.is_(True)))
            assert old is not None
            old_id, old_manifest = old.id, deepcopy(old.manifest_json)
        new_id = module.repair(container, runtime, old_id)
        assert new_id != old_id
        report = _verifier_module()._runtime_report(runtime, now=datetime.now(ZoneInfo("UTC")))
        assert report["formal_data_available"] is True
        assert report["reconciliation"]["coverage_ratio"] == 1.0
        with container.database.session_factory() as session:
            old = session.get(DataSnapshotORM, old_id)
            new = session.get(DataSnapshotORM, new_id)
            assert old is not None and new is not None
            assert old.manifest_json == old_manifest and not old.active and new.active
            assert (
                new.manifest_json["metadata"]["authority_correction"]["source_snapshot_id"]
                == old_id
            )
            assert new.manifest_json["files"] == old_manifest["files"]
        with pytest.raises(ValueError, match="active snapshot changed"):
            module.repair(container, runtime, old_id)
    finally:
        container.close()

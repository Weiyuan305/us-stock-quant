from __future__ import annotations

import hashlib
import sqlite3
from datetime import UTC, date, datetime

from us_stock_quant.application.container import Container
from us_stock_quant.application.operations import (
    OperationPhaseOutcome,
    OperationsOrchestrator,
    OperationsSchedule,
)
from us_stock_quant.domain.market_evidence import EvidenceRequest, MarketEvidenceRow
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.alpaca_sip_provider import CapturedEvidence, CapturedPage
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.market_evidence_repositories import MarketEvidenceRepository
from us_stock_quant.infrastructure.market_evidence_store import MarketEvidenceStore
from us_stock_quant.infrastructure.operations_repository import OperationsRepository
from us_stock_quant.infrastructure.schema_revision import CURRENT_SCHEMA_REVISION
from us_stock_quant.infrastructure.settings import ProviderSettings

NOW = datetime(2026, 8, 24, 22, tzinfo=UTC)
SESSION = date(2026, 8, 24)
REQUEST = EvidenceRequest.sip_daily_bars(("AAPL", "SPY"), SESSION, SESSION)
PAGE = b'{"bars":{"AAPL":[],"SPY":[]},"next_page_token":null}'


class _OfflineSip:
    def fetch(self, request: EvidenceRequest) -> CapturedEvidence:
        assert request == REQUEST
        rows = tuple(
            MarketEvidenceRow.daily_bar(
                session=SESSION,
                ticker=ticker,
                open=price - 1,
                high=price + 1,
                low=price - 2,
                close=price,
                volume=10_000_000,
                trade_count=100_000,
                vwap=price - 0.25,
                available_at=NOW,
            )
            for ticker, price in (("AAPL", 227.4), ("SPY", 645.1))
        )
        return CapturedEvidence(
            request=request,
            pages=(CapturedPage(1, PAGE, hashlib.sha256(PAGE).hexdigest()),),
            rows=rows,
            received_at=NOW,
        )


def test_due_operation_receipt_and_backup_restore_one_exact_runtime(tmp_path) -> None:  # type: ignore[no-untyped-def]
    runtime = tmp_path / "runtime"
    container = Container.for_demo(
        runtime,
        inline_runs=True,
        provider_settings=ProviderSettings(news_background_enabled=False),
    )
    try:
        evidence = MarketEvidenceRepository(
            container.database,
            MarketEvidenceStore(runtime),
            provider=_OfflineSip(),
        )
        container.market_evidence = evidence
        receipt = evidence.capture(REQUEST)
        assert evidence.daily_bars(receipt.id)[0].ticker == "AAPL"

        calls: list[str] = []

        def handler(phase: str):
            def run(_target: date, _identity: str) -> OperationPhaseOutcome:
                calls.append(phase)
                return OperationPhaseOutcome.succeeded(
                    canonical_checksum({"phase": phase, "receipt": receipt.id})
                )

            return run

        operations = OperationsOrchestrator(
            OperationsRepository(container.database),
            schedule=OperationsSchedule(),
            handlers={phase: handler(phase) for phase in OperationsOrchestrator.PHASES},
            owner="offline-integration",
            clock=lambda: NOW,
        )
        run = operations.run_due()
        assert run.status == "succeeded"
        assert run.target_session == SESSION
        assert calls == list(OperationsOrchestrator.PHASES)
        assert operations.status().last_completed_session == SESSION

        backup = container.backups.create("daily")
        restored = container.backups.restore(backup.backup_id, tmp_path / "restored")
        assert restored.database_integrity == "ok"
        assert restored.foreign_keys == "ok"
        assert restored.schema_revision == CURRENT_SCHEMA_REVISION
        with sqlite3.connect(restored.path / "quant.sqlite3") as database:
            assert database.execute("SELECT count(*) FROM market_evidence_receipts").fetchone() == (
                1,
            )
            assert database.execute("SELECT count(*) FROM operations_runs").fetchone() == (1,)
        restored_database = Database.from_path(restored.path / "quant.sqlite3")
        try:
            restored_evidence = MarketEvidenceRepository(
                restored_database,
                MarketEvidenceStore(restored.path),
            )
            assert restored_evidence.daily_bars(receipt.id) == evidence.daily_bars(receipt.id)
        finally:
            restored_database.engine.dispose()
    finally:
        container.close()

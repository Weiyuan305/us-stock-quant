from datetime import UTC, date, datetime, timedelta

import pandas as pd

from us_stock_quant.application.data_bootstrap import DataBootstrapService
from us_stock_quant.domain.data_authority import DataUsageGrant
from us_stock_quant.infrastructure.data_bootstrap_repositories import DataBootstrapRepository
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.provider_errors import ProviderError
from us_stock_quant.infrastructure.twelve_data_history_provider import TwelveDataDailyCapture

NOW = datetime(2026, 8, 28, 12, tzinfo=UTC)
START = date(2026, 8, 26)
END = date(2026, 8, 27)


class UsageAuthority:
    def resolve(self, **_kwargs):  # type: ignore[no-untyped-def]
        return DataUsageGrant.create(
            provider="twelve_data_bars",
            dataset="us_equity_daily_bars",
            license_attestation_id="c" * 64,
            permissions=("historical_backtest", "raw_storage", "derived_storage"),
            expires_at=NOW + timedelta(days=365),
        )


class EvidenceStore:
    def __init__(self) -> None:
        self.receipts = []  # type: ignore[var-annotated]

    def publish(self, receipt, capture, **permissions):  # type: ignore[no-untyped-def]
        self.receipts.append((receipt, capture, permissions))


class HistoryProvider:
    def __init__(self) -> None:
        self.error: ProviderError | None = None

    def daily_bars(self, symbol, start, end, *, adjust):  # type: ignore[no-untyped-def]
        if self.error is not None:
            raise self.error
        available = datetime(2026, 8, 27, 20, tzinfo=UTC)
        frame = pd.DataFrame(
            [
                {
                    "session": END,
                    "ticker": symbol,
                    "open": 34.5,
                    "high": 36.0,
                    "low": 34.25,
                    "close": 35.75,
                    "volume": 1200.0,
                    "available_at": available,
                }
            ]
        )
        return TwelveDataDailyCapture(
            symbol=symbol,
            start=start,
            end=end,
            adjust=adjust,
            frame=frame,
            raw_content=b"raw",
            raw_sha256="a" * 64,
            normalized_sha256="b" * 64,
            received_at=NOW,
            available_at=available,
            credit_cost=1,
        )


def _service(tmp_path):  # type: ignore[no-untyped-def]
    database = Database.from_path(tmp_path / "bootstrap.sqlite3")
    database.initialize()
    repository = DataBootstrapRepository(database)
    provider = HistoryProvider()
    evidence_store = EvidenceStore()
    service = DataBootstrapService(
        repository,
        provider,
        UsageAuthority(),
        evidence_store,
        clock=lambda: NOW,
    )
    return service, repository, provider, evidence_store


def test_bootstrap_rate_limit_is_persisted_and_resumes_provider_queue_next_hour(
    tmp_path,
) -> None:  # type: ignore[no-untyped-def]
    service, repository, provider, _store = _service(tmp_path)
    service.enqueue_scope(("INTC", "AAPL"), START, END, holding_symbols=("INTC",))
    provider.error = ProviderError(
        "limited",
        category="rate_limited",
        retryable=True,
        retry_after_seconds=3600,
        consumed_requests=1,
        provider="twelve_data_bars",
        dataset="us_equity_daily_bars",
    )

    result = service.run_once(limit=1)

    assert result.blocking_reasons == ("rate_limited",)
    assert repository.progress(NOW).completed == 0
    assert repository.claim_next(NOW) is None
    assert repository.claim_next(NOW + timedelta(hours=1)) is not None


def test_bootstrap_persists_receipt_and_prioritizes_holding(tmp_path) -> None:  # type: ignore[no-untyped-def]
    service, repository, _provider, store = _service(tmp_path)
    service.enqueue_scope(
        ("AAPL", "INTC"),
        START,
        END,
        holding_symbols=("INTC",),
        decision_symbols=("AAPL",),
    )

    result = service.run_once(limit=1)

    assert result.completed == 1
    assert result.total == 2
    assert len(store.receipts) == 1
    receipt = store.receipts[0][0]
    assert receipt.symbol == "INTC"
    assert repository.receipt(receipt.id) == receipt

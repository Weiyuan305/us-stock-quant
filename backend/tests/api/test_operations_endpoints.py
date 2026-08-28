from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace

import pandas as pd
from fastapi.testclient import TestClient

from us_stock_quant.api.app import create_app
from us_stock_quant.api.routes import operations as operations_routes
from us_stock_quant.api.routes.operations import _sip_state
from us_stock_quant.application.operations import (
    OperationsExecutionResult,
    OperationsOrchestrator,
    OperationsRuntimeStatus,
)
from us_stock_quant.domain.models import DataMode, DataState, SnapshotRef
from us_stock_quant.infrastructure.settings import ProviderSettings


def test_operations_status_is_strict_safe_live_only_and_truthful(tmp_path) -> None:  # type: ignore[no-untyped-def]
    app = create_app(
        runtime_path=tmp_path / "runtime",
        provider_settings=ProviderSettings(),
    )
    response = TestClient(app).get("/api/v1/operations/status")

    assert response.status_code == 200
    value = response.json()
    assert set(value) == {
        "service",
        "runner",
        "last_completed_session",
        "current_run",
        "next_due_at",
        "evidence",
        "backup",
        "maturity",
        "limitations",
        "generated_at",
    }
    assert value["service"] == "running"
    assert value["runner"] == "idle"
    assert value["last_completed_session"] is None
    assert value["current_run"] is None
    assert value["evidence"] == {
        "state": "unavailable",
        "sip": "unavailable",
        "corporate_actions": "unavailable",
        "sec": "unavailable",
        "latest_receipt_at": None,
    }
    assert value["backup"] == {
        "state": "unavailable",
        "latest_backup_id": None,
        "last_verified_at": None,
    }
    assert value["maturity"] == {
        "monthly_observations": 0,
        "monthly_required": 20,
        "shadow_sessions": 0,
        "shadow_required": 63,
    }
    assert value["limitations"] == [
        "sip_evidence_unavailable",
        "corporate_action_evidence_unavailable",
        "sec_evidence_unavailable",
        "backup_unavailable",
        "observations_immature",
    ]
    for field in ("next_due_at", "generated_at"):
        assert datetime.fromisoformat(value[field]).utcoffset() is not None
    assert "error_raw" not in response.text
    assert "api_key" not in response.text


def test_operations_status_accepts_every_fixed_operation_phase(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    app = create_app(
        runtime_path=tmp_path / "runtime",
        provider_settings=ProviderSettings(),
    )
    observed = datetime(2026, 8, 28, 12, tzinfo=UTC)
    current = OperationsExecutionResult(
        id="operation-run",
        target_session=date(2026, 8, 27),
        status="partial",
        phases=OperationsOrchestrator.PHASES,
        safe_failure=None,
        output_checksum=None,
    )
    runtime = OperationsRuntimeStatus(
        runner="idle",
        last_completed_session=date(2026, 8, 27),
        current_run=current,
        next_due_at=observed,
        generated_at=observed,
    )
    monkeypatch.setattr(app.state.container.operations, "status", lambda _now: runtime)

    response = TestClient(app).get("/api/v1/operations/status")

    assert response.status_code == 200
    assert response.json()["current_run"]["phases"] == list(OperationsOrchestrator.PHASES)


def test_operations_status_reports_corrupt_backup_without_failing_the_page(tmp_path) -> None:  # type: ignore[no-untyped-def]
    runtime = tmp_path / "runtime"
    app = create_app(runtime_path=runtime, provider_settings=ProviderSettings())
    backup = app.state.container.backups.create("daily")
    (runtime / "backups" / backup.backup_id / "quant.sqlite3").write_bytes(b"corrupt")

    response = TestClient(app).get("/api/v1/operations/status")

    assert response.status_code == 200
    value = response.json()
    assert value["backup"] == {
        "state": "stale",
        "latest_backup_id": None,
        "last_verified_at": None,
    }
    assert "backup_unavailable" in value["limitations"]
    assert "backup integrity validation failed" not in response.text


def test_sip_status_requires_current_complete_live_universe_evidence() -> None:
    latest_session = date(2026, 8, 21)

    class Data:
        def active_snapshot(self, mode):  # type: ignore[no-untyped-def]
            assert mode is DataMode.LIVE
            return SnapshotRef("live-snapshot", mode, latest_session, DataState.FRESH)

        def read_frame(self, name, mode):  # type: ignore[no-untyped-def]
            assert name == "bars"
            assert mode is DataMode.LIVE
            return pd.DataFrame({"ticker": ["AAPL", "MSFT"]})

    class Portfolios:
        def default(self, mode):  # type: ignore[no-untyped-def]
            assert mode is DataMode.LIVE
            return {"positions": [{"ticker": "INTC"}]}

    class Evidence:
        def request(self, receipt_id):  # type: ignore[no-untyped-def]
            assert receipt_id == "receipt"
            return SimpleNamespace(
                symbols=("AAPL", "SPY"),
                end=latest_session,
            )

        def daily_bars(self, receipt_id):  # type: ignore[no-untyped-def]
            assert receipt_id == "receipt"
            return (
                SimpleNamespace(ticker="AAPL", session=latest_session),
                SimpleNamespace(ticker="SPY", session=latest_session),
            )

    container = SimpleNamespace(
        data=Data(),
        portfolios=Portfolios(),
        market_evidence=Evidence(),
    )

    assert _sip_state(container, SimpleNamespace(id="receipt")) == "stale"

    class CompleteEvidence(Evidence):
        def request(self, receipt_id):  # type: ignore[no-untyped-def]
            assert receipt_id == "receipt"
            return SimpleNamespace(
                symbols=("AAPL", "INTC", "MSFT", "QQQ", "SPY"),
                end=latest_session,
            )

        def daily_bars(self, receipt_id):  # type: ignore[no-untyped-def]
            assert receipt_id == "receipt"
            return tuple(
                SimpleNamespace(ticker=ticker, session=latest_session)
                for ticker in ("AAPL", "INTC", "MSFT", "QQQ", "SPY")
            )

    container.market_evidence = CompleteEvidence()
    assert _sip_state(container, SimpleNamespace(id="receipt")) == "healthy"


def test_corporate_status_uses_current_receipts_and_treats_confirmed_absence_as_healthy() -> None:
    assert hasattr(operations_routes, "_corporate_state")
    corporate_state = operations_routes._corporate_state
    latest_session = date(2026, 8, 21)

    class Data:
        def active_snapshot(self, mode):  # type: ignore[no-untyped-def]
            assert mode is DataMode.LIVE
            return SnapshotRef("live-snapshot", mode, latest_session, DataState.FRESH)

        def read_frame(self, name, mode):  # type: ignore[no-untyped-def]
            assert name == "bars"
            assert mode is DataMode.LIVE
            return pd.DataFrame({"ticker": ["AAPL", "MSFT"]})

    class Portfolios:
        def default(self, mode):  # type: ignore[no-untyped-def]
            assert mode is DataMode.LIVE
            return {"positions": [{"ticker": "INTC"}]}

    class Evidence:
        def request(self, receipt_id):  # type: ignore[no-untyped-def]
            assert receipt_id in {"alpaca", "massive"}
            return SimpleNamespace(
                kind="corporate_actions",
                symbols=("AAPL", "INTC", "MSFT", "QQQ", "SPY"),
                start=latest_session,
                end=latest_session,
            )

    container = SimpleNamespace(
        data=Data(),
        portfolios=Portfolios(),
        market_evidence=Evidence(),
    )
    massive = SimpleNamespace(id="massive", provider="massive_corporate_actions")
    alpaca = SimpleNamespace(id="alpaca", provider="alpaca_corporate_actions")

    assert corporate_state(container, (massive,), ()) == "partial"
    assert corporate_state(container, (alpaca, massive), ()) == "healthy"
    assert (
        corporate_state(
            container,
            (alpaca, massive),
            (
                SimpleNamespace(
                    effective_date=latest_session,
                    status="conflict",
                ),
            ),
        )
        == "partial"
    )
    assert (
        corporate_state(
            container,
            (alpaca, massive),
            (
                SimpleNamespace(
                    ticker="AAPL",
                    action_type="dividend",
                    effective_date=latest_session,
                    status="single_source",
                    created_at=datetime(2026, 8, 21, 20, 0),
                    checksum="a",
                ),
                SimpleNamespace(
                    ticker="AAPL",
                    action_type="dividend",
                    effective_date=latest_session,
                    status="confirmed",
                    created_at=datetime(2026, 8, 21, 20, 1),
                    checksum="b",
                ),
            ),
        )
        == "healthy"
    )

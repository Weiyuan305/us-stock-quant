from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace

import pandas as pd
import pytest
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
from us_stock_quant.infrastructure.runtime_backup import LatestBackupStatus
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


def test_operations_status_reports_corrupt_manifest_without_failing_the_page(tmp_path) -> None:  # type: ignore[no-untyped-def]
    runtime = tmp_path / "runtime"
    app = create_app(runtime_path=runtime, provider_settings=ProviderSettings())
    app.state.container.backups.create("daily")
    latest = app.state.container.backups.create("daily")
    manifest = runtime / "backups" / latest.backup_id / "manifest.json"
    manifest.write_bytes(manifest.read_bytes() + b" ")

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


def test_operations_status_reports_missing_latest_directory_as_stale(tmp_path) -> None:  # type: ignore[no-untyped-def]
    runtime = tmp_path / "runtime"
    app = create_app(runtime_path=runtime, provider_settings=ProviderSettings())
    app.state.container.backups.create("daily")
    latest = app.state.container.backups.create("daily")
    (runtime / "backups" / latest.backup_id).rename(runtime / "missing-latest-backup")

    response = TestClient(app).get("/api/v1/operations/status")

    assert response.status_code == 200
    assert response.json()["backup"] == {
        "state": "stale",
        "latest_backup_id": None,
        "last_verified_at": None,
    }
    assert "backup_unavailable" in response.json()["limitations"]


def test_operations_status_does_not_run_full_backup_verification(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    runtime = tmp_path / "runtime"
    app = create_app(runtime_path=runtime, provider_settings=ProviderSettings())
    backups = app.state.container.backups
    older = backups.create("daily")
    latest = backups.create("daily")
    original_verify = backups.verify
    verified: list[str] = []

    def record_verify(backup_id: str):  # type: ignore[no-untyped-def]
        verified.append(backup_id)
        return original_verify(backup_id)

    monkeypatch.setattr(backups, "verify", record_verify)

    response = TestClient(app).get("/api/v1/operations/status")

    assert response.status_code == 200
    assert response.json()["backup"]["latest_backup_id"] == latest.backup_id
    assert response.json()["backup"]["state"] == "healthy"
    assert (
        datetime.fromisoformat(response.json()["backup"]["last_verified_at"]) >= latest.created_at
    )
    assert verified == []
    assert older.backup_id not in verified


def test_operations_status_marks_a_never_verified_backup_stale(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    runtime = tmp_path / "runtime"
    app = create_app(runtime_path=runtime, provider_settings=ProviderSettings())
    backups = app.state.container.backups
    backup = backups.create("daily")
    monkeypatch.setattr(
        backups,
        "latest_status",
        lambda: LatestBackupStatus(manifest=backup, verified_at=None),
    )

    response = TestClient(app).get("/api/v1/operations/status")

    assert response.status_code == 200
    assert response.json()["backup"] == {
        "state": "stale",
        "latest_backup_id": backup.backup_id,
        "last_verified_at": None,
    }
    assert "backup_unavailable" in response.json()["limitations"]


def test_operations_status_reports_last_full_verification_after_member_tampering(tmp_path) -> None:  # type: ignore[no-untyped-def]
    runtime = tmp_path / "runtime"
    app = create_app(runtime_path=runtime, provider_settings=ProviderSettings())
    backups = app.state.container.backups
    backup = backups.create("daily")
    before = TestClient(app).get("/api/v1/operations/status").json()["backup"]
    member = runtime / "backups" / backup.backup_id / "quant.sqlite3"
    member.write_bytes(member.read_bytes() + b"corrupt")

    response = TestClient(app).get("/api/v1/operations/status")

    assert response.status_code == 200
    status = response.json()["backup"]
    assert status["state"] == "healthy"
    assert status["latest_backup_id"] == backup.backup_id
    assert status["last_verified_at"] == before["last_verified_at"]
    with pytest.raises(ValueError, match="backup integrity validation failed"):
        backups.verify(backup.backup_id)


def test_sip_status_requires_current_complete_live_universe_evidence() -> None:
    latest_session = date(2026, 8, 21)

    class Data:
        def active_snapshot(self, mode):  # type: ignore[no-untyped-def]
            assert mode is DataMode.LIVE
            return SnapshotRef("live-snapshot", mode, latest_session, DataState.FRESH)

        def read_frame(self, name, mode):  # type: ignore[no-untyped-def]
            assert name == "universe"
            assert mode is DataMode.LIVE
            return pd.DataFrame({"ticker": ["AAPL", "MSFT"]})

    class Portfolios:
        def default(self, mode):  # type: ignore[no-untyped-def]
            assert mode is DataMode.LIVE
            return {"positions": [{"ticker": "INTC"}]}

    class Evidence:
        def daily_bar_coverage(  # type: ignore[no-untyped-def]
            self,
            receipt_id,
            session,
            symbols,
        ):
            assert receipt_id == "receipt"
            assert session == latest_session
            assert symbols == ("AAPL", "INTC", "MSFT", "QQQ", "SPY")
            return (
                SimpleNamespace(symbols=("AAPL", "SPY"), end=latest_session),
                frozenset(("AAPL", "SPY")),
            )

        def request(self, _receipt_id):  # type: ignore[no-untyped-def]
            raise AssertionError("operations status loaded the complete receipt")

        def daily_bars(self, _receipt_id):  # type: ignore[no-untyped-def]
            raise AssertionError("operations status loaded every stored bar")

    container = SimpleNamespace(
        data=Data(),
        portfolios=Portfolios(),
        market_evidence=Evidence(),
    )

    assert _sip_state(container, SimpleNamespace(id="receipt")) == "stale"

    class CompleteEvidence(Evidence):
        def daily_bar_coverage(  # type: ignore[no-untyped-def]
            self,
            receipt_id,
            session,
            symbols,
        ):
            assert receipt_id == "receipt"
            assert session == latest_session
            assert symbols == ("AAPL", "INTC", "MSFT", "QQQ", "SPY")
            return (
                SimpleNamespace(
                    symbols=("AAPL", "INTC", "MSFT", "QQQ", "SPY"),
                    end=latest_session,
                ),
                frozenset(("AAPL", "INTC", "MSFT", "QQQ", "SPY")),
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
            assert name == "universe"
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
    alpaca = SimpleNamespace(id="alpaca", provider="alpaca_corporate_actions")
    massive = SimpleNamespace(id="massive", provider="massive_corporate_actions")
    receipts = (alpaca, massive)

    assert corporate_state(container, receipts, ()) == "healthy"
    assert (
        corporate_state(
            container,
            receipts,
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
            receipts,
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
                    status="confirmed_primary",
                    created_at=datetime(2026, 8, 21, 20, 1),
                    checksum="b",
                ),
            ),
        )
        == "healthy"
    )

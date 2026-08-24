from __future__ import annotations

from datetime import datetime

from fastapi.testclient import TestClient

from us_stock_quant.api.app import create_app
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

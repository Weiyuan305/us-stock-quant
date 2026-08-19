from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from us_stock_quant.api.schemas import VersionedBacktestRequest


def test_versioned_backtest_request_is_exact_and_forbids_execution_controls() -> None:
    request = VersionedBacktestRequest(
        strategy_version_id="strategy-1",
        context_snapshot_id="context-1",
        protocol="promotion",
    )
    assert request.model_dump() == {
        "strategy_version_id": "strategy-1",
        "context_snapshot_id": "context-1",
        "protocol": "promotion",
    }
    with pytest.raises(ValidationError):
        VersionedBacktestRequest(
            strategy_version_id="strategy-1",
            context_snapshot_id="context-1",
            protocol="promotion",
            cost_bps=1.0,  # type: ignore[call-arg]
        )


def test_openapi_discriminates_versioned_backtests_from_legacy(client: TestClient) -> None:
    schema = client.get("/openapi.json").json()

    assert "/api/v1/backtests/versioned" in schema["paths"]
    legacy = schema["components"]["schemas"]["BacktestCreateRequest"]["properties"]
    versioned = schema["components"]["schemas"]["VersionedBacktestRequest"]["properties"]
    assert set(legacy) == {"mode", "cost_bps", "target_size"}
    assert set(versioned) == {
        "strategy_version_id",
        "context_snapshot_id",
        "protocol",
    }


def test_versioned_http_route_invokes_bound_production_service(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, str, str]] = []

    def create_versioned(
        strategy_version_id: str,
        context_snapshot_id: str,
        *,
        protocol: str,
    ) -> dict[str, object]:
        calls.append((strategy_version_id, context_snapshot_id, protocol))
        return {
            "id": "backtest-1",
            "strategy_version_id": strategy_version_id,
            "context_snapshot_id": context_snapshot_id,
            "protocol": protocol,
            "status": "completed",
            "scenarios": (),
            "metrics": None,
            "gates": (),
            "persisted": False,
            "checksum": "a" * 64,
        }

    monkeypatch.setattr(
        client.app.state.container.backtests,
        "create_versioned",
        create_versioned,
    )
    response = client.post(
        "/api/v1/backtests/versioned",
        json={
            "strategy_version_id": "strategy-1",
            "context_snapshot_id": "context-1",
            "protocol": "promotion",
        },
    )

    assert response.status_code == 202
    assert calls == [("strategy-1", "context-1", "promotion")]
    run = client.get(f"/api/v1/runs/{response.json()['run_id']}").json()
    assert run["state"] == "succeeded"
    assert run["result_id"] == "backtest-1"
    assert (
        client.post(
            "/api/v1/backtests/versioned",
            json={
                "strategy_version_id": "strategy-1",
                "context_snapshot_id": "context-1",
                "protocol": "promotion",
                "cost_bps": 1,
            },
        ).status_code
        == 422
    )

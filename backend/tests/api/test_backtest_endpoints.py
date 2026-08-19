from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from us_stock_quant.domain.errors import InsufficientDataError


def test_versioned_backtest_is_a_safe_background_run(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, str, str]] = []

    def create_versioned(
        strategy_version_id: str,
        context_snapshot_id: str,
        *,
        protocol: str,
    ) -> object:
        calls.append((strategy_version_id, context_snapshot_id, protocol))
        return type("Result", (), {"id": "backtest-1"})()

    monkeypatch.setattr(client.app.state.container.backtests, "create_versioned", create_versioned)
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


@pytest.mark.parametrize(
    "extra",
    (
        {"cost_bps": 1.0},
        {"holdout_sessions": 10},
        {"judge_policy": "loose"},
        {"hard_risk_policy_id": "unsafe"},
    ),
)
def test_versioned_backtest_rejects_execution_judge_and_risk_controls(
    client: TestClient, extra: dict[str, object]
) -> None:
    response = client.post(
        "/api/v1/backtests/versioned",
        json={
            "strategy_version_id": "strategy-1",
            "context_snapshot_id": "context-1",
            "protocol": "promotion",
            **extra,
        },
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


@pytest.mark.parametrize("field", ("strategy_version_id", "context_snapshot_id"))
def test_versioned_backtest_rejects_noncanonical_identifiers(
    client: TestClient, field: str
) -> None:
    body = {
        "strategy_version_id": "strategy-1",
        "context_snapshot_id": "context-1",
        "protocol": "promotion",
    }
    body[field] = "invalid\nidentity"

    response = client.post("/api/v1/backtests/versioned", json=body)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


def test_versioned_backtest_failure_is_fixed_and_does_not_echo_exception(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("Author" + "ization: " + "Bear" + "er must-not-survive")

    monkeypatch.setattr(client.app.state.container.backtests, "create_versioned", fail)
    response = client.post(
        "/api/v1/backtests/versioned",
        json={
            "strategy_version_id": "strategy-1",
            "context_snapshot_id": "context-1",
            "protocol": "promotion",
        },
    )

    assert response.status_code == 202
    run = client.get(f"/api/v1/runs/{response.json()['run_id']}").json()
    assert run["state"] == "failed"
    assert run["error"] == {
        "code": "run_failed",
        "message": "The background operation failed.",
        "details": {},
        "retryable": False,
    }
    assert "must-not-survive" not in str(run)


def test_versioned_backtest_maps_known_domain_failure_to_research_taxonomy(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_args: object, **_kwargs: object) -> object:
        raise InsufficientDataError("secret provider response")

    monkeypatch.setattr(client.app.state.container.backtests, "create_versioned", fail)
    response = client.post(
        "/api/v1/backtests/versioned",
        json={
            "strategy_version_id": "strategy-1",
            "context_snapshot_id": "context-1",
            "protocol": "promotion",
        },
    )

    run = client.get(f"/api/v1/runs/{response.json()['run_id']}").json()
    assert run["error"] == {
        "code": "insufficient_history",
        "message": "The required research history is incomplete.",
        "details": {},
        "retryable": False,
    }

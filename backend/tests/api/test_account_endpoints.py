from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from fastapi.testclient import TestClient


def test_account_transaction_profile_and_ledger_workflow(client: TestClient) -> None:
    created = client.post("/api/v1/accounts", json={"name": "Primary"})
    assert created.status_code == 201
    account_id = created.json()["id"]

    opening = client.post(
        f"/api/v1/accounts/{account_id}/transactions",
        json={
            "type": "opening_cash",
            "occurred_at": datetime(2026, 8, 26, tzinfo=UTC).isoformat(),
            "amount": "10000",
            "idempotency_key": "opening-cash-1",
        },
    )
    assert opening.status_code == 201
    buy = client.post(
        f"/api/v1/accounts/{account_id}/transactions",
        json={
            "type": "buy",
            "occurred_at": datetime(2026, 8, 26, 14, tzinfo=UTC).isoformat(),
            "ticker": "AAPL",
            "quantity": "10",
            "price": "100",
            "idempotency_key": "buy-aapl-1",
        },
    )
    assert buy.status_code == 201

    ledger = client.get(f"/api/v1/accounts/{account_id}/ledger")
    assert ledger.status_code == 200
    assert ledger.json()["cash"] == "9000"
    assert ledger.json()["positions"] == [
        {"ticker": "AAPL", "quantity": "10", "average_cost": "100"}
    ]

    profile = client.put(
        f"/api/v1/accounts/{account_id}/execution-profile",
        json={
            "share_mode": "whole",
            "quantity_increment": "1",
            "minimum_order_notional": "5",
            "cash_buffer_ratio": "0.10",
            "rebalance_band_ratio": "0.01",
            "fee_fixed": "1",
            "fee_rate": "0",
            "allow_unsettled_sale_proceeds": False,
        },
    )
    assert profile.status_code == 200
    assert profile.json()["version"] == 1
    active = client.get(f"/api/v1/accounts/{account_id}/execution-profile")
    assert active.status_code == 200
    assert active.json()["share_mode"] == "whole"


def test_transaction_reversal_preserves_history(client: TestClient) -> None:
    account_id = client.post("/api/v1/accounts", json={"name": "Reversal"}).json()["id"]
    transaction = client.post(
        f"/api/v1/accounts/{account_id}/transactions",
        json={
            "type": "opening_cash",
            "occurred_at": datetime(2026, 8, 26, tzinfo=UTC).isoformat(),
            "amount": "500",
            "idempotency_key": "opening-500",
        },
    ).json()

    reversed_response = client.post(
        f"/api/v1/accounts/{account_id}/transactions/{transaction['id']}/reverse",
        json={"idempotency_key": "reverse-opening-500"},
    )

    assert reversed_response.status_code == 201
    assert client.get(f"/api/v1/accounts/{account_id}/ledger").json()["cash"] == "0"
    history = client.get(f"/api/v1/accounts/{account_id}/transactions").json()["items"]
    assert len(history) == 2
    assert history[1]["type"] == "reversal"
    assert history[1]["reversal_of"] == transaction["id"]


def test_transaction_import_requires_preview_checksum_and_is_idempotent(
    client: TestClient,
) -> None:
    account_id = client.post("/api/v1/accounts", json={"name": "Imported"}).json()["id"]
    content = (
        "occurred_at,type,ticker,quantity,price,amount,currency,idempotency_key\n"
        "2026-08-25T00:00:00+00:00,opening_cash,,,,5000,USD,import-cash\n"
        "2026-08-26T14:00:00+00:00,buy,MSFT,2,400,,USD,import-msft\n"
    )
    preview = client.post(
        f"/api/v1/accounts/{account_id}/imports/preview",
        json={"source": "csv", "content": content},
    )

    assert preview.status_code == 200
    payload = preview.json()
    assert payload["valid"] is True
    assert payload["row_count"] == 2
    assert len(payload["checksum"]) == 64

    confirmed = client.post(
        f"/api/v1/accounts/{account_id}/imports/confirm",
        json={
            "source": "csv",
            "content": content,
            "preview_checksum": payload["checksum"],
        },
    )
    repeated = client.post(
        f"/api/v1/accounts/{account_id}/imports/confirm",
        json={
            "source": "csv",
            "content": content,
            "preview_checksum": payload["checksum"],
        },
    )

    assert confirmed.status_code == 201
    assert repeated.status_code == 200
    assert repeated.json()["id"] == confirmed.json()["id"]
    assert len(client.get(f"/api/v1/accounts/{account_id}/transactions").json()["items"]) == 2


def test_invalid_import_is_atomic_and_reports_rows(client: TestClient) -> None:
    account_id = client.post("/api/v1/accounts", json={"name": "Invalid import"}).json()["id"]
    content = (
        "occurred_at,type,ticker,quantity,price,amount,currency,idempotency_key\n"
        "2026-08-26T00:00:00+00:00,opening_cash,,,,1000,USD,valid\n"
        "bad-date,buy,AAPL,2,100,,USD,invalid\n"
    )

    preview = client.post(
        f"/api/v1/accounts/{account_id}/imports/preview",
        json={"source": "csv", "content": content},
    )

    assert preview.status_code == 200
    assert preview.json()["valid"] is False
    assert preview.json()["errors"][0]["row"] == 3
    assert client.get(f"/api/v1/accounts/{account_id}/transactions").json() == {"items": []}


def test_import_that_cannot_replay_is_rejected_atomically(client: TestClient) -> None:
    account_id = client.post("/api/v1/accounts", json={"name": "Replay guard"}).json()["id"]
    content = (
        "occurred_at,type,ticker,quantity,price,amount,currency,idempotency_key\n"
        "2026-08-26T14:00:00+00:00,sell,AAPL,2,100,,USD,impossible-sell\n"
    )
    preview = client.post(
        f"/api/v1/accounts/{account_id}/imports/preview",
        json={"source": "csv", "content": content},
    ).json()
    assert preview["valid"] is True

    confirmed = client.post(
        f"/api/v1/accounts/{account_id}/imports/confirm",
        json={
            "source": "csv",
            "content": content,
            "preview_checksum": preview["checksum"],
        },
    )

    assert confirmed.status_code == 422
    assert "insufficient shares" in confirmed.json()["error"]["message"]
    assert client.get(f"/api/v1/accounts/{account_id}/transactions").json() == {"items": []}


def test_import_that_would_make_cash_negative_is_rejected_atomically(
    client: TestClient,
) -> None:
    account_id = client.post("/api/v1/accounts", json={"name": "Cash constrained"}).json()["id"]
    content = (
        "occurred_at,type,ticker,quantity,price,amount,currency,idempotency_key\n"
        "2026-08-26T00:00:00+00:00,opening_cash,,,,100,USD,opening\n"
        "2026-08-27T14:00:00+00:00,buy,AAPL,2,60,,USD,unaffordable-buy\n"
    )
    preview = client.post(
        f"/api/v1/accounts/{account_id}/imports/preview",
        json={"source": "csv", "content": content},
    ).json()
    assert preview["valid"] is True

    confirmed = client.post(
        f"/api/v1/accounts/{account_id}/imports/confirm",
        json={
            "source": "csv",
            "content": content,
            "preview_checksum": preview["checksum"],
        },
    )

    assert confirmed.status_code == 422
    assert "insufficient cash" in confirmed.json()["error"]["message"]
    assert client.get(f"/api/v1/accounts/{account_id}/transactions").json() == {"items": []}


def test_today_separates_research_targets_from_executable_recommendations(
    client: TestClient,
) -> None:
    response = client.get("/api/v1/today/decision?mode=demo")
    assert response.status_code == 200
    body = response.json()
    assert "decision_readiness" in body
    for action in [*body["actions"], *body["holds"]]:
        assert "research_target_shares" in action
        assert "executable_shares" in action
        if body["decision_readiness"]["state"] != "manual_actionable":
            assert action["executable_shares"] is None
            assert action["executable_notional"] is None


def test_legacy_activation_rejects_missing_cost_basis_without_creating_account(
    client: TestClient,
) -> None:
    portfolio = client.post(
        "/api/v1/portfolio/import",
        json={
            "name": "Incomplete opening balances",
            "mode": "demo",
            "cash_balance_usd": 1000,
            "positions": [{"ticker": "AAPL", "shares": 2}],
        },
    ).json()
    before = client.get("/api/v1/accounts").json()["items"]

    response = client.post(
        "/api/v1/accounts",
        json={
            "name": "Incomplete",
            "portfolio_id": portfolio["id"],
            "activate_legacy": True,
        },
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"
    assert "cost basis" in response.json()["error"]["message"]
    assert client.get("/api/v1/accounts").json()["items"] == before


def test_account_daily_snapshots_and_insufficient_performance_are_explicit(
    client: TestClient,
) -> None:
    account_id = client.post("/api/v1/accounts", json={"name": "No history"}).json()["id"]

    snapshots = client.get(f"/api/v1/accounts/{account_id}/snapshots")
    performance = client.get(f"/api/v1/accounts/{account_id}/performance")

    assert snapshots.status_code == 200
    assert snapshots.json() == {"items": []}
    assert performance.status_code == 200
    assert performance.json()["state"] == "insufficient_history"
    assert performance.json()["time_weighted_return"] is None
    assert performance.json()["limitations"] == ["daily_valuation_history_insufficient"]


def test_sizing_challenger_endpoint_never_claims_activation(client: TestClient) -> None:
    container = client.app.state.container
    original = container.risk_budget_research
    container.risk_budget_research = SimpleNamespace(
        latest=lambda: {
            "candidate_id": "sizing-shrinkage-risk-budget-v1",
            "state": "research_only",
            "can_activate": False,
            "formal_strategy_changed": False,
            "promotion_gates": {"walk_forward": "not_run"},
        }
    )
    try:
        response = client.get("/api/v1/research/sizing-challengers")
    finally:
        container.risk_budget_research = original

    assert response.status_code == 200
    assert response.json()["state"] == "research_only"
    assert response.json()["can_activate"] is False
    assert response.json()["formal_strategy_changed"] is False

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from us_stock_quant.api.schemas import (
    BacktestCreateRequest,
    ExperimentCreateRequest,
    FactorStudyCreateRequest,
    PortfolioImportRequest,
    RefreshRequest,
    ScreeningCreateRequest,
    SignalCreateRequest,
)
from us_stock_quant.domain.models import DataMode


def test_live_data_refresh_routes_only_through_atomic_publication(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    container = client.app.state.container

    def publish():  # type: ignore[no-untyped-def]
        calls.append("live_publication.run")
        return type("Snapshot", (), {"id": "live-atomic"})()

    monkeypatch.setattr(container.live_publication, "run", publish)

    accepted = client.post("/api/v1/data/refresh", json={"mode": "live"})
    run = client.get(f"/api/v1/runs/{accepted.json()['run_id']}")

    assert accepted.status_code == 202
    assert calls == ["live_publication.run"]
    assert run.json()["state"] == "succeeded"
    assert run.json()["result_id"] == "live-atomic"


def test_product_write_requests_default_to_live_mode() -> None:
    assert RefreshRequest().mode is DataMode.LIVE
    assert ScreeningCreateRequest().mode is DataMode.LIVE
    assert BacktestCreateRequest().mode is DataMode.LIVE
    assert FactorStudyCreateRequest().mode is DataMode.LIVE
    assert ExperimentCreateRequest().mode is DataMode.LIVE
    assert SignalCreateRequest().mode is DataMode.LIVE
    assert SignalCreateRequest().strategy == "price-baseline-v2"
    assert (
        PortfolioImportRequest(
            name="Live Portfolio",
            positions=[{"ticker": "AAPL", "shares": 1}],
        ).mode
        is DataMode.LIVE
    )


@pytest.mark.parametrize("value", ["100", True, -0.01, 1.001, 1_000_000_000_000.01])
def test_portfolio_request_rejects_unsafe_cash_balance(value: object) -> None:
    with pytest.raises(ValidationError):
        PortfolioImportRequest(
            name="Invalid Cash",
            cash_balance_usd=value,
            positions=[{"ticker": "AAPL", "shares": 1}],
        )


def test_portfolio_request_distinguishes_missing_cash_from_explicit_zero() -> None:
    missing = PortfolioImportRequest(
        name="Missing Cash",
        positions=[{"ticker": "AAPL", "shares": 1}],
    )
    explicit_zero = PortfolioImportRequest(
        name="Zero Cash",
        cash_balance_usd=0,
        positions=[{"ticker": "AAPL", "shares": 1}],
    )

    assert missing.cash_balance_usd is None
    assert explicit_zero.cash_balance_usd == 0


def test_demo_system_market_screening_and_stock_endpoints(client: TestClient) -> None:
    status = client.get("/api/v1/data/status?mode=demo")
    assert status.status_code == 200
    assert status.json()["mode"] == "demo"
    assert status.json()["state"] == "fresh"

    market = client.get("/api/v1/market/overview?mode=demo")
    assert market.status_code == 200
    assert 0 <= market.json()["regime"]["score"] <= 100

    screening = client.get("/api/v1/screenings/latest?mode=demo")
    assert screening.status_code == 200
    payload = screening.json()
    assert payload["eligible_count"] >= 40
    assert sum(row["status"] == "candidate" for row in payload["rows"]) == 20

    ticker = next(row["ticker"] for row in payload["rows"] if row["eligible"])
    detail = client.get(f"/api/v1/stocks/{ticker}?mode=demo")
    bars = client.get(f"/api/v1/stocks/{ticker}/bars?range=1y&mode=demo")
    factors = client.get(f"/api/v1/stocks/{ticker}/factors?mode=demo")
    assert detail.status_code == bars.status_code == factors.status_code == 200
    assert detail.json()["ticker"] == ticker
    assert len(bars.json()["bars"]) >= 200
    assert factors.json()["total_score"] >= 0


def test_portfolio_backtest_and_research_endpoints(client: TestClient) -> None:
    imported = client.post(
        "/api/v1/portfolio/import",
        json={
            "name": "My Research Portfolio",
            "mode": "demo",
            "cash_balance_usd": 1250.5,
            "positions": [
                {"ticker": "AAPL", "shares": 10, "cost_basis": 150},
                {"ticker": "MSFT", "shares": 8, "cost_basis": 300},
                {"ticker": "INVALID", "shares": 5, "cost_basis": 10},
            ],
        },
    )
    assert imported.status_code == 201
    portfolio_id = imported.json()["id"]
    assert imported.json()["cash_balance_usd"] == 1250.5
    assert imported.json()["invalid_tickers"] == ["INVALID"]
    assert client.get("/api/v1/portfolio/default").json()["portfolio"] is None
    default_portfolio = client.get("/api/v1/portfolio/default?mode=demo").json()["portfolio"]
    assert default_portfolio["id"] == portfolio_id
    assert default_portfolio["cash_balance_usd"] == 1250.5

    analysis = client.get(f"/api/v1/portfolio/{portfolio_id}/analysis?mode=demo")
    assert analysis.status_code == 200
    assert analysis.json()["cash_balance_usd"] == 1250.5
    assert analysis.json()["volatility"] >= 0
    assert analysis.json()["actions"]
    positions = {item["ticker"]: item for item in analysis.json()["positions"]}
    assert positions["AAPL"]["shares"] == 10
    assert positions["AAPL"]["cost_basis"] == 150
    assert positions["AAPL"]["reference_price"] > 0

    backtest_run = client.post("/api/v1/backtests", json={"mode": "demo"})
    assert backtest_run.status_code == 202
    run = client.get(f"/api/v1/runs/{backtest_run.json()['run_id']}").json()
    assert run["state"] == "succeeded"
    backtest_id = run["result_id"]
    assert client.get(f"/api/v1/backtests/{backtest_id}").status_code == 200
    assert client.get(f"/api/v1/backtests/{backtest_id}/equity").json()["points"]
    assert client.get(f"/api/v1/backtests/{backtest_id}/trades").json()["trades"]
    evidence = client.get("/api/v1/research/strategy-evidence?mode=demo")
    assert evidence.status_code == 200
    assert set(evidence.json()) == {
        "strategy",
        "mode",
        "status",
        "backtest_id",
        "snapshot_id",
        "checks",
        "limitations",
        "created_at",
    }
    assert evidence.json()["backtest_id"] == backtest_id
    assert evidence.json()["status"] == "research_only"
    assert client.get("/api/v1/research/strategy-evidence").status_code == 409

    factor_run = client.post(
        "/api/v1/research/factors", json={"factor": "momentum", "mode": "demo"}
    )
    experiment_run = client.post(
        "/api/v1/research/experiments", json={"name": "Baseline Review", "mode": "demo"}
    )
    signal_run = client.post(
        "/api/v1/research/signals",
        json={"mode": "demo", "strategy": "current-multifactor-v1"},
    )
    for response in (factor_run, experiment_run, signal_run):
        assert response.status_code == 202
        assert (
            client.get(f"/api/v1/runs/{response.json()['run_id']}").json()["state"] == "succeeded"
        )

    assert client.get("/api/v1/backtests").json()["items"] == []
    assert client.get("/api/v1/backtests?mode=demo").json()["items"]
    factor_versions = client.get("/api/v1/research/factors").json()
    assert factor_versions["items"]
    assert set(factor_versions) == {"items", "next_cursor"}
    assert client.get("/api/v1/research/factors?mode=live").json()["items"] == []
    assert client.get("/api/v1/research/factors?mode=demo").json()["items"]
    assert client.get("/api/v1/research/experiments").json()["items"] == []
    experiments = client.get("/api/v1/research/experiments?mode=demo").json()["items"]
    assert experiments
    experiment_id = experiments[0]["id"]
    note = client.post(
        f"/api/v1/research/experiments/{experiment_id}/notes",
        json={"content": "Review holdout drawdown before changing the strategy."},
    )
    assert note.status_code == 201
    notes = client.get(f"/api/v1/research/experiments/{experiment_id}/notes")
    assert notes.json()["items"][0]["content"].startswith("Review holdout")
    assert client.get("/api/v1/research/signals").json()["batches"] == []
    assert client.get("/api/v1/research/signals?mode=demo").json()["batches"]


def test_today_decision_returns_snapshot_consistent_portfolio_evidence(
    client: TestClient,
) -> None:
    imported = client.post(
        "/api/v1/portfolio/import",
        json={
            "name": "Today's Portfolio",
            "mode": "demo",
            "positions": [
                {"ticker": "AAPL", "shares": 1, "cost_basis": 150},
                {"ticker": "MSFT", "shares": 1, "cost_basis": 300},
            ],
        },
    )
    assert imported.status_code == 201

    response = client.get("/api/v1/today/decision?mode=demo")

    assert response.status_code == 200
    payload = response.json()
    assert payload["mode"] == "demo"
    assert payload["snapshot_id"] == payload["status"]["snapshot_id"]
    assert payload["snapshot_id"] == payload["market"]["snapshot_id"]
    assert payload["snapshot_id"] == payload["screening"]["snapshot_id"]
    assert payload["portfolio"]["id"] == imported.json()["id"]
    assert {item["ticker"] for item in payload["actions"]} >= {"AAPL", "MSFT"}
    assert all("current_holding" in item for item in payload["actions"])


def test_openapi_exposes_every_required_route(client: TestClient) -> None:
    paths = set(client.get("/openapi.json").json()["paths"])
    assert paths >= {
        "/api/v1/health",
        "/api/v1/data/status",
        "/api/v1/data/refresh",
        "/api/v1/runs/{run_id}",
        "/api/v1/ai-research/status",
        "/api/v1/ai-research/runs",
        "/api/v1/ai-research/results/{result_id}",
        "/api/v1/market/overview",
        "/api/v1/today/decision",
        "/api/v1/providers/status",
        "/api/v1/quotes",
        "/api/v1/alerts",
        "/api/v1/screenings/latest",
        "/api/v1/screenings",
        "/api/v1/screenings/{screening_id}",
        "/api/v1/stocks/{ticker}",
        "/api/v1/stocks/{ticker}/bars",
        "/api/v1/stocks/{ticker}/factors",
        "/api/v1/portfolio/default",
        "/api/v1/portfolio/import",
        "/api/v1/portfolio/{portfolio_id}/analysis",
        "/api/v1/portfolio/{portfolio_id}/sync",
        "/api/v1/backtests",
        "/api/v1/backtests/{backtest_id}",
        "/api/v1/backtests/{backtest_id}/equity",
        "/api/v1/backtests/{backtest_id}/trades",
        "/api/v1/research/factors",
        "/api/v1/research/experiments",
        "/api/v1/research/experiments/{experiment_id}/notes",
        "/api/v1/research/signals",
        "/api/v1/research/strategy-evidence",
    }


def test_public_product_read_modes_default_to_live(client: TestClient) -> None:
    schema = client.get("/openapi.json").json()
    operations = (
        ("/api/v1/data/status", "get"),
        ("/api/v1/market/overview", "get"),
        ("/api/v1/today/decision", "get"),
        ("/api/v1/screenings/latest", "get"),
        ("/api/v1/stocks/{ticker}", "get"),
        ("/api/v1/stocks/{ticker}/bars", "get"),
        ("/api/v1/stocks/{ticker}/factors", "get"),
        ("/api/v1/portfolio/{portfolio_id}/analysis", "get"),
    )

    for path, method in operations:
        parameters = schema["paths"][path][method]["parameters"]
        mode = next(item for item in parameters if item["name"] == "mode")
        assert mode["schema"]["default"] == "live"

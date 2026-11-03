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

    def publish(*, progress):  # type: ignore[no-untyped-def]
        calls.append("live_publication.run")
        progress("wikimedia_completed", 0.2)
        progress("snapshot_published", 0.99)
        return type("Snapshot", (), {"id": "live-atomic"})()

    monkeypatch.setattr(container.live_publication, "run", publish)

    accepted = client.post("/api/v1/data/refresh", json={"mode": "live"})
    run = client.get(f"/api/v1/runs/{accepted.json()['run_id']}")

    assert accepted.status_code == 202
    assert calls == ["live_publication.run"]
    assert run.json()["state"] == "succeeded"
    assert run.json()["progress"] == 1.0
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


def _company_decision_payload() -> dict[str, object]:
    action = {
        "ticker": "AAPL",
        "company_name": "Apple Inc.",
        "action": "reduce",
        "side": "sell",
        "reason_code": "target_rebalance",
        "reason": "当前权重高于正式策略目标。",
        "rank": 3,
        "score": 0.72,
        "coverage": 0.95,
        "current_holding": True,
        "sector": "Technology",
        "current_shares": 20.0,
        "target_shares": 12.0,
        "share_delta": -8.0,
        "current_price": 190.0,
        "current_value": 3_800.0,
        "target_value": 2_280.0,
        "dollar_delta": -1_520.0,
        "current_weight": 0.38,
        "target_weight": 0.228,
        "weight_delta": -0.152,
        "cost_basis": 150.0,
        "unrealized_return": 0.266,
        "risk_share": 0.31,
        "price_session": "2026-08-20",
        "price_source": "latest_adjusted_close",
        "positive_drivers": ["盈利质量"],
        "risk_driver": "集中度",
        "factor_contributions": [],
        "factor_details": {
            "group_scores": {
                "momentum": 80.0,
                "quality": 85.0,
                "value": 55.0,
                "risk": 70.0,
            },
            "reason_codes": [],
        },
        "overlay_state": "base",
        "evidence": {
            "snapshot_id": "snapshot-company",
            "strategy_version_id": "strategy-company",
            "capital_evidence_checksum": "c" * 64,
            "news_state": "available",
            "ai_state": "partial",
        },
        "research_target_shares": 12.0,
        "research_target_notional": 2_280.0,
        "factor_availability": {
            "momentum": True,
            "quality": True,
            "value": True,
            "risk": True,
        },
        "executable_shares": None,
        "executable_notional": None,
        "executable_side": None,
        "execution_reason_codes": ["formal_backtest_missing"],
        "risk_exit": None,
        "planned_max_loss": None,
        "risk_budget": None,
        "kelly_cap": None,
    }
    return {
        "authority": {
            "decision_id": "decision-company",
            "schema_version": 2,
            "snapshot_id": "snapshot-company",
            "strategy_version_id": "strategy-company",
            "portfolio_id": "portfolio-company",
            "portfolio_checksum": "p" * 64,
            "capital_evidence_checksum": "c" * 64,
            "mode": "live",
            "session": "2026-08-20",
            "generated_at": "2026-08-20T20:00:00+00:00",
            "checksum": "d" * 64,
        },
        "decision_readiness": None,
        "execution_plan": None,
        "company": {
            "ticker": "AAPL",
            "name": "Apple Inc.",
            "sector": "Technology",
            "current_holding": True,
        },
        "official_decision": action,
        "portfolio_impact": {
            "portfolio_summary": {
                "portfolio_id": "portfolio-company",
                "position_count": 1,
                "cash_balance_usd": 1_000.0,
                "holdings_value": 3_800.0,
                "account_value": 4_800.0,
                "cash_weight": 0.525,
                "volatility": 0.2,
                "beta": 1.1,
                "maximum_drawdown": 0.15,
                "position_concentration": 0.38,
                "turnover": 0.18,
            },
            "rebalance": {
                "price_session": "2026-08-20",
                "price_basis": "latest_adjusted_close",
                "fractional_shares": True,
                "weight_tolerance": 0.005,
                "target_position_count": 20,
                "target_position_weight": 0.045,
                "sector_position_limit": 5,
                "recommended_buy_value": 0.0,
                "recommended_sell_value": 1_520.0,
                "target_cash_value": 2_520.0,
                "projected_cash_after": 2_520.0,
                "balance_basis": "provided_cash",
            },
            "current_value": 3_800.0,
            "target_value": 2_280.0,
            "dollar_delta": -1_520.0,
            "current_weight": 0.38,
            "target_weight": 0.228,
        },
        "price_and_factors": {
            "session": "2026-08-20",
            "source": "latest_adjusted_close",
            "price": 190.0,
            "rank": 3,
            "score": 0.72,
            "coverage": 0.95,
            "positive_drivers": ["盈利质量"],
            "risk_driver": "集中度",
            "factor_contributions": [],
            "factor_details": action["factor_details"],
        },
        "strategy_evidence": {
            "strategy_version_id": "strategy-company",
            "capital_evidence_checksum": "c" * 64,
            "capital_evidence_state": "capital_reference_ready",
            "state": "bound",
        },
        "news_evidence": {"state": "available"},
        "ai_research_evidence": {"state": "partial"},
        "history": [],
        "data_health": {"state": "partial", "limitations": []},
    }


def test_company_decision_routes_return_the_same_strict_record(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = _company_decision_payload()
    company = client.app.state.container.company_decisions
    monkeypatch.setattr(company, "get", lambda decision_id, ticker, **kwargs: payload)
    monkeypatch.setattr(company, "current", lambda ticker: payload)

    historical = client.get("/api/v1/today/decisions/decision-company/companies/AAPL")
    current = client.get("/api/v1/stocks/AAPL/decision")

    assert historical.status_code == current.status_code == 200
    assert historical.json() == current.json() == payload
    assert client.get("/api/v1/stocks/AAPL/decision?mode=demo").status_code == 409


def test_company_decision_route_preserves_a_review_history_without_a_target(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = _company_decision_payload()
    payload["history"] = [
        {
            "decision_id": "decision-review",
            "schema_version": 2,
            "session": "2026-08-20",
            "generated_at": "2026-08-20T20:00:00+00:00",
            "action": "review",
            "reason_code": "holding_review",
            "target_weight": None,
            "target_shares": None,
            "dollar_delta": None,
            "portfolio_id": "portfolio-company",
        }
    ]
    company = client.app.state.container.company_decisions
    monkeypatch.setattr(company, "get", lambda decision_id, ticker, **kwargs: payload)

    response = client.get("/api/v1/today/decisions/decision-company/companies/AAPL")

    assert response.status_code == 200
    assert response.json()["history"][0]["target_weight"] is None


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
        "/api/v1/today/decisions/{decision_id}/companies/{ticker}",
        "/api/v1/providers/status",
        "/api/v1/quotes",
        "/api/v1/alerts",
        "/api/v1/screenings/latest",
        "/api/v1/screenings",
        "/api/v1/screenings/{screening_id}",
        "/api/v1/stocks/{ticker}",
        "/api/v1/stocks/{ticker}/bars",
        "/api/v1/stocks/{ticker}/factors",
        "/api/v1/stocks/{ticker}/decision",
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
        ("/api/v1/stocks/{ticker}/decision", "get"),
        ("/api/v1/portfolio/{portfolio_id}/analysis", "get"),
    )

    for path, method in operations:
        parameters = schema["paths"][path][method]["parameters"]
        mode = next(item for item in parameters if item["name"] == "mode")
        assert mode["schema"]["default"] == "live"

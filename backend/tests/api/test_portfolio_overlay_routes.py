from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from us_stock_quant.api.app import create_app
from us_stock_quant.application.holding_analysis import PortfolioDataNotReadyError
from us_stock_quant.infrastructure.settings import ProviderSettings


@pytest.fixture
def overlay_client(tmp_path: Path) -> Iterator[TestClient]:
    app = create_app(
        runtime_path=tmp_path / "runtime",
        auto_seed=True,
        inline_runs=True,
        provider_settings=ProviderSettings(news_background_enabled=False),
    )
    with TestClient(app) as client:
        yield client


def test_import_intc_returns_queued_sync_metadata(overlay_client: TestClient) -> None:
    container = overlay_client.app.state.container
    container.portfolios.import_portfolio = lambda *_args, **_kwargs: {  # type: ignore[method-assign]
        "id": "portfolio-intc",
        "name": "Intel holding",
        "mode": "live",
        "cash_balance_usd": 1000.0,
        "invalid_tickers": [],
        "sync_run_id": "run-holding-intc",
        "sync_state": "queued",
        "position_statuses": [
            {"ticker": "INTC", "sync_state": "queued", "analysis_origin": "holding_overlay"}
        ],
    }

    response = overlay_client.post(
        "/api/v1/portfolio/import",
        json={
            "name": "Intel holding",
            "mode": "live",
            "cash_balance_usd": 1000,
            "positions": [{"ticker": "INTC", "shares": 10, "cost_basis": 22}],
        },
    )

    assert response.status_code == 201
    assert response.json()["sync_state"] == "queued"
    assert response.json()["sync_run_id"] == "run-holding-intc"
    assert response.json()["position_statuses"] == [
        {"ticker": "INTC", "sync_state": "queued", "analysis_origin": "holding_overlay"}
    ]


def test_sync_routes_return_strict_status_and_reuse_running_run(
    overlay_client: TestClient,
) -> None:
    container = overlay_client.app.state.container
    payload = {
        "portfolio_id": "portfolio-intc",
        "run_id": "run-holding-intc",
        "state": "running",
        "items": [
            {
                "ticker": "INTC",
                "stage": "prices",
                "state": "running",
                "sources": {},
                "data_as_of": None,
                "last_success_at": None,
                "error": None,
            }
        ],
    }
    container.holding_sync.status = lambda _portfolio_id: payload  # type: ignore[method-assign]
    container.holding_sync.retry = lambda _portfolio_id: "run-holding-intc"  # type: ignore[method-assign]

    status = overlay_client.get("/api/v1/portfolio/portfolio-intc/sync")
    retry = overlay_client.post("/api/v1/portfolio/portfolio-intc/sync")

    assert status.status_code == 200
    assert status.json() == payload
    assert retry.status_code == 202
    assert retry.json() == {"run_id": "run-holding-intc", "state": "queued"}


def test_analysis_not_ready_returns_safe_409(overlay_client: TestClient) -> None:
    container = overlay_client.app.state.container

    def pending(*_args, **_kwargs):  # type: ignore[no-untyped-def]
        raise PortfolioDataNotReadyError(
            "secret provider detail must not be returned",
            details={"tickers": ["INTC"]},
        )

    container.portfolios.analysis = pending

    response = overlay_client.get("/api/v1/portfolio/portfolio-intc/analysis")

    assert response.status_code == 409
    assert response.json() == {
        "error": {
            "code": "portfolio_data_not_ready",
            "message": "Portfolio holdings are waiting for market data.",
            "details": {"tickers": ["INTC"]},
            "retryable": True,
        }
    }

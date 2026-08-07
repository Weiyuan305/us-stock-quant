from pathlib import Path

from fastapi.testclient import TestClient

from us_stock_quant.api.app import create_app
from us_stock_quant.application.container import Container
from us_stock_quant.infrastructure.e2e_quote_provider import E2EQuoteProvider


def test_default_container_never_selects_e2e_provider(
    tmp_path: Path, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.delenv("NORTHSTAR_E2E_QUOTES", raising=False)
    container = Container.for_demo(tmp_path / "default", inline_runs=True)
    try:
        assert not isinstance(container.quote_hub.primary, E2EQuoteProvider)
    finally:
        container.close()


def test_explicit_e2e_mode_streams_fixed_quotes_through_real_api(
    tmp_path: Path, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("NORTHSTAR_E2E_QUOTES", "1")
    app = create_app(runtime_path=tmp_path / "e2e", auto_seed=True, inline_runs=True)

    with TestClient(app) as client:
        assert isinstance(client.app.state.container.quote_hub.primary, E2EQuoteProvider)
        with client.websocket_connect("/api/v1/quotes/stream") as socket:
            event = socket.receive_json()
            received = {item["ticker"] for item in event.get("quotes", [])}
            for _ in range(12):
                if {"AAPL", "MSFT"} <= received:
                    break
                event = socket.receive_json()
                if event.get("type") == "quote":
                    received.add(event["quote"]["ticker"])

        assert {"AAPL", "MSFT"} <= received
        response = client.get("/api/v1/quotes?symbols=AAPL,MSFT")
        assert response.status_code == 200
        assert {item["ticker"] for item in response.json()["quotes"]} == {"AAPL", "MSFT"}
        status = client.get("/api/v1/providers/status").json()
        alpaca = next(item for item in status["providers"] if item["provider"] == "alpaca")
        assert alpaca["configured"] is True
        assert "secret" not in str(status).lower()

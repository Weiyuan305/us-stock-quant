from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from us_stock_quant.domain.market_data import (
    MarketSession,
    NormalizedQuote,
    QuoteLatency,
)


def test_provider_status_quotes_and_alerts_have_stable_safe_shapes(client: TestClient) -> None:
    response = client.get("/api/v1/providers/status")

    assert response.status_code == 200
    assert {item["provider"] for item in response.json()["providers"]} >= {
        "nasdaq-trader",
        "alpaca-sip",
        "twelve-data",
        "alpaca-corporate-actions",
        "sec-edgar",
        "wikimedia-sp500",
        "us-treasury",
        "alpaca",
    }
    assert "api_key" not in response.text.lower()
    assert "secret" not in response.text.lower()
    assert client.get("/api/v1/quotes?symbols=AAPL,MSFT").status_code == 200
    assert client.get("/api/v1/alerts?active_only=true").json() == {"alerts": []}


def test_quotes_reclassify_persisted_latency_at_read_time(client: TestClient) -> None:
    now = datetime.now(UTC)
    client.app.state.container.quote_hub.quote_repository.upsert(
        NormalizedQuote(
            ticker="ZZZZ",
            price=10.0,
            bid=9.99,
            ask=10.01,
            last_size=1,
            market_timestamp=now - timedelta(hours=1),
            received_at=now - timedelta(hours=1),
            provider="finnhub",
            feed="rest-quote",
            latency_state=QuoteLatency.REALTIME,
            market_session=MarketSession.REGULAR,
        )
    )

    response = client.get("/api/v1/quotes?symbols=ZZZZ")

    assert response.status_code == 200
    assert response.json()["quotes"][0]["latency_state"] == "stale"


def test_quote_websocket_sends_snapshot_then_updates(client: TestClient) -> None:
    now = datetime.now(UTC)
    quote = NormalizedQuote(
        ticker="AAPL",
        price=220.5,
        bid=220.49,
        ask=220.51,
        last_size=10,
        market_timestamp=now,
        received_at=now,
        provider="test-provider",
        feed="test-feed",
        latency_state=QuoteLatency.REALTIME,
        market_session=MarketSession.REGULAR,
    )

    with client.websocket_connect("/api/v1/quotes/stream") as socket:
        assert socket.receive_json()["type"] == "snapshot"
        client.app.state.container.quote_hub.publish_for_test(quote)
        event = socket.receive_json()

    assert event["type"] == "quote"
    assert event["quote"]["ticker"] == "AAPL"

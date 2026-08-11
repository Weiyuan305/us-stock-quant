import json
from collections import deque
from datetime import UTC, datetime

import httpx
import pytest
import websockets
from pydantic import SecretStr

from us_stock_quant.domain.market_data import MarketSession, QuoteLatency
from us_stock_quant.infrastructure.finnhub_quote_provider import FinnhubQuoteProvider
from us_stock_quant.infrastructure.provider_errors import ProviderError

NOW = datetime(2026, 8, 7, 15, 0, tzinfo=UTC)


class FakeSocket:
    def __init__(self, incoming: list[dict]) -> None:
        self.incoming = deque(json.dumps(item) for item in incoming)
        self.sent: list[dict] = []
        self.closed = False

    async def recv(self) -> str:
        return self.incoming.popleft()

    async def send(self, payload: str) -> None:
        self.sent.append(json.loads(payload))

    async def close(self) -> None:
        self.closed = True


def test_finnhub_rest_uses_header_and_maps_quotes_without_key_in_url() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["x-finnhub-token"] == "test-key"
        assert "test-key" not in str(request.url)
        symbol = request.url.params["symbol"]
        seen.append(symbol)
        values = {
            "AAPL": {"c": 220.5, "pc": 219.0, "t": 1786114800},
            "BRK.B": {"c": 500.25, "pc": 499.0, "t": 1786114800},
        }
        return httpx.Response(200, json=values[symbol], request=request)

    provider = FinnhubQuoteProvider(
        SecretStr("test-key"),
        transport=httpx.MockTransport(handler),
        clock=lambda: NOW,
    )

    quotes = provider.latest_quotes(["AAPL", "BRK-B", "AAPL"])

    assert seen == ["AAPL", "BRK.B"]
    assert [item.ticker for item in quotes] == ["AAPL", "BRK-B"]
    assert all(item.provider == "finnhub" for item in quotes)
    assert all(item.feed == "rest-quote" for item in quotes)
    assert all(item.market_session is MarketSession.REGULAR for item in quotes)
    assert all(
        item.latency_state in {QuoteLatency.REALTIME, QuoteLatency.DELAYED} for item in quotes
    )
    assert "test-key" not in repr(provider)


def test_finnhub_rest_skips_documented_empty_quote_but_rejects_hostile_shape() -> None:
    payloads = deque(
        [
            {"c": 0, "pc": 0, "t": 0},
            {"c": "not-a-price", "pc": 10, "t": 1786114800},
        ]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payloads.popleft(), request=request)

    provider = FinnhubQuoteProvider(
        SecretStr("test-key"),
        transport=httpx.MockTransport(handler),
        clock=lambda: NOW,
    )

    assert provider.latest_quotes(["AAPL"]) == []
    with pytest.raises(ProviderError) as captured:
        provider.latest_quotes(["MSFT"])
    assert captured.value.category == "schema_changed"
    assert "not-a-price" not in str(captured.value)


@pytest.mark.parametrize(
    ("status", "category", "retryable"),
    [
        (401, "authentication", False),
        (403, "license", False),
        (429, "rate_limited", True),
        (503, "unavailable", True),
    ],
)
def test_finnhub_rest_maps_http_failures_safely(
    status: int,
    category: str,
    retryable: bool,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, text="api_key=must-not-survive", request=request)

    provider = FinnhubQuoteProvider(SecretStr("test-key"), transport=httpx.MockTransport(handler))

    with pytest.raises(ProviderError) as captured:
        provider.latest_quotes(["AAPL"])

    assert captured.value.category == category
    assert captured.value.retryable is retryable
    assert "must-not-survive" not in str(captured.value)
    assert "test-key" not in repr(captured.value)


@pytest.mark.asyncio
async def test_finnhub_refuses_more_than_fifty_symbols_before_any_request() -> None:
    requested = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal requested
        requested = True
        raise AssertionError("must not request")

    provider = FinnhubQuoteProvider(
        SecretStr("test-key"),
        transport=httpx.MockTransport(handler),
        socket_factory=lambda _: (_ for _ in ()).throw(AssertionError("must not connect")),
    )

    with pytest.raises(ValueError, match="50"):
        provider.latest_quotes([f"S{index}" for index in range(51)])
    with pytest.raises(ValueError, match="50"):
        await anext(provider.stream(tuple(f"S{index}" for index in range(51))))
    assert requested is False


@pytest.mark.asyncio
async def test_finnhub_stream_subscribes_and_maps_trade_after_empty_bootstrap() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"c": 0, "pc": 0, "t": 0}, request=request)

    socket = FakeSocket(
        [
            {"type": "ping"},
            {
                "type": "trade",
                "data": [
                    {"s": "AAPL", "p": 221.25, "t": 1786114801000, "v": 12},
                ],
            },
        ]
    )
    provider = FinnhubQuoteProvider(
        SecretStr("test-key"),
        transport=httpx.MockTransport(handler),
        socket_factory=lambda url: socket,
        clock=lambda: NOW,
    )

    stream = provider.stream(("AAPL", "MSFT"))
    quote = await anext(stream)

    assert socket.sent == [
        {"type": "subscribe", "symbol": "AAPL"},
        {"type": "subscribe", "symbol": "MSFT"},
    ]
    assert quote.ticker == "AAPL"
    assert quote.price == 221.25
    assert quote.last_size == 12
    assert quote.provider == "finnhub"
    assert quote.feed == "websocket-trade"
    await stream.aclose()
    assert socket.closed is True


@pytest.mark.asyncio
async def test_finnhub_stream_rejects_unrequested_symbol_and_safe_error_frame() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"c": 0, "pc": 0, "t": 0}, request=request)

    socket = FakeSocket(
        [
            {
                "type": "trade",
                "data": [{"s": "TSLA", "p": 300, "t": 1786114801000, "v": 1}],
            }
        ]
    )
    provider = FinnhubQuoteProvider(
        SecretStr("test-key"),
        transport=httpx.MockTransport(handler),
        socket_factory=lambda url: socket,
    )

    with pytest.raises(ProviderError) as captured:
        await anext(provider.stream(("AAPL",)))

    assert captured.value.category == "schema_changed"
    assert "TSLA" not in str(captured.value)


@pytest.mark.asyncio
async def test_finnhub_stream_maps_credential_bearing_connection_failure_safely() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"c": 0, "pc": 0, "t": 0}, request=request)

    def socket_factory(url: str):  # type: ignore[no-untyped-def]
        raise OSError(f"failed to connect {url}")

    provider = FinnhubQuoteProvider(
        SecretStr("test-key"),
        transport=httpx.MockTransport(handler),
        socket_factory=socket_factory,
    )

    with pytest.raises(ProviderError) as captured:
        await anext(provider.stream(("AAPL",)))

    assert captured.value.category == "network"
    assert captured.value.retryable is True
    assert "test-key" not in str(captured.value)
    assert "test-key" not in repr(captured.value)


@pytest.mark.asyncio
async def test_finnhub_stream_contains_websocket_handshake_failures() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"c": 0, "pc": 0, "t": 0}, request=request)

    def socket_factory(_url: str):  # type: ignore[no-untyped-def]
        raise websockets.WebSocketException("test-key must not survive")

    provider = FinnhubQuoteProvider(
        SecretStr("test-key"),
        transport=httpx.MockTransport(handler),
        socket_factory=socket_factory,
    )

    with pytest.raises(ProviderError) as captured:
        await anext(provider.stream(("AAPL",)))

    assert captured.value.category == "network"
    assert captured.value.retryable is True
    assert "test-key" not in str(captured.value)
    assert "test-key" not in repr(captured.value)


@pytest.mark.parametrize("price", ["NaN", "Infinity", "-Infinity"])
def test_finnhub_rest_rejects_non_finite_prices(price: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=f'{{"c": {price}, "pc": 10, "t": 1786114800}}',
            request=request,
        )

    provider = FinnhubQuoteProvider(
        SecretStr("test-key"),
        transport=httpx.MockTransport(handler),
        clock=lambda: NOW,
    )

    with pytest.raises(ProviderError) as captured:
        provider.latest_quotes(["AAPL"])

    assert captured.value.category == "schema_changed"

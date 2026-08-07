import json
from collections import deque

import pytest
from pydantic import SecretStr

from us_stock_quant.infrastructure.alpaca_provider import AlpacaQuoteProvider


class FakeSocket:
    def __init__(self, incoming: list[list[dict]]) -> None:
        self.incoming = deque(json.dumps(item) for item in incoming)
        self.sent: list[dict] = []
        self.closed = False

    async def recv(self) -> str:
        return self.incoming.popleft()

    async def send(self, payload: str) -> None:
        self.sent.append(json.loads(payload))

    async def close(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_alpaca_stream_authenticates_subscribes_and_maps_iex_trade() -> None:
    socket = FakeSocket(
        incoming=[
            [{"T": "success", "msg": "connected"}],
            [{"T": "success", "msg": "authenticated"}],
            [{"T": "t", "S": "AAPL", "p": 220.5, "s": 10, "t": "2026-08-07T14:30:01Z"}],
        ]
    )
    provider = AlpacaQuoteProvider(
        SecretStr("key"), SecretStr("secret"), socket_factory=lambda _: socket
    )

    quote = await anext(provider.stream(("AAPL",)))

    assert socket.sent[0] == {"action": "auth", "key": "key", "secret": "secret"}
    assert socket.sent[1] == {
        "action": "subscribe",
        "trades": ["AAPL"],
        "quotes": ["AAPL"],
    }
    assert quote.ticker == "AAPL"
    assert quote.price == 220.5
    assert quote.provider == "alpaca"
    assert quote.feed == "iex"
    assert "key" not in repr(provider)
    assert "secret" not in repr(provider)


@pytest.mark.asyncio
async def test_alpaca_refuses_more_than_thirty_symbols_before_connecting() -> None:
    called = False

    def socket_factory(_url: str):  # type: ignore[no-untyped-def]
        nonlocal called
        called = True
        raise AssertionError("must not connect")

    provider = AlpacaQuoteProvider(
        SecretStr("key"), SecretStr("secret"), socket_factory=socket_factory
    )

    with pytest.raises(ValueError, match="30"):
        await anext(provider.stream(tuple(f"S{index}" for index in range(31))))

    assert called is False

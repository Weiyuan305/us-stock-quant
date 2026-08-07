from __future__ import annotations

import inspect
import json
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, time
from typing import Any
from zoneinfo import ZoneInfo

import websockets
from pydantic import SecretStr

from us_stock_quant.domain.market_data import (
    MarketSession,
    NormalizedQuote,
    QuoteLatency,
    classify_quote_latency,
)
from us_stock_quant.infrastructure.provider_errors import ProviderError


class AlpacaQuoteProvider:
    URL = "wss://stream.data.alpaca.markets/v2/iex"
    SYMBOL_LIMIT = 30

    def __init__(
        self,
        api_key: SecretStr,
        secret_key: SecretStr,
        *,
        socket_factory: Callable[[str], Any] = websockets.connect,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._api_key = api_key
        self._secret_key = secret_key
        self.socket_factory = socket_factory
        self.clock = clock

    def __repr__(self) -> str:
        return "AlpacaQuoteProvider(feed='iex', configured=True)"

    @staticmethod
    def _messages(payload: str | bytes) -> list[dict[str, Any]]:
        try:
            decoded = json.loads(payload)
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise ProviderError(
                "Alpaca response schema changed",
                category="schema_changed",
                retryable=False,
            ) from error
        if isinstance(decoded, dict):
            return [decoded]
        if isinstance(decoded, list) and all(isinstance(item, dict) for item in decoded):
            return decoded
        raise ProviderError(
            "Alpaca response schema changed", category="schema_changed", retryable=False
        )

    @staticmethod
    def _raise_for_error(messages: list[dict[str, Any]]) -> None:
        for message in messages:
            if message.get("T") != "error":
                continue
            detail = str(message.get("msg") or "Alpaca stream error")
            lowered = detail.lower()
            code = message.get("code")
            if code in {401, 402, 403} or "auth" in lowered:
                category = "authentication"
            elif "subscription" in lowered or "limit" in lowered:
                category = "license"
            else:
                category = "unavailable"
            raise ProviderError(detail, category=category, retryable=False)

    @staticmethod
    def _timestamp(value: Any) -> datetime:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)

    @staticmethod
    def _session(timestamp: datetime) -> MarketSession:
        eastern = timestamp.astimezone(ZoneInfo("America/New_York"))
        if eastern.weekday() >= 5:
            return MarketSession.CLOSED
        value = eastern.time().replace(tzinfo=None)
        if time(9, 30) <= value < time(16):
            return MarketSession.REGULAR
        if time(4) <= value < time(9, 30):
            return MarketSession.PRE
        if time(16) <= value < time(20):
            return MarketSession.POST
        return MarketSession.CLOSED

    def _quote(
        self,
        message: dict[str, Any],
        bid_ask: dict[str, tuple[float | None, float | None]],
    ) -> NormalizedQuote | None:
        kind = message.get("T")
        if kind not in {"t", "q"}:
            return None
        try:
            ticker = str(message["S"]).upper().replace(".", "-")
            timestamp = self._timestamp(message["t"])
            if kind == "q":
                bid = float(message["bp"]) if message.get("bp") is not None else None
                ask = float(message["ap"]) if message.get("ap") is not None else None
                bid_ask[ticker] = (bid, ask)
                prices = [value for value in (bid, ask) if value is not None]
                if not prices:
                    return None
                price = sum(prices) / len(prices)
                sizes = [message.get("bs"), message.get("as")]
                numeric_sizes = [float(value) for value in sizes if value is not None]
                last_size = max(numeric_sizes) if numeric_sizes else None
            else:
                price = float(message["p"])
                last_size = float(message["s"]) if message.get("s") is not None else None
                bid, ask = bid_ask.get(ticker, (None, None))
        except (KeyError, TypeError, ValueError) as error:
            raise ProviderError(
                "Alpaca response schema changed",
                category="schema_changed",
                retryable=False,
            ) from error
        received_at = self.clock()
        provisional = NormalizedQuote(
            ticker=ticker,
            price=price,
            bid=bid,
            ask=ask,
            last_size=last_size,
            market_timestamp=timestamp,
            received_at=received_at,
            provider="alpaca",
            feed="iex",
            latency_state=QuoteLatency.DELAYED,
            market_session=self._session(timestamp),
        )
        return NormalizedQuote(
            ticker=provisional.ticker,
            price=provisional.price,
            bid=provisional.bid,
            ask=provisional.ask,
            last_size=provisional.last_size,
            market_timestamp=provisional.market_timestamp,
            received_at=provisional.received_at,
            provider=provisional.provider,
            feed=provisional.feed,
            latency_state=classify_quote_latency(provisional, received_at),
            market_session=provisional.market_session,
        )

    async def stream(self, tickers: tuple[str, ...]) -> AsyncIterator[NormalizedQuote]:
        normalized = tuple(
            dict.fromkeys(ticker.upper().replace(".", "-") for ticker in tickers)
        )
        if len(normalized) > self.SYMBOL_LIMIT:
            raise ValueError("Alpaca IEX streaming is limited to 30 unique symbols")
        if not normalized:
            return
        socket: Any | None = None
        try:
            connection = self.socket_factory(self.URL)
            socket = await connection if inspect.isawaitable(connection) else connection
            connected = self._messages(await socket.recv())
            self._raise_for_error(connected)
            await socket.send(
                json.dumps(
                    {
                        "action": "auth",
                        "key": self._api_key.get_secret_value(),
                        "secret": self._secret_key.get_secret_value(),
                    }
                )
            )
            authenticated = self._messages(await socket.recv())
            self._raise_for_error(authenticated)
            if not any(message.get("msg") == "authenticated" for message in authenticated):
                raise ProviderError(
                    "Alpaca authentication failed",
                    category="authentication",
                    retryable=False,
                )
            await socket.send(
                json.dumps(
                    {"action": "subscribe", "trades": list(normalized), "quotes": list(normalized)}
                )
            )
            bid_ask: dict[str, tuple[float | None, float | None]] = {}
            while True:
                messages = self._messages(await socket.recv())
                self._raise_for_error(messages)
                for message in messages:
                    quote = self._quote(message, bid_ask)
                    if quote is not None:
                        yield quote
        except ProviderError:
            raise
        except (TimeoutError, OSError, websockets.ConnectionClosed) as error:
            raise ProviderError(
                "Alpaca stream disconnected", category="network", retryable=True
            ) from error
        finally:
            if socket is not None:
                result = socket.close()
                if inspect.isawaitable(result):
                    await result

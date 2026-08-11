from __future__ import annotations

import asyncio
import inspect
import json
import math
from collections import deque
from collections.abc import AsyncIterator, Callable
from contextlib import suppress
from datetime import UTC, datetime, time, timedelta
from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import httpx
import websockets
from pydantic import SecretStr

from us_stock_quant.domain.market_data import (
    MarketSession,
    NormalizedQuote,
    QuoteLatency,
    classify_quote_latency,
)
from us_stock_quant.infrastructure.provider_errors import ProviderError

MAX_RESPONSE_BYTES = 1024 * 1024


class MinuteRequestBudget:
    def __init__(self, limit: int = 60) -> None:
        self.limit = limit
        self._requests: deque[datetime] = deque()

    def reserve(self, now: datetime) -> bool:
        boundary = now.astimezone(UTC) - timedelta(minutes=1)
        while self._requests and self._requests[0] <= boundary:
            self._requests.popleft()
        if len(self._requests) >= self.limit:
            return False
        self._requests.append(now.astimezone(UTC))
        return True


class FinnhubQuoteProvider:
    REST_URL = "https://finnhub.io/api/v1/quote"
    WS_BASE_URL = "wss://ws.finnhub.io"
    SYMBOL_LIMIT = 50

    def __init__(
        self,
        api_key: SecretStr,
        *,
        transport: httpx.BaseTransport | None = None,
        socket_factory: Callable[[str], Any] = websockets.connect,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        budget: MinuteRequestBudget | None = None,
    ) -> None:
        self._api_key = api_key
        self.transport = transport
        self.socket_factory = socket_factory
        self.clock = clock
        self.budget = budget or MinuteRequestBudget()

    def __repr__(self) -> str:
        return "FinnhubQuoteProvider(configured=True)"

    @staticmethod
    def _normalize_symbol(value: str) -> str:
        normalized = value.strip().upper().replace(".", "-")
        if not normalized or len(normalized) > 16:
            raise ValueError("invalid stock symbol")
        if any(
            character not in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-" for character in normalized
        ):
            raise ValueError("invalid stock symbol")
        return normalized

    @staticmethod
    def _vendor_symbol(value: str) -> str:
        return value.replace("-", ".")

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

    @staticmethod
    def _http_error(status: int) -> ProviderError:
        category = {
            401: "authentication",
            403: "license",
            429: "rate_limited",
        }.get(status, "unavailable")
        return ProviderError(
            "Finnhub quote request failed",
            category=category,
            retryable=status == 429 or status >= 500,
            status_code=status,
        )

    def _normalized_quote(
        self,
        *,
        ticker: str,
        price: float,
        timestamp: datetime,
        feed: str,
        last_size: float | None = None,
    ) -> NormalizedQuote:
        received_at = self.clock()
        if received_at.tzinfo is None:
            raise ValueError("Finnhub clock must be timezone-aware")
        if timestamp > received_at.astimezone(UTC) + timedelta(minutes=5):
            raise ValueError("Finnhub timestamp is in the future")
        provisional = NormalizedQuote(
            ticker=ticker,
            price=price,
            bid=None,
            ask=None,
            last_size=last_size,
            market_timestamp=timestamp,
            received_at=received_at,
            provider="finnhub",
            feed=feed,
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

    def _rest_quote(self, ticker: str) -> NormalizedQuote | None:
        if not self.budget.reserve(self.clock()):
            return None
        headers = {"X-Finnhub-Token": self._api_key.get_secret_value()}
        try:
            with httpx.Client(
                timeout=30,
                follow_redirects=False,
                transport=self.transport,
            ) as client:
                response = client.get(
                    self.REST_URL,
                    params={"symbol": self._vendor_symbol(ticker)},
                    headers=headers,
                )
                if response.status_code >= 400:
                    raise self._http_error(response.status_code)
                if len(response.content) > MAX_RESPONSE_BYTES:
                    raise ValueError("Finnhub response is too large")
                payload = response.json()
            if not isinstance(payload, dict):
                raise ValueError("Finnhub response must be an object")
            if payload.get("c") == 0 and payload.get("t") == 0:
                return None
            price = float(payload["c"])
            timestamp_value = float(payload["t"])
            if not math.isfinite(price) or price <= 0 or timestamp_value <= 0:
                raise ValueError("Finnhub quote values are invalid")
            timestamp = datetime.fromtimestamp(timestamp_value, tz=UTC)
            return self._normalized_quote(
                ticker=ticker,
                price=price,
                timestamp=timestamp,
                feed="rest-quote",
            )
        except ProviderError:
            raise
        except httpx.HTTPError as error:
            raise ProviderError(
                "Finnhub quote network request failed",
                category="network",
                retryable=True,
            ) from error
        except (KeyError, TypeError, ValueError, OverflowError) as error:
            raise ProviderError(
                "Finnhub quote response schema changed",
                category="schema_changed",
                retryable=False,
            ) from error

    def latest_quotes(self, tickers: list[str]) -> list[NormalizedQuote]:
        normalized = tuple(dict.fromkeys(self._normalize_symbol(ticker) for ticker in tickers))
        if len(normalized) > self.SYMBOL_LIMIT:
            raise ValueError("Finnhub streaming is limited to 50 unique symbols")
        quotes: list[NormalizedQuote] = []
        for ticker in normalized:
            quote = self._rest_quote(ticker)
            if quote is not None:
                quotes.append(quote)
        return quotes

    @staticmethod
    def _decode_frame(payload: str | bytes) -> dict[str, Any]:
        if isinstance(payload, bytes) and len(payload) > MAX_RESPONSE_BYTES:
            raise ProviderError(
                "Finnhub stream response schema changed",
                category="schema_changed",
                retryable=False,
            )
        if (
            isinstance(payload, str)
            and len(payload.encode("utf-8", errors="replace")) > MAX_RESPONSE_BYTES
        ):
            raise ProviderError(
                "Finnhub stream response schema changed",
                category="schema_changed",
                retryable=False,
            )
        try:
            decoded = json.loads(payload)
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise ProviderError(
                "Finnhub stream response schema changed",
                category="schema_changed",
                retryable=False,
            ) from error
        if not isinstance(decoded, dict):
            raise ProviderError(
                "Finnhub stream response schema changed",
                category="schema_changed",
                retryable=False,
            )
        return decoded

    @staticmethod
    def _stream_error(message: dict[str, Any]) -> ProviderError:
        detail = message.get("msg")
        lowered = detail.lower() if isinstance(detail, str) else ""
        if "auth" in lowered or "token" in lowered:
            category, retryable = "authentication", False
        elif "limit" in lowered or "rate" in lowered:
            category, retryable = "rate_limited", True
        else:
            category, retryable = "unavailable", True
        return ProviderError(
            "Finnhub stream rejected the subscription",
            category=category,
            retryable=retryable,
        )

    def _trade_quotes(
        self,
        message: dict[str, Any],
        requested: set[str],
    ) -> list[NormalizedQuote]:
        kind = message.get("type")
        if kind == "ping":
            return []
        if kind == "error":
            raise self._stream_error(message)
        if kind != "trade" or not isinstance(message.get("data"), list):
            raise ProviderError(
                "Finnhub stream response schema changed",
                category="schema_changed",
                retryable=False,
            )
        quotes: list[NormalizedQuote] = []
        try:
            for item in message["data"]:
                if not isinstance(item, dict):
                    raise ValueError("Finnhub trade must be an object")
                ticker = self._normalize_symbol(str(item["s"]))
                if ticker not in requested:
                    raise ValueError("Finnhub returned an unrequested symbol")
                price = float(item["p"])
                timestamp_value = float(item["t"])
                last_size = float(item["v"]) if item.get("v") is not None else None
                if (
                    not math.isfinite(price)
                    or price <= 0
                    or timestamp_value <= 0
                    or (last_size is not None and (not math.isfinite(last_size) or last_size < 0))
                ):
                    raise ValueError("Finnhub trade values are invalid")
                quotes.append(
                    self._normalized_quote(
                        ticker=ticker,
                        price=price,
                        timestamp=datetime.fromtimestamp(timestamp_value / 1000, tz=UTC),
                        feed="websocket-trade",
                        last_size=last_size,
                    )
                )
        except ProviderError:
            raise
        except (KeyError, TypeError, ValueError, OverflowError) as error:
            raise ProviderError(
                "Finnhub stream response schema changed",
                category="schema_changed",
                retryable=False,
            ) from error
        return quotes

    async def stream(self, tickers: tuple[str, ...]) -> AsyncIterator[NormalizedQuote]:
        normalized = tuple(dict.fromkeys(self._normalize_symbol(ticker) for ticker in tickers))
        if len(normalized) > self.SYMBOL_LIMIT:
            raise ValueError("Finnhub streaming is limited to 50 unique symbols")
        if not normalized:
            return
        bootstrap = await asyncio.to_thread(self.latest_quotes, list(normalized))
        socket: Any | None = None
        try:
            url = f"{self.WS_BASE_URL}?{urlencode({'token': self._api_key.get_secret_value()})}"
            connection = self.socket_factory(url)
            socket = await connection if inspect.isawaitable(connection) else connection
            for ticker in normalized:
                await socket.send(
                    json.dumps({"type": "subscribe", "symbol": self._vendor_symbol(ticker)})
                )
            for quote in bootstrap:
                yield quote
            requested = set(normalized)
            while True:
                message = self._decode_frame(await socket.recv())
                for quote in self._trade_quotes(message, requested):
                    yield quote
        except ProviderError:
            raise
        except (TimeoutError, OSError, websockets.WebSocketException) as error:
            raise ProviderError(
                "Finnhub stream disconnected",
                category="network",
                retryable=True,
            ) from error
        finally:
            if socket is not None:
                with suppress(OSError, RuntimeError):
                    result = socket.close()
                    if inspect.isawaitable(result):
                        await result

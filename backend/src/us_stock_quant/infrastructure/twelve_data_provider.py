from __future__ import annotations

from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx
from pydantic import SecretStr

from us_stock_quant.domain.market_data import (
    MarketSession,
    NormalizedQuote,
    QuoteLatency,
    classify_quote_latency,
)
from us_stock_quant.infrastructure.provider_errors import ProviderError


class CreditBudget:
    def __init__(self, *, per_minute: int = 8, per_day: int = 800) -> None:
        self.per_minute = per_minute
        self.per_day = per_day
        self._reservations: deque[tuple[datetime, int]] = deque()

    def reserve(self, symbol_count: int, now: datetime) -> bool:
        now = now.astimezone(UTC)
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        while self._reservations and self._reservations[0][0] < day_start:
            self._reservations.popleft()
        minute_start = now - timedelta(minutes=1)
        day_total = sum(count for _, count in self._reservations)
        minute_total = sum(count for at, count in self._reservations if at > minute_start)
        if day_total + symbol_count > self.per_day or minute_total + symbol_count > self.per_minute:
            return False
        self._reservations.append((now, symbol_count))
        return True


class TwelveDataProvider:
    QUOTE_URL = "https://api.twelvedata.com/quote"

    def __init__(
        self,
        api_key: SecretStr,
        *,
        budget: CreditBudget | None = None,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.api_key = api_key
        self.budget = budget or CreditBudget()
        self.transport = transport
        self.clock = clock

    def _request(self, tickers: list[str]) -> dict:
        now = self.clock()
        if not self.budget.reserve(len(tickers), now):
            raise ProviderError(
                "Twelve Data local credit budget is exhausted",
                category="rate_limited",
                retryable=True,
                retry_after_seconds=60,
                consumed_requests=0,
            )
        headers = {"Authorization": f"apikey {self.api_key.get_secret_value()}"}
        try:
            with httpx.Client(timeout=30, transport=self.transport) as client:
                response = client.get(
                    self.QUOTE_URL,
                    params={"symbol": ",".join(tickers)},
                    headers=headers,
                )
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload, dict):
                    raise ValueError("unexpected response")
                if payload.get("status") == "error":
                    code = payload.get("code")
                    if code == 429:
                        raise ProviderError(
                            "Twelve Data request was rate limited",
                            category="rate_limited",
                            retryable=True,
                            status_code=429,
                            retry_after_seconds=60,
                            consumed_requests=1,
                        )
                    raise ValueError("unexpected response")
                return payload
        except ProviderError:
            raise
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            category = {401: "authentication", 403: "license", 429: "rate_limited"}.get(
                status, "unavailable"
            )
            raise ProviderError(
                "Twelve Data request failed",
                category=category,
                retryable=status == 429 or status >= 500,
                status_code=status,
                retry_after_seconds=60 if status == 429 else None,
                consumed_requests=1,
            ) from error
        except httpx.HTTPError as error:
            raise ProviderError(
                "Twelve Data network request failed",
                category="network",
                retryable=True,
                consumed_requests=1,
            ) from error
        except (TypeError, ValueError) as error:
            raise ProviderError(
                "Twelve Data response schema changed",
                category="schema_changed",
                retryable=False,
                consumed_requests=1,
            ) from error

    def latest_quotes(self, tickers: list[str]) -> list[NormalizedQuote]:
        normalized = list(dict.fromkeys(item.upper().replace(".", "-") for item in tickers))
        quotes: list[NormalizedQuote] = []
        for offset in range(0, len(normalized), 8):
            batch = normalized[offset : offset + 8]
            payload = self._request(batch)
            if not payload:
                break
            records = payload if any(ticker in payload for ticker in batch) else {batch[0]: payload}
            received_at = self.clock()
            for ticker in batch:
                item = records.get(ticker)
                if not isinstance(item, dict):
                    continue
                try:
                    market_timestamp = datetime.fromtimestamp(float(item["timestamp"]), tz=UTC)
                    session = (
                        MarketSession.REGULAR
                        if item.get("is_market_open")
                        else MarketSession.CLOSED
                    )
                    provisional = NormalizedQuote(
                        ticker=ticker,
                        price=float(item["close"]),
                        bid=float(item["bid"]) if item.get("bid") else None,
                        ask=float(item["ask"]) if item.get("ask") else None,
                        last_size=None,
                        market_timestamp=market_timestamp,
                        received_at=received_at,
                        provider="twelve-data",
                        feed="rest-quote",
                        latency_state=QuoteLatency.DELAYED,
                        market_session=session,
                    )
                    quotes.append(
                        NormalizedQuote(
                            **{
                                field: getattr(provisional, field)
                                for field in provisional.__dataclass_fields__
                                if field != "latency_state"
                            },
                            latency_state=classify_quote_latency(provisional, received_at),
                        )
                    )
                except (KeyError, TypeError, ValueError, OverflowError) as error:
                    raise ProviderError(
                        "Twelve Data response schema changed",
                        category="schema_changed",
                        retryable=False,
                    ) from error
        return quotes

    def latest_closes(self, tickers: list[str]) -> dict[str, float]:
        return {quote.ticker: quote.price for quote in self.latest_quotes(tickers)}

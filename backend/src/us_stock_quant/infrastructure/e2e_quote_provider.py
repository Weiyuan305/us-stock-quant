from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from itertools import cycle

from us_stock_quant.domain.market_data import (
    MarketSession,
    NormalizedQuote,
    QuoteLatency,
)


class E2EQuoteProvider:
    """Deterministic browser-test feed, enabled only by NORTHSTAR_E2E_QUOTES=1."""

    price_sequences = {
        "AAPL": (221.25, 221.75),
        "MSFT": (417.5, 418.0),
        "COST": (1_005.0, 1_006.25),
    }

    def __init__(
        self,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        interval: float = 0.25,
    ) -> None:
        self.clock = clock
        self.interval = interval

    async def stream(self, tickers: tuple[str, ...]) -> AsyncIterator[NormalizedQuote]:
        selected = [ticker for ticker in tickers if ticker in self.price_sequences]
        prices = {ticker: cycle(self.price_sequences[ticker]) for ticker in selected}
        while True:
            for ticker in selected:
                now = self.clock()
                price = next(prices[ticker])
                yield NormalizedQuote(
                    ticker=ticker,
                    price=price,
                    bid=price - 0.01,
                    ask=price + 0.01,
                    last_size=100,
                    market_timestamp=now,
                    received_at=now,
                    provider="alpaca",
                    feed="e2e-iex",
                    latency_state=QuoteLatency.REALTIME,
                    market_session=MarketSession.REGULAR,
                )
            await asyncio.sleep(self.interval)

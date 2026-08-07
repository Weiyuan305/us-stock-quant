from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from datetime import date, datetime
from typing import Protocol

import pandas as pd

from us_stock_quant.domain.market_data import NormalizedQuote
from us_stock_quant.domain.models import DataMode


class MarketDataProvider(Protocol):
    mode: DataMode

    def prices(self, tickers: list[str], start: date, end: date) -> pd.DataFrame: ...

    def fundamentals(self, tickers: list[str]) -> pd.DataFrame: ...


class UniverseProvider(Protocol):
    def current(self) -> pd.DataFrame: ...

    def historical(self) -> dict[date, set[str]]: ...


class DailyBarProvider(Protocol):
    def prices(self, tickers: list[str], start: date, end: date) -> pd.DataFrame: ...


class FundamentalProvider(Protocol):
    def fundamentals(
        self,
        tickers: list[str],
        decision_time: datetime,
        latest_prices: Mapping[str, float],
    ) -> pd.DataFrame: ...


class MacroRateProvider(Protocol):
    def rates(self, year: int) -> pd.DataFrame: ...


class RealtimeQuoteProvider(Protocol):
    async def stream(self, tickers: tuple[str, ...]) -> AsyncIterator[NormalizedQuote]: ...


class QuoteFallbackProvider(Protocol):
    def latest_quotes(self, tickers: list[str]) -> list[NormalizedQuote]: ...

    def latest_closes(self, tickers: list[str]) -> dict[str, float]: ...

from __future__ import annotations

from datetime import date
from typing import Protocol

import pandas as pd

from us_stock_quant.domain.models import DataMode


class MarketDataProvider(Protocol):
    mode: DataMode

    def prices(self, tickers: list[str], start: date, end: date) -> pd.DataFrame: ...

    def fundamentals(self, tickers: list[str]) -> pd.DataFrame: ...


class UniverseProvider(Protocol):
    def current(self) -> pd.DataFrame: ...

    def historical(self) -> dict[date, set[str]]: ...

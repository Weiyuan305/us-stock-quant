from __future__ import annotations

from datetime import date
from typing import Any

import numpy as np
import pandas as pd
import yfinance as yf

from us_stock_quant.domain.models import DataMode
from us_stock_quant.infrastructure.provider_errors import ProviderError


class YahooProvider:
    mode = DataMode.LIVE

    @staticmethod
    def map_history(ticker: str, raw: pd.DataFrame) -> pd.DataFrame:
        if raw.empty:
            return pd.DataFrame(
                columns=[
                    "session",
                    "ticker",
                    "open",
                    "high",
                    "low",
                    "close",
                    "adjustment_factor",
                    "adjusted_open",
                    "adjusted_high",
                    "adjusted_low",
                    "adjusted_close",
                    "volume",
                ]
            )
        frame = raw.copy()
        if isinstance(frame.columns, pd.MultiIndex):
            frame.columns = frame.columns.get_level_values(0)
        frame = frame.reset_index()
        date_column = frame.columns[0]
        adjusted = "Adj Close" if "Adj Close" in frame else "Close"
        raw_open = pd.to_numeric(frame["Open"], errors="coerce")
        raw_high = pd.to_numeric(frame["High"], errors="coerce")
        raw_low = pd.to_numeric(frame["Low"], errors="coerce")
        raw_close = pd.to_numeric(frame["Close"], errors="coerce")
        adjusted_close = pd.to_numeric(frame[adjusted], errors="coerce")
        adjustment_factor = adjusted_close / raw_close
        valid = (
            raw_close.gt(0)
            & adjusted_close.gt(0)
            & np.isfinite(adjustment_factor)
            & adjustment_factor.gt(0)
        )
        mapped = pd.DataFrame(
            {
                "session": pd.to_datetime(frame[date_column], utc=True).dt.date,
                "ticker": ticker.upper().replace(".", "-"),
                "open": raw_open,
                "high": raw_high,
                "low": raw_low,
                "close": raw_close,
                "adjustment_factor": adjustment_factor,
                "adjusted_open": raw_open * adjustment_factor,
                "adjusted_high": raw_high * adjustment_factor,
                "adjusted_low": raw_low * adjustment_factor,
                "adjusted_close": adjusted_close,
                "volume": pd.to_numeric(frame["Volume"], errors="coerce"),
            }
        ).loc[valid]
        return (
            mapped.dropna(subset=["session", "adjusted_close"])
            .drop_duplicates("session", keep="last")
            .sort_values("session")
            .reset_index(drop=True)
        )

    def prices(self, tickers: list[str], start: date, end: date) -> pd.DataFrame:
        rows: list[pd.DataFrame] = []
        try:
            for ticker in tickers:
                raw = yf.download(
                    ticker.replace("-", "."),
                    start=start.isoformat(),
                    end=end.isoformat(),
                    auto_adjust=False,
                    actions=False,
                    progress=False,
                    threads=False,
                )
                rows.append(self.map_history(ticker, raw))
        except Exception as error:
            raise ProviderError(
                "Yahoo price request failed", category="network", retryable=True
            ) from error
        return pd.concat(rows, ignore_index=True) if rows else pd.DataFrame()

    def fundamentals(self, tickers: list[str]) -> pd.DataFrame:
        rows: list[dict[str, Any]] = []
        for ticker in tickers:
            try:
                info = yf.Ticker(ticker.replace("-", ".")).info
            except Exception as error:
                raise ProviderError(
                    "Yahoo fundamentals request failed",
                    category="network",
                    retryable=True,
                ) from error
            rows.append(
                {
                    "ticker": ticker,
                    "return_on_equity": info.get("returnOnEquity"),
                    "net_margin": info.get("profitMargins"),
                    "free_cash_flow": info.get("freeCashflow"),
                    "debt_to_equity": info.get("debtToEquity"),
                    "market_cap": info.get("marketCap"),
                    "earnings": info.get("netIncomeToCommon"),
                    "revenue": info.get("totalRevenue"),
                }
            )
        return pd.DataFrame(rows)

from __future__ import annotations

from datetime import date
from typing import Any

import pandas as pd
import yfinance as yf

from us_stock_quant.domain.models import DataMode


class ProviderError(RuntimeError):
    def __init__(self, message: str, *, retryable: bool) -> None:
        super().__init__(message)
        self.retryable = retryable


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
        mapped = pd.DataFrame(
            {
                "session": pd.to_datetime(frame[date_column], utc=True).dt.date,
                "ticker": ticker.upper().replace(".", "-"),
                "open": pd.to_numeric(frame["Open"], errors="coerce"),
                "high": pd.to_numeric(frame["High"], errors="coerce"),
                "low": pd.to_numeric(frame["Low"], errors="coerce"),
                "close": pd.to_numeric(frame["Close"], errors="coerce"),
                "adjusted_close": pd.to_numeric(frame[adjusted], errors="coerce"),
                "volume": pd.to_numeric(frame["Volume"], errors="coerce"),
            }
        )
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
            raise ProviderError(f"Yahoo price request failed: {error}", retryable=True) from error
        return pd.concat(rows, ignore_index=True) if rows else pd.DataFrame()

    def fundamentals(self, tickers: list[str]) -> pd.DataFrame:
        rows: list[dict[str, Any]] = []
        for ticker in tickers:
            try:
                info = yf.Ticker(ticker.replace("-", ".")).info
            except Exception as error:
                raise ProviderError(
                    f"Yahoo fundamentals request failed: {error}", retryable=True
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

from __future__ import annotations

import io

import httpx
import pandas as pd

from us_stock_quant.infrastructure.provider_errors import ProviderError


class NasdaqUniverseProvider:
    NASDAQ_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt"
    OTHER_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt"
    EXCHANGES = {
        "Q": "Nasdaq Global Select",
        "G": "Nasdaq Global Market",
        "S": "Nasdaq Capital Market",
        "N": "NYSE",
        "A": "NYSE American",
        "P": "NYSE Arca",
        "Z": "Cboe BZX",
        "V": "IEX",
    }

    def __init__(self, *, transport: httpx.BaseTransport | None = None) -> None:
        self.transport = transport

    @staticmethod
    def _source_timestamp(text: str) -> str:
        for line in text.splitlines():
            if line.startswith("File Creation Time:"):
                return line.partition(": ")[2].split("|")[0]
        return "unknown"

    @classmethod
    def map_files(cls, nasdaq_text: str, other_text: str) -> pd.DataFrame:
        nasdaq = pd.read_csv(io.StringIO(nasdaq_text), sep="|", dtype=str)
        other = pd.read_csv(io.StringIO(other_text), sep="|", dtype=str)
        nasdaq = nasdaq[~nasdaq["Symbol"].fillna("").str.startswith("File Creation Time")]
        other = other[~other["ACT Symbol"].fillna("").str.startswith("File Creation Time")]
        first = pd.DataFrame(
            {
                "ticker": nasdaq["Symbol"],
                "name": nasdaq["Security Name"],
                "exchange": nasdaq["Market Category"].map(cls.EXCHANGES).fillna("NASDAQ"),
                "test_issue": nasdaq["Test Issue"],
                "financial_status": nasdaq["Financial Status"].fillna("N"),
            }
        )
        second = pd.DataFrame(
            {
                "ticker": other["ACT Symbol"],
                "name": other["Security Name"],
                "exchange": other["Exchange"].map(cls.EXCHANGES).fillna(other["Exchange"]),
                "test_issue": other["Test Issue"],
                "financial_status": "N",
            }
        )
        result = pd.concat([first, second], ignore_index=True)
        result["ticker"] = (
            result["ticker"].str.strip().str.upper().str.replace(".", "-", regex=False)
        )
        result["active"] = result["test_issue"].eq("N") & result["financial_status"].isin(["N", ""])
        result = result.dropna(subset=["ticker"]).drop_duplicates("ticker").reset_index(drop=True)
        result.attrs["source_timestamps"] = [
            cls._source_timestamp(nasdaq_text),
            cls._source_timestamp(other_text),
        ]
        return result

    def current(self) -> pd.DataFrame:
        try:
            with httpx.Client(
                timeout=30, follow_redirects=True, transport=self.transport
            ) as client:
                responses = [client.get(self.NASDAQ_URL), client.get(self.OTHER_URL)]
                for response in responses:
                    response.raise_for_status()
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            category = "rate_limited" if status == 429 else "unavailable"
            raise ProviderError(
                "Nasdaq listing request failed",
                category=category,
                retryable=status >= 429,
                status_code=status,
                provider="nasdaq_trader",
                dataset="us_equity_listings",
            ) from error
        except httpx.HTTPError as error:
            raise ProviderError(
                "Nasdaq listing network request failed",
                category="network",
                retryable=True,
                provider="nasdaq_trader",
                dataset="us_equity_listings",
            ) from error
        try:
            return self.map_files(responses[0].text, responses[1].text)
        except (KeyError, pd.errors.ParserError) as error:
            raise ProviderError(
                "Nasdaq listing response schema changed",
                category="schema_changed",
                retryable=False,
                provider="nasdaq_trader",
                dataset="us_equity_listings",
            ) from error

    def historical(self) -> dict:  # Current listing validation has no historical membership.
        return {}

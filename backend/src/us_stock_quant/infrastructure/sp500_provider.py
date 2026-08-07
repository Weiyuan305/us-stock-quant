from __future__ import annotations

import hashlib
import io
import json
from datetime import date
from pathlib import Path

import httpx
import pandas as pd

from us_stock_quant.infrastructure.provider_errors import ProviderError


def _ticker(value: object) -> str:
    return str(value).strip().upper().replace(".", "-")


class Sp500Provider:
    WIKIPEDIA_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"

    def __init__(self, reference_manifest: Path | None = None) -> None:
        self.reference_manifest = reference_manifest

    @staticmethod
    def map_current_table(frame: pd.DataFrame) -> pd.DataFrame:
        mapped = pd.DataFrame(
            {
                "ticker": frame["Symbol"].map(_ticker),
                "sector": frame["GICS Sector"].astype(str),
            }
        )
        return mapped.drop_duplicates("ticker").reset_index(drop=True)

    @staticmethod
    def map_historical_table(frame: pd.DataFrame) -> dict[date, set[str]]:
        result: dict[date, set[str]] = {}
        for row in frame.itertuples(index=False):
            session = pd.Timestamp(row.date).date()
            values = str(row.tickers).split(",")
            result[session] = {_ticker(value) for value in values if value.strip()}
        return result

    def current(self) -> pd.DataFrame:
        try:
            tables = pd.read_html(self.WIKIPEDIA_URL)
        except Exception as error:
            raise ProviderError(
                f"Wikipedia universe request failed: {error}", retryable=True
            ) from error
        return self.map_current_table(tables[0])

    def historical(self) -> dict[date, set[str]]:
        if self.reference_manifest is None:
            raise ProviderError("historical reference manifest is not configured", retryable=False)
        manifest = json.loads(self.reference_manifest.read_text(encoding="utf-8"))
        try:
            response = httpx.get(manifest["raw_url"], timeout=30, follow_redirects=True)
            response.raise_for_status()
        except Exception as error:
            raise ProviderError(
                f"historical universe request failed: {error}", retryable=True
            ) from error
        digest = hashlib.sha256(response.content).hexdigest()
        if digest != manifest["sha256"]:
            raise ProviderError("historical universe checksum mismatch", retryable=False)
        return self.map_historical_table(pd.read_csv(io.BytesIO(response.content)))

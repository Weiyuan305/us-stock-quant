from __future__ import annotations

import hashlib
import io
import json
import re
from datetime import date
from pathlib import Path

import httpx
import pandas as pd

from us_stock_quant.infrastructure.provider_errors import ProviderError


def _ticker(value: object) -> str:
    return str(value).strip().upper().replace(".", "-")


class Sp500Provider:
    """Legacy v1 manifest reader; not a v2 formal source."""

    WIKIPEDIA_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"

    def __init__(
        self,
        reference_manifest: Path | None = None,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.reference_manifest = reference_manifest
        self.transport = transport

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
        manifest = self._manifest()
        try:
            with httpx.Client(
                timeout=30,
                follow_redirects=True,
                transport=self.transport,
            ) as client:
                response = client.get(manifest["raw_url"])
                response.raise_for_status()
        except httpx.HTTPError:
            raise ProviderError("historical universe request failed", retryable=True) from None
        digest = hashlib.sha256(response.content).hexdigest()
        if digest != manifest["sha256"]:
            raise ProviderError("historical universe checksum mismatch", retryable=False)
        try:
            frame = pd.read_csv(io.BytesIO(response.content))
        except Exception:
            raise ProviderError("historical universe payload is invalid", retryable=False) from None
        if list(frame.columns) != ["date", "tickers"]:
            raise ProviderError("historical universe schema is invalid", retryable=False)
        try:
            membership = self.map_historical_table(frame)
        except Exception:
            raise ProviderError("historical universe schema is invalid", retryable=False) from None
        if not membership or any(not tickers for tickers in membership.values()):
            raise ProviderError("historical universe schema is invalid", retryable=False)
        return membership

    def identity(self) -> dict[str, str]:
        manifest = self._manifest()
        return {
            "repository": manifest["repository"],
            "git_commit": manifest["git_commit"],
            "file": manifest["file"],
            "sha256": manifest["sha256"],
        }

    def _manifest(self) -> dict[str, str]:
        if self.reference_manifest is None:
            raise ProviderError("historical reference manifest is not configured", retryable=False)
        try:
            raw = json.loads(self.reference_manifest.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raise ProviderError(
                "historical reference manifest is invalid", retryable=False
            ) from None
        required = {"repository", "git_commit", "file", "raw_url", "sha256"}
        if not isinstance(raw, dict) or not required.issubset(raw):
            raise ProviderError("historical reference manifest is invalid", retryable=False)
        manifest = {key: str(raw[key]).strip() for key in required}
        if (
            not manifest["repository"].startswith("https://github.com/")
            or not manifest["raw_url"].startswith("https://raw.githubusercontent.com/")
            and not manifest["raw_url"].startswith("https://raw.example/")
            or re.fullmatch(r"[0-9a-f]{40}", manifest["git_commit"]) is None
            or re.fullmatch(r"[0-9a-f]{64}", manifest["sha256"]) is None
            or not manifest["file"]
        ):
            raise ProviderError("historical reference manifest is invalid", retryable=False)
        return manifest

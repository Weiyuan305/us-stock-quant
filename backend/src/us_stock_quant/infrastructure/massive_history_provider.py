from __future__ import annotations

import math
from datetime import UTC, date, datetime
from urllib.parse import parse_qsl, urlsplit
from zoneinfo import ZoneInfo

import httpx
import pandas as pd
from pydantic import SecretStr

from us_stock_quant.infrastructure.provider_errors import ProviderError

MAX_RESPONSE_BYTES = 16 * 1024 * 1024
MAX_PAGES = 100
_HOST = "api.massive.com"
_CREDENTIAL_QUERY_NAMES = frozenset(
    {"api_key", "apikey", "access_token", "auth_token", "token", "secret", "password"}
)


class MassiveHistoryProvider:
    URL_TEMPLATE = "https://api.massive.com/v2/aggs/ticker/{ticker}/range/1/day/{start}/{end}"

    def __init__(
        self,
        api_key: SecretStr,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not isinstance(api_key, SecretStr) or not api_key.get_secret_value():
            raise ValueError("Massive history key is required")
        self._api_key = api_key
        self.transport = transport

    def __repr__(self) -> str:
        return "MassiveHistoryProvider(feed='adjusted-daily', configured=True)"

    @staticmethod
    def _ticker(value: str) -> str:
        if type(value) is not str:
            raise ValueError("invalid stock symbol")
        result = value.strip().upper().replace(".", "-")
        if (
            not result
            or len(result) > 16
            or any(character not in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-" for character in result)
        ):
            raise ValueError("invalid stock symbol")
        return result

    @staticmethod
    def _http_error(status: int) -> ProviderError:
        category = {401: "authentication", 403: "license", 429: "rate_limited"}.get(
            status, "unavailable"
        )
        return ProviderError(
            "Massive history request failed",
            category=category,
            retryable=status == 429 or status >= 500,
            status_code=status,
        )

    @staticmethod
    def _safe_next_url(value: object) -> str | None:
        if value is None:
            return None
        if type(value) is not str or not value:
            raise ValueError("invalid next URL")
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
            or parsed.hostname != _HOST
            or parsed.port not in {None, 443}
            or parsed.username is not None
            or parsed.password is not None
            or parsed.fragment
        ):
            raise ValueError("invalid next URL origin")
        if any(name.lower() in _CREDENTIAL_QUERY_NAMES for name, _ in parse_qsl(parsed.query)):
            raise ValueError("credential query is not allowed")
        return value

    @staticmethod
    def _number(value: object, field: str, *, positive: bool = False) -> float:
        if isinstance(value, bool):
            raise ValueError(f"invalid {field}")
        result = float(value)
        if not math.isfinite(result) or (positive and result <= 0):
            raise ValueError(f"invalid {field}")
        return result

    @classmethod
    def _map_row(cls, ticker: str, item: object) -> dict[str, object]:
        if not isinstance(item, dict):
            raise ValueError("Massive row must be an object")
        raw_open = cls._number(item["o"], "open", positive=True)
        raw_high = cls._number(item["h"], "high", positive=True)
        raw_low = cls._number(item["l"], "low", positive=True)
        raw_close = cls._number(item["c"], "close", positive=True)
        volume = cls._number(item["v"], "volume")
        timestamp = cls._number(item["t"], "timestamp", positive=True)
        if volume < 0:
            raise ValueError("invalid volume")
        if raw_high < max(raw_open, raw_low, raw_close) or raw_low > min(
            raw_open, raw_high, raw_close
        ):
            raise ValueError("invalid OHLC range")
        session = (
            datetime.fromtimestamp(timestamp / 1000, tz=UTC)
            .astimezone(ZoneInfo("America/New_York"))
            .date()
        )
        return {
            "session": session,
            "ticker": ticker,
            "open": raw_open,
            "high": raw_high,
            "low": raw_low,
            "close": raw_close,
            "adjustment_factor": 1.0,
            "adjusted_open": raw_open,
            "adjusted_high": raw_high,
            "adjusted_low": raw_low,
            "adjusted_close": raw_close,
            "volume": volume,
        }

    def prices(self, tickers: list[str], start: date, end: date) -> pd.DataFrame:
        normalized = tuple(dict.fromkeys(self._ticker(ticker) for ticker in tickers))
        if start > end:
            raise ValueError("Massive history date range is invalid")
        if not normalized:
            return pd.DataFrame()
        headers = {"Authorization": f"Bearer {self._api_key.get_secret_value()}"}
        rows: list[dict[str, object]] = []
        try:
            with httpx.Client(
                timeout=30,
                follow_redirects=False,
                transport=self.transport,
            ) as client:
                for ticker in normalized:
                    url = self.URL_TEMPLATE.format(
                        ticker=ticker, start=start.isoformat(), end=end.isoformat()
                    )
                    params: dict[str, str] | None = {
                        "adjusted": "true",
                        "sort": "asc",
                        "limit": "50000",
                    }
                    seen_urls: set[str] = set()
                    for _ in range(MAX_PAGES):
                        if url in seen_urls:
                            raise ValueError("pagination cycle")
                        seen_urls.add(url)
                        response = client.get(url, params=params, headers=headers)
                        params = None
                        if response.status_code >= 400:
                            raise self._http_error(response.status_code)
                        if len(response.content) > MAX_RESPONSE_BYTES:
                            raise ValueError("Massive response is too large")
                        payload = response.json()
                        if not isinstance(payload, dict) or payload.get("status") != "OK":
                            raise ValueError("Massive response status is invalid")
                        results = payload.get("results")
                        if not isinstance(results, list):
                            raise ValueError("Massive results must be a list")
                        rows.extend(self._map_row(ticker, item) for item in results)
                        next_url = self._safe_next_url(payload.get("next_url"))
                        if next_url is None:
                            break
                        url = next_url
                    else:
                        raise ValueError("Massive pagination exceeds page limit")
            frame = pd.DataFrame(rows)
            if frame.empty:
                return frame
            if frame.duplicated(["ticker", "session"]).any():
                raise ValueError("Massive returned duplicate sessions")
            if frame["session"].map(lambda session: session < start or session > end).any():
                raise ValueError("Massive returned a session outside the requested range")
            return frame.sort_values(["ticker", "session"]).reset_index(drop=True)
        except ProviderError:
            raise
        except httpx.HTTPError as error:
            raise ProviderError(
                "Massive history network request failed",
                category="network",
                retryable=True,
            ) from error
        except (KeyError, TypeError, ValueError, OverflowError) as error:
            raise ProviderError(
                "Massive history response schema changed",
                category="schema_changed",
                retryable=False,
            ) from error

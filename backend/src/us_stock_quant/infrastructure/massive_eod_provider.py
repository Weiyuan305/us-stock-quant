from __future__ import annotations

import math
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from pydantic import SecretStr

from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.infrastructure.provider_errors import ProviderError

MAX_RESPONSE_BYTES = 16 * 1024 * 1024


class MassiveEodProvider:
    URL_TEMPLATE = "https://api.massive.com/v2/aggs/grouped/locale/us/market/stocks/{session}"

    def __init__(
        self,
        api_key: SecretStr,
        *,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        calendar: TradingCalendar | None = None,
    ) -> None:
        self._api_key = api_key
        self.transport = transport
        self.clock = clock
        self.calendar = calendar or TradingCalendar()
        self.last_session: date | None = None

    def __repr__(self) -> str:
        return "MassiveEodProvider(feed='grouped-daily', configured=True)"

    @staticmethod
    def _normalize_symbol(value: str) -> str:
        normalized = value.strip().upper().replace(".", "-")
        if not normalized or len(normalized) > 16:
            raise ValueError("invalid stock symbol")
        if any(
            character not in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-" for character in normalized
        ):
            raise ValueError("invalid stock symbol")
        return normalized

    @staticmethod
    def _http_error(status: int) -> ProviderError:
        category = {
            401: "authentication",
            403: "license",
            429: "rate_limited",
        }.get(status, "unavailable")
        return ProviderError(
            "Massive EOD request failed",
            category=category,
            retryable=status == 429 or status >= 500,
            status_code=status,
        )

    @staticmethod
    def _row_session(value: Any) -> date:
        timestamp = float(value)
        if timestamp <= 0:
            raise ValueError("Massive timestamp must be positive")
        return (
            datetime.fromtimestamp(timestamp / 1000, tz=UTC)
            .astimezone(ZoneInfo("America/New_York"))
            .date()
        )

    def latest_closes(self, tickers: list[str]) -> dict[str, float]:
        normalized = tuple(dict.fromkeys(self._normalize_symbol(ticker) for ticker in tickers))
        if not normalized:
            return {}
        now = self.clock()
        if now.tzinfo is None:
            raise ValueError("Massive clock must be timezone-aware")
        session = self.calendar.latest_completed_session(now)
        headers = {"Authorization": f"Bearer {self._api_key.get_secret_value()}"}
        try:
            with httpx.Client(
                timeout=30,
                follow_redirects=False,
                transport=self.transport,
            ) as client:
                response = client.get(
                    self.URL_TEMPLATE.format(session=session.isoformat()),
                    params={"adjusted": "true"},
                    headers=headers,
                )
                if response.status_code >= 400:
                    raise self._http_error(response.status_code)
                if len(response.content) > MAX_RESPONSE_BYTES:
                    raise ValueError("Massive response is too large")
                payload = response.json()
            if not isinstance(payload, dict):
                raise ValueError("Massive response must be an object")
            if payload.get("status") != "OK":
                raise ValueError("Massive response status is invalid")
            results = payload.get("results")
            if not isinstance(results, list):
                raise ValueError("Massive results must be a list")
            requested = set(normalized)
            closes: dict[str, float] = {}
            for item in results:
                if not isinstance(item, dict):
                    raise ValueError("Massive row must be an object")
                ticker = self._normalize_symbol(str(item["T"]))
                if ticker not in requested:
                    continue
                if ticker in closes:
                    raise ValueError("Massive returned a duplicate symbol")
                close = float(item["c"])
                if not math.isfinite(close) or close <= 0:
                    raise ValueError("Massive close must be positive and finite")
                if self._row_session(item["t"]) != session:
                    raise ValueError("Massive returned the wrong market session")
                closes[ticker] = close
            self.last_session = session
            return closes
        except ProviderError:
            raise
        except httpx.HTTPError as error:
            raise ProviderError(
                "Massive EOD network request failed",
                category="network",
                retryable=True,
            ) from error
        except (KeyError, TypeError, ValueError, OverflowError) as error:
            raise ProviderError(
                "Massive EOD response schema changed",
                category="schema_changed",
                retryable=False,
            ) from error

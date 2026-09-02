from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from hashlib import sha256
from typing import Literal

import httpx
import pandas as pd
from pydantic import SecretStr

from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.provider_errors import ProviderError

AdjustMode = Literal["none", "splits"]
_URL = "https://api.twelvedata.com/time_series"
_MAX_RESPONSE_BYTES = 16 * 1024 * 1024
_COLUMNS = [
    "session",
    "ticker",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "available_at",
]


def normalized_frame_records(frame: pd.DataFrame) -> list[dict[str, object]]:
    if not isinstance(frame, pd.DataFrame) or frame.columns.tolist() != _COLUMNS or frame.empty:
        raise ValueError("Twelve Data normalized frame is invalid")
    return [
        {
            "session": row.session,
            "ticker": row.ticker,
            "open": row.open,
            "high": row.high,
            "low": row.low,
            "close": row.close,
            "volume": row.volume,
            "available_at": row.available_at,
        }
        for row in frame.itertuples(index=False)
    ]


@dataclass(frozen=True, slots=True)
class TwelveDataDailyCapture:
    symbol: str
    start: date
    end: date
    adjust: AdjustMode
    frame: pd.DataFrame = field(repr=False, compare=False)
    raw_content: bytes = field(repr=False, compare=False)
    raw_sha256: str
    normalized_sha256: str
    received_at: datetime
    available_at: datetime
    credit_cost: int
    parser_version: str = "twelve-daily-v1"


class TwelveDataHistoryProvider:
    def __init__(
        self,
        api_key: SecretStr,
        *,
        transport: httpx.BaseTransport | None = None,
        clock=lambda: datetime.now(UTC),  # type: ignore[no-untyped-def]
    ) -> None:
        if not isinstance(api_key, SecretStr) or not api_key.get_secret_value():
            raise ValueError("Twelve Data credentials are required")
        self._api_key = api_key
        self._transport = transport
        self._clock = clock
        self._calendar = TradingCalendar()

    def __repr__(self) -> str:
        return "TwelveDataHistoryProvider(configured=True)"

    def daily_bars(
        self,
        symbol: str,
        start: date,
        end: date,
        *,
        adjust: AdjustMode,
    ) -> TwelveDataDailyCapture:
        normalized_symbol = self._symbol(symbol)
        if type(start) is not date or type(end) is not date or start > end:
            raise ValueError("Twelve Data history range is invalid")
        if adjust not in {"none", "splits"}:
            raise ValueError("Twelve Data adjustment is invalid")
        headers = {"Authorization": f"apikey {self._api_key.get_secret_value()}"}
        params = {
            "symbol": normalized_symbol,
            "interval": "1day",
            "start_date": start.isoformat(),
            # Twelve Data interprets a date-only end_date as the midnight at
            # the start of that day. Move the provider boundary forward one
            # calendar day, while _frame still rejects any session beyond the
            # caller's inclusive end date.
            "end_date": (end + timedelta(days=1)).isoformat(),
            "adjust": adjust,
            "order": "ASC",
            "outputsize": 5000,
            "format": "JSON",
        }
        try:
            with httpx.Client(timeout=30, transport=self._transport) as client:
                response = client.get(_URL, params=params, headers=headers)
            if response.status_code >= 400:
                self._raise_http(response)
            raw = response.content
            if not raw or len(raw) > _MAX_RESPONSE_BYTES:
                raise ValueError("response size")
            payload = self._payload(raw)
            if payload.get("status") == "error":
                self._raise_provider_payload(payload)
            frame = self._frame(normalized_symbol, start, end, payload)
        except ProviderError:
            raise
        except httpx.HTTPError as error:
            raise ProviderError(
                "Twelve Data history request failed",
                category="network",
                retryable=True,
                consumed_requests=1,
                provider="twelve_data_bars",
                dataset="us_equity_daily_bars",
            ) from error
        except (KeyError, TypeError, ValueError, OverflowError, json.JSONDecodeError) as error:
            raise ProviderError(
                "Twelve Data history response schema changed",
                category="schema_changed",
                retryable=False,
                consumed_requests=1,
                provider="twelve_data_bars",
                dataset="us_equity_daily_bars",
            ) from error

        received_at = self._clock().astimezone(UTC)
        available_at = pd.Timestamp(max(frame["available_at"])).to_pydatetime()
        if available_at > received_at:
            raise ProviderError(
                "Twelve Data history contains an incomplete session",
                category="provider_unavailable",
                retryable=True,
                consumed_requests=1,
                provider="twelve_data_bars",
                dataset="us_equity_daily_bars",
            )
        normalized = normalized_frame_records(frame)
        return TwelveDataDailyCapture(
            symbol=normalized_symbol,
            start=start,
            end=end,
            adjust=adjust,
            frame=frame,
            raw_content=raw,
            raw_sha256=sha256(raw).hexdigest(),
            normalized_sha256=canonical_checksum(normalized),
            received_at=received_at,
            available_at=available_at,
            credit_cost=1,
        )

    def _frame(
        self,
        symbol: str,
        start: date,
        end: date,
        payload: dict[str, object],
    ) -> pd.DataFrame:
        if set(payload) != {"meta", "values", "status"} or payload["status"] != "ok":
            raise ValueError("response envelope")
        meta = payload["meta"]
        values = payload["values"]
        if (
            not isinstance(meta, dict)
            or meta.get("symbol") != symbol
            or meta.get("interval") != "1day"
            or not isinstance(values, list)
            or not values
        ):
            raise ValueError("response metadata")
        rows: list[dict[str, object]] = []
        seen: set[date] = set()
        for value in values:
            if not isinstance(value, dict) or set(value) != {
                "datetime",
                "open",
                "high",
                "low",
                "close",
                "volume",
            }:
                raise ValueError("bar fields")
            session = date.fromisoformat(value["datetime"])
            if (
                session in seen
                or not start <= session <= end
                or not self._calendar.is_session(session)
            ):
                raise ValueError("bar session")
            seen.add(session)
            numbers = {
                key: self._number(value[key], positive=key != "volume")
                for key in ("open", "high", "low", "close", "volume")
            }
            if numbers["high"] < max(numbers["open"], numbers["low"], numbers["close"]) or numbers[
                "low"
            ] > min(numbers["open"], numbers["high"], numbers["close"]):
                raise ValueError("bar range")
            rows.append(
                {
                    "session": session,
                    "ticker": symbol,
                    **numbers,
                    "available_at": self._calendar.session_close(session),
                }
            )
        return pd.DataFrame(sorted(rows, key=lambda row: row["session"]), columns=_COLUMNS)

    @staticmethod
    def _payload(raw: bytes) -> dict[str, object]:
        def unique(pairs):  # type: ignore[no-untyped-def]
            result: dict[str, object] = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("duplicate response key")
                result[key] = value
            return result

        value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
        if not isinstance(value, dict):
            raise ValueError("response root")
        return value

    @staticmethod
    def _number(value: object, *, positive: bool) -> float:
        if isinstance(value, bool):
            raise ValueError("bar number")
        result = float(value)
        if not math.isfinite(result) or result < 0 or (positive and result <= 0):
            raise ValueError("bar number")
        return result

    @staticmethod
    def _symbol(value: str) -> str:
        if type(value) is not str:
            raise ValueError("Twelve Data symbol is invalid")
        normalized = value.strip().upper().replace(".", "-")
        if (
            not normalized
            or len(normalized) > 15
            or any(not (character.isalnum() or character == "-") for character in normalized)
        ):
            raise ValueError("Twelve Data symbol is invalid")
        return normalized

    def _raise_provider_payload(self, payload: dict[str, object]) -> None:
        code = payload.get("code")
        if isinstance(code, bool) or not isinstance(code, int):
            raise ValueError("provider error code")
        self._raise_status(code, retry_after_seconds=self._daily_retry_after(payload))

    def _raise_http(self, response: httpx.Response) -> None:
        retry_after: float | None = None
        value = response.headers.get("Retry-After")
        if value is not None:
            try:
                candidate = float(value)
                retry_after = candidate if math.isfinite(candidate) and candidate > 0 else None
            except ValueError:
                retry_after = None
        if response.status_code == 429 and retry_after is None:
            try:
                retry_after = self._daily_retry_after(self._payload(response.content))
            except (UnicodeDecodeError, ValueError, json.JSONDecodeError):
                retry_after = None
        self._raise_status(response.status_code, retry_after_seconds=retry_after)

    def _daily_retry_after(self, payload: dict[str, object]) -> float | None:
        message = payload.get("message")
        if (
            payload.get("code") != 429
            or type(message) is not str
            or "api credits for the day" not in message.lower()
        ):
            return None
        now = self._clock()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("Twelve Data clock must be timezone-aware")
        observed = now.astimezone(UTC)
        next_day = datetime.combine(observed.date() + timedelta(days=1), time.min, UTC)
        return float(max(1, math.ceil((next_day - observed).total_seconds())))

    @staticmethod
    def _raise_status(status: int, *, retry_after_seconds: float | None) -> None:
        category = {
            401: "authentication",
            402: "license",
            403: "license",
            404: "provider_unavailable",
            429: "rate_limited",
        }.get(status, "provider_unavailable" if status >= 500 else "schema_changed")
        raise ProviderError(
            "Twelve Data history request failed",
            category=category,
            retryable=status == 429 or status >= 500,
            status_code=status,
            retry_after_seconds=retry_after_seconds,
            consumed_requests=1,
            provider="twelve_data_bars",
            dataset="us_equity_daily_bars",
        )


__all__ = [
    "TwelveDataDailyCapture",
    "TwelveDataHistoryProvider",
    "normalized_frame_records",
]

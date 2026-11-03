from __future__ import annotations

import json
import math
import time
from collections.abc import Callable
from datetime import UTC, datetime
from urllib.parse import parse_qsl, urlsplit
from zoneinfo import ZoneInfo

import httpx
from pydantic import SecretStr

from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.market_evidence import EvidenceRequest, MarketEvidenceRow
from us_stock_quant.infrastructure.alpaca_sip_provider import (
    CapturedEvidence,
    CapturedPage,
    EvidenceProviderError,
)

_URL = "https://api.massive.com/v2/aggs/ticker/{ticker}/range/1/day/{start}/{end}"
_HOST = "api.massive.com"
_MAX_RESPONSE_BYTES = 16 * 1024 * 1024
_MAX_PAGES = 100
_CREDENTIAL_QUERY_NAMES = frozenset(
    {"api_key", "apikey", "access_token", "auth_token", "token", "secret", "password"}
)
_PAYLOAD_KEYS = frozenset(
    {
        "ticker",
        "queryCount",
        "resultsCount",
        "adjusted",
        "results",
        "status",
        "request_id",
        "count",
        "next_url",
    }
)
_ROW_KEYS = frozenset({"o", "h", "l", "c", "v", "n", "vw", "t", "otc"})
_REQUIRED_ROW_KEYS = frozenset({"o", "h", "l", "c", "v", "n", "vw", "t"})
_INDEX_REQUIRED_ROW_KEYS = frozenset({"o", "h", "l", "c", "t"})


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate Massive response key")
        result[key] = value
    return result


class MassiveBarsEvidenceProvider:
    def __init__(
        self,
        api_key: SecretStr,
        *,
        transport: httpx.BaseTransport | None = None,
        clock=lambda: datetime.now(UTC),  # type: ignore[no-untyped-def]
        requests_per_minute: int | None = 5,
        monotonic: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        if not isinstance(api_key, SecretStr) or not api_key.get_secret_value():
            raise ValueError("Massive evidence key is required")
        self._api_key = api_key
        self._transport = transport
        self._clock = clock
        if requests_per_minute is not None and (
            type(requests_per_minute) is not int or not 1 <= requests_per_minute <= 1_000
        ):
            raise ValueError("Massive request rate is invalid")
        self._request_interval = None if requests_per_minute is None else 60.0 / requests_per_minute
        self._monotonic = monotonic
        self._sleeper = sleeper
        self._last_request_at: float | None = None
        self._calendar = TradingCalendar()

    def __repr__(self) -> str:
        return "MassiveBarsEvidenceProvider(adjustment='raw', configured=True)"

    def fetch(
        self,
        request: EvidenceRequest,
        *,
        progress: Callable[[int, int], None] | None = None,
    ) -> CapturedEvidence:
        if (
            not isinstance(request, EvidenceRequest)
            or request.provider != "massive_bars"
            or request.kind != "daily_bars"
            or request.feed != "massive"
            or request.timeframe != "1Day"
            or request.adjustment != "raw"
        ):
            raise ValueError("Massive evidence request policy is invalid")
        headers = {"Authorization": f"Bearer {self._api_key.get_secret_value()}"}
        pages: list[CapturedPage] = []
        rows: list[MarketEvidenceRow] = []
        try:
            with httpx.Client(
                timeout=30,
                follow_redirects=False,
                transport=self._transport,
            ) as client:
                total = len(request.symbols)
                for completed, ticker in enumerate(request.symbols, start=1):
                    url = _URL.format(
                        ticker=ticker,
                        start=request.start.isoformat(),
                        end=request.end.isoformat(),
                    )
                    params: dict[str, str] | None = {
                        "adjusted": "false",
                        "sort": "asc",
                        "limit": "50000",
                    }
                    seen: set[str] = set()
                    for _page_number in range(_MAX_PAGES):
                        identity = str(
                            httpx.URL(url) if params is None else httpx.URL(url, params=params)
                        )
                        if identity in seen:
                            raise ValueError("Massive pagination cycle")
                        seen.add(identity)
                        self._wait_for_request_slot()
                        response = client.get(url, params=params, headers=headers)
                        params = None
                        if 300 <= response.status_code < 400:
                            raise EvidenceProviderError("evidence_invalid_response", False)
                        if response.status_code >= 400:
                            self._raise_http(response.status_code)
                        if len(response.content) > _MAX_RESPONSE_BYTES:
                            raise ValueError("Massive response is too large")
                        pages.append(CapturedPage.from_bytes(len(pages) + 1, response.content))
                        payload = self._payload(response.content, ticker)
                        rows.extend(self._rows(request, ticker, payload.get("results", [])))
                        next_url = self._next_url(payload.get("next_url"))
                        if next_url is None:
                            break
                        url = next_url
                    else:
                        raise ValueError("Massive pagination exceeds page limit")
                    if progress is not None:
                        progress(completed, total)
        except EvidenceProviderError as error:
            raise error.for_source("massive_bars", "us_equity_daily_bars") from error
        except httpx.HTTPError as error:
            raise EvidenceProviderError(
                "evidence_provider_unavailable",
                True,
                provider="massive_bars",
                dataset="us_equity_daily_bars",
            ) from error
        except (KeyError, TypeError, ValueError, OverflowError, json.JSONDecodeError):
            raise EvidenceProviderError(
                "evidence_invalid_response",
                False,
                provider="massive_bars",
                dataset="us_equity_daily_bars",
            ) from None
        if not rows:
            raise EvidenceProviderError(
                "evidence_invalid_response",
                False,
                provider="massive_bars",
                dataset="us_equity_daily_bars",
            )
        identities = [(row.ticker, row.session) for row in rows]
        if len(identities) != len(set(identities)):
            raise EvidenceProviderError(
                "evidence_invalid_response",
                False,
                provider="massive_bars",
                dataset="us_equity_daily_bars",
            )
        ordered = tuple(sorted(rows, key=lambda row: (row.ticker, row.session)))
        return CapturedEvidence(
            request=request,
            pages=tuple(pages),
            rows=ordered,
            received_at=self._clock().astimezone(UTC),
            parser_version="massive-raw-bars-v1",
        )

    def _wait_for_request_slot(self) -> None:
        now = self._monotonic()
        if self._request_interval is not None and self._last_request_at is not None:
            remaining = self._request_interval - (now - self._last_request_at)
            if remaining > 0:
                self._sleeper(remaining)
                now = self._monotonic()
        self._last_request_at = now

    @staticmethod
    def _raise_http(status: int) -> None:
        if status == 401:
            raise EvidenceProviderError("evidence_authentication_failed", False)
        if status in {402, 403}:
            raise EvidenceProviderError("evidence_entitlement_unavailable", False)
        if status == 429:
            raise EvidenceProviderError("evidence_rate_limited", True)
        if status >= 500:
            raise EvidenceProviderError("evidence_provider_unavailable", True)
        raise EvidenceProviderError("evidence_invalid_response", False)

    @staticmethod
    def _payload(content: bytes, ticker: str) -> dict[str, object]:
        value = json.loads(content.decode("utf-8"), object_pairs_hook=_unique_object)
        required = (
            {"ticker", "status"}
            if ticker.startswith("I:")
            else {
                "ticker",
                "adjusted",
                "status",
            }
        )
        if (
            not isinstance(value, dict)
            or not required.issubset(value)
            or not set(value).issubset(_PAYLOAD_KEYS)
            or value["ticker"] != ticker
            or ("adjusted" in value and value["adjusted"] is not False)
            or value["status"] not in {"OK", "DELAYED"}
        ):
            raise ValueError("Massive response schema is invalid")
        results = value.get("results", [])
        if not isinstance(results, list):
            raise ValueError("Massive results schema is invalid")
        for count_name in ("queryCount", "resultsCount", "count"):
            count = value.get(count_name)
            if count is not None and (type(count) is not int or count < 0):
                raise ValueError("Massive response count is invalid")
        request_id = value.get("request_id")
        if request_id is not None and (
            type(request_id) is not str or not request_id or len(request_id) > 128
        ):
            raise ValueError("Massive request identity is invalid")
        return value

    @staticmethod
    def _rows(
        request: EvidenceRequest,
        ticker: str,
        values: object,
    ) -> tuple[MarketEvidenceRow, ...]:
        if not isinstance(values, list):
            raise ValueError("Massive results schema is invalid")
        calendar = TradingCalendar()
        result: list[MarketEvidenceRow] = []
        for item in values:
            required = _INDEX_REQUIRED_ROW_KEYS if ticker.startswith("I:") else _REQUIRED_ROW_KEYS
            if (
                not isinstance(item, dict)
                or not required.issubset(item)
                or not set(item).issubset(_ROW_KEYS)
            ):
                raise ValueError("Massive bar schema is invalid")
            timestamp = MassiveBarsEvidenceProvider._number(item["t"], "timestamp", positive=True)
            session = (
                datetime.fromtimestamp(timestamp / 1000, tz=UTC)
                .astimezone(ZoneInfo("America/New_York"))
                .date()
            )
            if not request.start <= session <= request.end:
                raise ValueError("Massive session scope is invalid")
            result.append(
                MarketEvidenceRow.daily_bar(
                    session=session,
                    ticker=ticker,
                    open=item["o"],
                    high=item["h"],
                    low=item["l"],
                    close=item["c"],
                    volume=item.get("v", 0),
                    trade_count=item.get("n", 0),
                    vwap=item.get("vw", item["c"]),
                    available_at=calendar.session_close(session),
                )
            )
        return tuple(result)

    @staticmethod
    def _number(value: object, field: str, *, positive: bool) -> float:
        if type(value) not in {int, float}:
            raise ValueError(f"Massive {field} is invalid")
        result = float(value)
        if not math.isfinite(result) or (positive and result <= 0):
            raise ValueError(f"Massive {field} is invalid")
        return result

    @staticmethod
    def _next_url(value: object) -> str | None:
        if value is None:
            return None
        if type(value) is not str or not value:
            raise ValueError("Massive pagination URL is invalid")
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
            or parsed.hostname != _HOST
            or parsed.port not in {None, 443}
            or parsed.username is not None
            or parsed.password is not None
            or parsed.fragment
            or any(name.lower() in _CREDENTIAL_QUERY_NAMES for name, _ in parse_qsl(parsed.query))
        ):
            raise ValueError("Massive pagination URL is invalid")
        return value


__all__ = ["MassiveBarsEvidenceProvider"]

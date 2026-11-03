from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from types import MappingProxyType
from typing import Literal
from zoneinfo import ZoneInfo

import httpx
from pydantic import SecretStr

from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.market_evidence import EvidenceRequest, MarketEvidenceRow

_URL = "https://data.alpaca.markets/v2/stocks/bars"
_MAX_RESPONSE_BYTES = 16 * 1024 * 1024
_MAX_PAGES = 100
_MAX_SYMBOLS_PER_REQUEST = 100
_MAX_SYMBOLS = 2_000
_ERRORS = MappingProxyType(
    {
        "evidence_authentication_failed": False,
        "evidence_entitlement_unavailable": False,
        "evidence_rate_limited": True,
        "evidence_provider_unavailable": True,
        "evidence_invalid_response": False,
    }
)
_EVIDENCE_SOURCES = frozenset(
    {
        ("alpaca_sip", "us_equity_daily_bars"),
        ("massive_bars", "us_equity_daily_bars"),
        ("cboe_indices", "us_index_daily_bars"),
        ("alpaca_corporate_actions", "us_equity_corporate_actions"),
        ("massive_corporate_actions", "us_equity_corporate_actions"),
    }
)


def _rfc3339(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("market evidence query time is invalid")
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _is_zero_liquidity_terminal_sentinel(item: dict[str, object]) -> bool:
    prices = tuple(item[key] for key in ("o", "h", "l", "c"))
    return (
        all(type(value) in {int, float} for value in prices)
        and all(math.isfinite(float(value)) and float(value) > 0 for value in prices)
        and len({float(value) for value in prices}) == 1
        and type(item["v"]) in {int, float}
        and float(item["v"]) == 0
        and type(item["n"]) is int
        and item["n"] == 0
        and type(item["vw"]) in {int, float}
        and float(item["vw"]) == 0
    )


class EvidenceProviderError(RuntimeError):
    def __init__(
        self,
        code: str,
        retryable: bool,
        *,
        provider: str | None = None,
        dataset: str | None = None,
    ) -> None:
        source = (provider, dataset)
        if _ERRORS.get(code) is not retryable or (
            source != (None, None) and source not in _EVIDENCE_SOURCES
        ):
            raise ValueError("market evidence provider error is invalid") from None
        self.code = code
        self.retryable = retryable
        self.provider = provider
        self.dataset = dataset
        super().__init__("Market evidence request could not be completed.")

    def for_source(self, provider: str, dataset: str) -> EvidenceProviderError:
        if self.provider is not None and (self.provider, self.dataset) != (provider, dataset):
            raise ValueError("market evidence provider error source conflicts")
        return EvidenceProviderError(
            self.code,
            self.retryable,
            provider=provider,
            dataset=dataset,
        )


@dataclass(frozen=True, slots=True)
class EvidenceAvailability:
    state: Literal["available", "unavailable"]
    code: str | None
    retryable: bool


@dataclass(frozen=True, slots=True)
class CapturedPage:
    sequence: int
    content: bytes
    sha256: str

    @classmethod
    def from_bytes(cls, sequence: int, content: bytes) -> CapturedPage:
        if type(sequence) is not int or sequence <= 0 or type(content) is not bytes:
            raise ValueError("captured page is invalid")
        return cls(sequence, content, hashlib.sha256(content).hexdigest())


@dataclass(frozen=True, slots=True)
class CapturedEvidence:
    request: EvidenceRequest
    pages: tuple[CapturedPage, ...]
    rows: tuple[MarketEvidenceRow, ...]
    received_at: datetime
    parser_version: str = "alpaca-sip-bars-v2"


class AlpacaSipEvidenceProvider:
    def __init__(
        self,
        api_key: SecretStr,
        secret_key: SecretStr,
        *,
        transport: httpx.BaseTransport | None = None,
        clock=lambda: datetime.now(UTC),  # type: ignore[no-untyped-def]
    ) -> None:
        if (
            not isinstance(api_key, SecretStr)
            or not api_key.get_secret_value()
            or not isinstance(secret_key, SecretStr)
            or not secret_key.get_secret_value()
        ):
            raise ValueError("Alpaca SIP credentials are required")
        self._api_key = api_key
        self._secret_key = secret_key
        self._transport = transport
        self._clock = clock
        self._calendar = TradingCalendar()

    def __repr__(self) -> str:
        return "AlpacaSipEvidenceProvider(feed='sip', configured=True)"

    def probe(self) -> EvidenceAvailability:
        observed = self._clock().astimezone(UTC)
        end = self._calendar.latest_completed_session(observed - timedelta(minutes=15))
        request = EvidenceRequest.sip_daily_bars(("SPY",), end - timedelta(days=7), end)
        try:
            self.fetch(request)
        except EvidenceProviderError as error:
            return EvidenceAvailability("unavailable", error.code, error.retryable)
        return EvidenceAvailability("available", None, False)

    def fetch(self, request: EvidenceRequest) -> CapturedEvidence:
        if (
            not isinstance(request, EvidenceRequest)
            or request.provider != "alpaca_sip"
            or request.kind != "daily_bars"
            or request.feed != "sip"
            or request.timeframe != "1Day"
            or request.adjustment not in {"raw", "all"}
        ):
            raise ValueError("Alpaca SIP request policy is invalid")
        headers = {
            "APCA-API-KEY-ID": self._api_key.get_secret_value(),
            "APCA-API-SECRET-KEY": self._secret_key.get_secret_value(),
        }
        provider_symbols = {symbol.replace("-", "."): symbol for symbol in request.symbols}
        if len(provider_symbols) != len(request.symbols) or len(provider_symbols) > _MAX_SYMBOLS:
            raise ValueError("Alpaca SIP symbol mapping is ambiguous")
        params = {
            "timeframe": request.timeframe,
            "feed": request.feed,
            "adjustment": request.adjustment,
            "start": _rfc3339(datetime.combine(request.start, time.min, tzinfo=UTC)),
            "end": _rfc3339(self._calendar.session_close(request.end)),
            "limit": "10000",
            "sort": "asc",
        }
        pages: list[CapturedPage] = []
        rows: list[MarketEvidenceRow] = []
        provider_items = tuple(provider_symbols.items())
        try:
            with httpx.Client(
                timeout=30,
                follow_redirects=False,
                transport=self._transport,
            ) as client:
                for batch_start in range(0, len(provider_items), _MAX_SYMBOLS_PER_REQUEST):
                    batch_symbols = dict(
                        provider_items[batch_start : batch_start + _MAX_SYMBOLS_PER_REQUEST]
                    )
                    seen_tokens: set[str] = set()
                    token: str | None = None
                    for _page in range(_MAX_PAGES):
                        page_params = {
                            **params,
                            "symbols": ",".join(batch_symbols),
                        }
                        if token is not None:
                            page_params["page_token"] = token
                        response = client.get(_URL, params=page_params, headers=headers)
                        if 300 <= response.status_code < 400:
                            raise EvidenceProviderError("evidence_invalid_response", False)
                        if response.status_code >= 400:
                            self._raise_http(response.status_code, request=request)
                        content = response.content
                        if len(content) > _MAX_RESPONSE_BYTES:
                            raise EvidenceProviderError("evidence_invalid_response", False)
                        pages.append(
                            CapturedPage(
                                sequence=len(pages) + 1,
                                content=content,
                                sha256=hashlib.sha256(content).hexdigest(),
                            )
                        )
                        payload = self._payload(content)
                        rows.extend(self._rows(request, payload["bars"], batch_symbols))
                        next_token = payload["next_page_token"]
                        if next_token is None:
                            break
                        if (
                            type(next_token) is not str
                            or not next_token
                            or next_token in seen_tokens
                        ):
                            raise EvidenceProviderError("evidence_invalid_response", False)
                        seen_tokens.add(next_token)
                        token = next_token
                    else:
                        raise EvidenceProviderError("evidence_invalid_response", False)
        except EvidenceProviderError as error:
            raise error.for_source("alpaca_sip", "us_equity_daily_bars") from error
        except httpx.HTTPError as error:
            raise EvidenceProviderError(
                "evidence_provider_unavailable",
                True,
                provider="alpaca_sip",
                dataset="us_equity_daily_bars",
            ) from error
        except (KeyError, TypeError, ValueError, OverflowError, json.JSONDecodeError):
            raise EvidenceProviderError(
                "evidence_invalid_response",
                False,
                provider="alpaca_sip",
                dataset="us_equity_daily_bars",
            ) from None
        if not rows:
            raise EvidenceProviderError(
                "evidence_invalid_response",
                False,
                provider="alpaca_sip",
                dataset="us_equity_daily_bars",
            )
        grid = [(row.ticker, row.session) for row in rows]
        if len(grid) != len(set(grid)):
            raise EvidenceProviderError(
                "evidence_invalid_response",
                False,
                provider="alpaca_sip",
                dataset="us_equity_daily_bars",
            )
        ordered = tuple(sorted(rows, key=lambda row: (row.ticker, row.session)))
        return CapturedEvidence(request, tuple(pages), ordered, self._clock().astimezone(UTC))

    def _raise_http(self, status: int, *, request: EvidenceRequest) -> None:
        if status == 401:
            raise EvidenceProviderError("evidence_authentication_failed", False)
        if status == 403 and self._clock().astimezone(UTC) < (
            self._calendar.session_close(request.end) + timedelta(minutes=15)
        ):
            # Alpaca Basic permits historical SIP bars once the most recent
            # 15-minute window has elapsed.  A request made just after the
            # close therefore looks like an entitlement failure even though
            # the same credential succeeds when the embargo expires.
            raise EvidenceProviderError("evidence_rate_limited", True)
        if status in {402, 403}:
            raise EvidenceProviderError("evidence_entitlement_unavailable", False)
        if status == 429:
            raise EvidenceProviderError("evidence_rate_limited", True)
        if status >= 500:
            raise EvidenceProviderError("evidence_provider_unavailable", True)
        raise EvidenceProviderError("evidence_invalid_response", False)

    @staticmethod
    def _payload(content: bytes) -> dict[str, object]:
        def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
            result: dict[str, object] = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("duplicate response key")
                result[key] = value
            return result

        value = json.loads(content.decode("utf-8"), object_pairs_hook=unique)
        if not isinstance(value, dict) or set(value) != {"bars", "next_page_token"}:
            raise ValueError("Alpaca SIP response schema is invalid")
        if not isinstance(value["bars"], dict):
            raise ValueError("Alpaca SIP bars schema is invalid")
        return value

    def _rows(
        self,
        request: EvidenceRequest,
        bars: object,
        provider_symbols: dict[str, str],
    ) -> tuple[MarketEvidenceRow, ...]:
        if not isinstance(bars, dict) or not set(bars).issubset(provider_symbols):
            raise ValueError("Alpaca SIP symbol scope is invalid")
        result: list[MarketEvidenceRow] = []
        for provider_ticker, values in bars.items():
            if type(provider_ticker) is not str or not isinstance(values, list):
                raise ValueError("Alpaca SIP bars schema is invalid")
            ticker = provider_symbols[provider_ticker]
            for item in values:
                if not isinstance(item, dict) or set(item) != {
                    "o",
                    "h",
                    "l",
                    "c",
                    "v",
                    "n",
                    "vw",
                    "t",
                }:
                    raise ValueError("Alpaca SIP bar schema is invalid")
                if _is_zero_liquidity_terminal_sentinel(item):
                    continue
                timestamp = datetime.fromisoformat(str(item["t"]).replace("Z", "+00:00"))
                if timestamp.tzinfo is None or timestamp.utcoffset() is None:
                    raise ValueError("Alpaca SIP timestamp is invalid")
                session = timestamp.astimezone(ZoneInfo("America/New_York")).date()
                if not request.start <= session <= request.end:
                    raise ValueError("Alpaca SIP session scope is invalid")
                result.append(
                    MarketEvidenceRow.daily_bar(
                        session=session,
                        ticker=ticker,
                        open=item["o"],
                        high=item["h"],
                        low=item["l"],
                        close=item["c"],
                        volume=item["v"],
                        trade_count=item["n"],
                        vwap=item["vw"],
                        available_at=self._calendar.session_close(session),
                    )
                )
        return tuple(result)

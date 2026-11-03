from __future__ import annotations

import json
import time
from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import parse_qsl, urlsplit

import httpx
from pydantic import SecretStr

from us_stock_quant.domain.market_evidence import CorporateActionCandidate, EvidenceRequest
from us_stock_quant.infrastructure.alpaca_corporate_actions_provider import CorporateActionCapture
from us_stock_quant.infrastructure.alpaca_sip_provider import CapturedPage, EvidenceProviderError

_BASE = "https://api.massive.com/stocks/v1"
_MAX_BYTES = 16 * 1024 * 1024
_MAX_PAGES = 100
_MAX_SYMBOLS_PER_REQUEST = 100
_CREDENTIALS = frozenset({"api_key", "apikey", "token", "secret", "access_token"})


def _date(value: object) -> date:
    if type(value) is not str:
        raise ValueError("corporate action date is invalid")
    return date.fromisoformat(value)


def _decimal(value: object) -> Decimal:
    if type(value) not in {int, float}:
        raise ValueError("corporate action number is invalid")
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("corporate action number is invalid") from None
    if not result.is_finite() or result <= 0:
        raise ValueError("corporate action number is invalid")
    return result


class MassiveCorporateActionsProvider:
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
            raise ValueError("Massive corporate-action key is required")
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

    def __repr__(self) -> str:
        return "MassiveCorporateActionsProvider(configured=True)"

    def fetch(self, *, symbols: tuple[str, ...], start: date, end: date) -> CorporateActionCapture:
        request = EvidenceRequest.corporate_actions(
            "massive_corporate_actions", symbols, start, end
        )
        headers = {"Authorization": f"Bearer {self._api_key.get_secret_value()}"}
        pages: list[CapturedPage] = []
        items: list[CorporateActionCandidate] = []
        received_at = self._clock().astimezone(UTC)
        try:
            with httpx.Client(
                timeout=30, follow_redirects=False, transport=self._transport
            ) as client:
                for kind in ("splits", "dividends"):
                    for offset in range(0, len(request.symbols), _MAX_SYMBOLS_PER_REQUEST):
                        batch = request.symbols[offset : offset + _MAX_SYMBOLS_PER_REQUEST]
                        url = f"{_BASE}/{kind}"
                        params: dict[str, str] | None = {
                            "ticker.any_of": ",".join(batch),
                            "execution_date.gte"
                            if kind == "splits"
                            else "ex_dividend_date.gte": start.isoformat(),
                            "execution_date.lte"
                            if kind == "splits"
                            else "ex_dividend_date.lte": end.isoformat(),
                            "limit": "1000",
                            "sort": "execution_date.asc"
                            if kind == "splits"
                            else "ex_dividend_date.asc",
                        }
                        seen: set[str] = set()
                        for _ in range(_MAX_PAGES):
                            identity = str(
                                httpx.URL(url) if params is None else httpx.URL(url, params=params)
                            )
                            if identity in seen:
                                raise ValueError("pagination cycle")
                            seen.add(identity)
                            self._wait_for_request_slot()
                            response = client.get(url, params=params, headers=headers)
                            params = None
                            if 300 <= response.status_code < 400:
                                raise ValueError("redirect is invalid")
                            if response.status_code >= 400:
                                self._raise_http(response.status_code)
                            if len(response.content) > _MAX_BYTES:
                                raise ValueError("response is too large")
                            pages.append(CapturedPage.from_bytes(len(pages) + 1, response.content))
                            payload = json.loads(response.content)
                            if not isinstance(payload, dict):
                                raise ValueError("response schema is invalid")
                            keys = set(payload)
                            if (
                                not {"status", "results"}.issubset(keys)
                                or not keys.issubset(
                                    {"status", "request_id", "results", "next_url"}
                                )
                                or payload["status"] != "OK"
                                or not isinstance(payload["results"], list)
                            ):
                                raise ValueError("response schema is invalid")
                            request_id = payload.get("request_id")
                            if request_id is not None and (
                                type(request_id) is not str
                                or not request_id
                                or len(request_id) > 128
                            ):
                                raise ValueError("response schema is invalid")
                            for raw in payload["results"]:
                                if not isinstance(raw, dict) or type(raw.get("ticker")) is not str:
                                    raise ValueError("corporate action schema is invalid")
                                if raw["ticker"] in batch:
                                    item = self._item(request, kind, raw, received_at)
                                    if item is not None:
                                        items.append(item)
                            next_url = self._next(payload.get("next_url"))
                            if next_url is None:
                                break
                            url = next_url
                        else:
                            raise ValueError("pagination exceeds limit")
            ordered = tuple(
                sorted(
                    items,
                    key=lambda item: (
                        item.ticker,
                        item.effective_date,
                        item.action_type,
                        item.provider_event_id,
                    ),
                )
            )
            if len({item.provider_event_id for item in ordered}) != len(ordered):
                raise ValueError("duplicate corporate action")
            return CorporateActionCapture(
                request,
                tuple(pages),
                ordered,
                received_at,
                "massive-corporate-actions-v3",
            )
        except EvidenceProviderError as error:
            raise error.for_source(
                "massive_corporate_actions",
                "us_equity_corporate_actions",
            ) from error
        except httpx.HTTPError as error:
            raise EvidenceProviderError(
                "evidence_provider_unavailable",
                True,
                provider="massive_corporate_actions",
                dataset="us_equity_corporate_actions",
            ) from error
        except (KeyError, TypeError, ValueError, OverflowError, json.JSONDecodeError):
            raise EvidenceProviderError(
                "evidence_invalid_response",
                False,
                provider="massive_corporate_actions",
                dataset="us_equity_corporate_actions",
            ) from None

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
    def _next(value: object) -> str | None:
        if value is None:
            return None
        if type(value) is not str or not value:
            raise ValueError("pagination URL is invalid")
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
            or parsed.hostname != "api.massive.com"
            or parsed.port not in {None, 443}
            or parsed.username is not None
            or parsed.password is not None
            or parsed.fragment
            or any(name.lower() in _CREDENTIALS for name, _ in parse_qsl(parsed.query))
        ):
            raise ValueError("pagination URL is invalid")
        return value

    @staticmethod
    def _item(
        request: EvidenceRequest,
        kind: str,
        raw: object,
        received_at: datetime,
    ) -> CorporateActionCandidate | None:
        if not isinstance(raw, dict):
            raise ValueError("corporate action schema is invalid")
        if kind == "splits":
            required = {
                "id",
                "ticker",
                "execution_date",
                "split_from",
                "split_to",
            }
            allowed = required | {"adjustment_type", "historical_adjustment_factor"}
            if not required.issubset(raw) or not set(raw).issubset(allowed):
                raise ValueError("corporate action schema is invalid")
            if "adjustment_type" in raw and raw["adjustment_type"] not in {
                "forward_split",
                "reverse_split",
                "stock_dividend",
            }:
                raise ValueError("corporate action schema is invalid")
            if "historical_adjustment_factor" in raw:
                _decimal(raw["historical_adjustment_factor"])
            effective = _date(raw["execution_date"])
            if (
                raw["ticker"] not in request.symbols
                or not request.start <= effective <= request.end
            ):
                raise ValueError("corporate action scope is invalid")
            # Massive's current split contract has no declaration/record/payable dates.
            # The formal policy forbids inventing them, so a non-empty split page is
            # retained only as raw captured evidence and cannot become a candidate.
            return None
        else:
            required = {
                "id",
                "ticker",
                "ex_dividend_date",
                "cash_amount",
                "currency",
            }
            allowed = required | {
                "declaration_date",
                "record_date",
                "pay_date",
                "distribution_type",
                "frequency",
                "historical_adjustment_factor",
                "split_adjusted_cash_amount",
            }
            if not required.issubset(raw) or not set(raw).issubset(allowed):
                raise ValueError("corporate action schema is invalid")
            if "distribution_type" in raw and raw["distribution_type"] not in {
                "recurring",
                "special",
                "supplemental",
                "irregular",
                "unknown",
            }:
                raise ValueError("corporate action schema is invalid")
            if "frequency" in raw and (type(raw["frequency"]) is not int or raw["frequency"] < 0):
                raise ValueError("corporate action schema is invalid")
            for field in ("historical_adjustment_factor", "split_adjusted_cash_amount"):
                if field in raw and raw[field] is not None:
                    _decimal(raw[field])
            effective = _date(raw["ex_dividend_date"])
            ratio = None
            cash = _decimal(raw["cash_amount"]).normalize()
            currency = raw["currency"]
            action_type = "dividend"
        ticker = raw["ticker"]
        if ticker not in request.symbols or not request.start <= effective <= request.end:
            raise ValueError("corporate action scope is invalid")
        return CorporateActionCandidate.create(
            provider="massive_corporate_actions",
            provider_event_id=raw["id"],
            ticker=ticker,
            action_type=action_type,
            declaration_date=(
                None if raw.get("declaration_date") is None else _date(raw["declaration_date"])
            ),
            effective_date=effective,
            record_date=None if raw.get("record_date") is None else _date(raw["record_date"]),
            payable_date=None if raw.get("pay_date") is None else _date(raw["pay_date"]),
            ratio=ratio,
            cash=cash,
            currency=currency,
            received_at=received_at,
        )


def parse_massive_corporate_action_pages(
    request: EvidenceRequest,
    pages: tuple[bytes, ...],
    received_at: datetime,
) -> tuple[CorporateActionCandidate, ...]:
    """Strictly reparse captured Massive v3 pages for independent receipt verification."""
    if (
        not isinstance(request, EvidenceRequest)
        or request.provider != "massive_corporate_actions"
        or request.kind != "corporate_actions"
        or not isinstance(pages, tuple)
        or not pages
        or type(received_at) is not datetime
        or received_at.tzinfo is None
        or received_at.utcoffset() is None
    ):
        raise ValueError("Massive corporate action evidence is invalid")
    items: list[CorporateActionCandidate] = []
    for page in pages:
        if not isinstance(page, bytes) or len(page) > _MAX_BYTES:
            raise ValueError("Massive corporate action evidence is invalid")
        payload = json.loads(page)
        if (
            not isinstance(payload, dict)
            or not {"status", "results"}.issubset(payload)
            or not set(payload).issubset({"status", "request_id", "results", "next_url"})
            or payload["status"] != "OK"
            or not isinstance(payload["results"], list)
        ):
            raise ValueError("Massive corporate action evidence is invalid")
        request_id = payload.get("request_id")
        if request_id is not None and (
            type(request_id) is not str or not request_id or len(request_id) > 128
        ):
            raise ValueError("Massive corporate action evidence is invalid")
        MassiveCorporateActionsProvider._next(payload.get("next_url"))
        for raw in payload["results"]:
            if not isinstance(raw, dict):
                raise ValueError("Massive corporate action evidence is invalid")
            if "execution_date" in raw and "ex_dividend_date" not in raw:
                kind = "splits"
            elif "ex_dividend_date" in raw and "execution_date" not in raw:
                kind = "dividends"
            else:
                raise ValueError("Massive corporate action evidence is invalid")
            item = MassiveCorporateActionsProvider._item(
                request,
                kind,
                raw,
                received_at.astimezone(UTC),
            )
            if item is not None:
                items.append(item)
    ordered = tuple(
        sorted(
            items,
            key=lambda item: (
                item.ticker,
                item.effective_date,
                item.action_type,
                item.provider_event_id,
            ),
        )
    )
    if len({item.provider_event_id for item in ordered}) != len(ordered):
        raise ValueError("Massive corporate action evidence is invalid")
    return ordered


__all__ = ["MassiveCorporateActionsProvider", "parse_massive_corporate_action_pages"]

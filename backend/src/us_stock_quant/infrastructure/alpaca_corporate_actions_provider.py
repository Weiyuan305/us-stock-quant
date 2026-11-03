from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation

import httpx
from pydantic import SecretStr

from us_stock_quant.domain.market_evidence import CorporateActionCandidate, EvidenceRequest
from us_stock_quant.infrastructure.alpaca_sip_provider import (
    CapturedPage,
    EvidenceProviderError,
)

_URL = "https://data.alpaca.markets/v1/corporate-actions"
_MAX_BYTES = 16 * 1024 * 1024
_MAX_PAGES = 100
_MAX_SYMBOLS_PER_REQUEST = 100
_MAX_SYMBOLS = 2_000
_ACTION_TYPES = "forward_split,reverse_split,cash_dividend"
_ROOT_KEYS = frozenset({"corporate_actions", "next_page_token"})
_ACTION_GROUPS = frozenset({"cash_dividends", "forward_splits", "reverse_splits"})


@dataclass(frozen=True, slots=True)
class CorporateActionCapture:
    request: EvidenceRequest
    pages: tuple[CapturedPage, ...]
    items: tuple[CorporateActionCandidate, ...]
    received_at: datetime
    parser_version: str


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate corporate action response key")
        result[key] = value
    return result


def _date(value: object) -> date:
    if type(value) is not str:
        raise ValueError("corporate action date is invalid")
    return date.fromisoformat(value)


def _optional_date(value: object) -> date | None:
    return None if value is None else _date(value)


def _decimal(value: object) -> Decimal:
    if type(value) not in {str, int, float}:
        raise ValueError("corporate action number is invalid")
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("corporate action number is invalid") from None
    if not result.is_finite() or result <= 0:
        raise ValueError("corporate action number is invalid")
    return result


class AlpacaCorporateActionsProvider:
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
            raise ValueError("Alpaca corporate-action credentials are required")
        self._api_key = api_key
        self._secret_key = secret_key
        self._transport = transport
        self._clock = clock

    def __repr__(self) -> str:
        return "AlpacaCorporateActionsProvider(configured=True)"

    def fetch(self, *, symbols: tuple[str, ...], start: date, end: date) -> CorporateActionCapture:
        request = EvidenceRequest.corporate_actions("alpaca_corporate_actions", symbols, start, end)
        headers = {
            "APCA-API-KEY-ID": self._api_key.get_secret_value(),
            "APCA-API-SECRET-KEY": self._secret_key.get_secret_value(),
        }
        provider_symbols = {symbol.replace("-", "."): symbol for symbol in request.symbols}
        if len(provider_symbols) != len(request.symbols) or len(provider_symbols) > _MAX_SYMBOLS:
            raise ValueError("Alpaca corporate-action symbol mapping is ambiguous")
        base_params = {
            "types": _ACTION_TYPES,
            "region": "us",
            "start": start.isoformat(),
            "end": end.isoformat(),
            "limit": "1000",
            "data_quality": "complete",
            "sort": "asc",
        }
        try:
            pages: list[CapturedPage] = []
            scoped_values: list[tuple[str, object, dict[str, str]]] = []
            provider_items = tuple(provider_symbols.items())
            for batch_start in range(0, len(provider_items), _MAX_SYMBOLS_PER_REQUEST):
                batch_symbols = dict(
                    provider_items[batch_start : batch_start + _MAX_SYMBOLS_PER_REQUEST]
                )
                batch_pages, values = self._pages(
                    headers,
                    {**base_params, "symbols": ",".join(batch_symbols)},
                )
                pages.extend(
                    CapturedPage.from_bytes(len(pages) + 1, page.content) for page in batch_pages
                )
                scoped_values.extend((group, value, batch_symbols) for group, value in values)
            received_at = self._clock().astimezone(UTC)
            candidates = tuple(
                self._item(
                    request,
                    group,
                    value,
                    received_at,
                    provider_symbols=batch_symbols,
                )
                for group, value, batch_symbols in scoped_values
            )
            items = tuple(
                sorted(
                    (item for item in candidates if item is not None),
                    key=lambda item: (
                        item.ticker,
                        item.effective_date,
                        item.action_type,
                        item.provider_event_id,
                    ),
                )
            )
            if len({item.provider_event_id for item in items}) != len(items):
                raise ValueError("duplicate corporate action")
            return CorporateActionCapture(
                request,
                tuple(pages),
                items,
                received_at,
                "alpaca-corporate-actions-v4",
            )
        except EvidenceProviderError as error:
            raise error.for_source(
                "alpaca_corporate_actions",
                "us_equity_corporate_actions",
            ) from error
        except httpx.HTTPError as error:
            raise EvidenceProviderError(
                "evidence_provider_unavailable",
                True,
                provider="alpaca_corporate_actions",
                dataset="us_equity_corporate_actions",
            ) from error
        except (KeyError, TypeError, ValueError, OverflowError, json.JSONDecodeError):
            raise EvidenceProviderError(
                "evidence_invalid_response",
                False,
                provider="alpaca_corporate_actions",
                dataset="us_equity_corporate_actions",
            ) from None

    def _pages(
        self,
        headers: dict[str, str],
        base_params: dict[str, str],
    ) -> tuple[tuple[CapturedPage, ...], tuple[tuple[str, object], ...]]:
        pages: list[CapturedPage] = []
        values: list[tuple[str, object]] = []
        page_token: str | None = None
        seen_tokens: set[str] = set()
        with httpx.Client(
            timeout=30,
            follow_redirects=False,
            transport=self._transport,
        ) as client:
            for _page_number in range(_MAX_PAGES):
                params = dict(base_params)
                if page_token is not None:
                    params["page_token"] = page_token
                response = client.get(_URL, params=params, headers=headers)
                if 300 <= response.status_code < 400:
                    raise EvidenceProviderError("evidence_invalid_response", False)
                if response.status_code >= 400:
                    self._raise_http(response.status_code)
                if len(response.content) > _MAX_BYTES:
                    raise ValueError("response is too large")
                pages.append(CapturedPage.from_bytes(len(pages) + 1, response.content))
                payload = json.loads(response.content, object_pairs_hook=_unique_object)
                page_values, next_token = self._payload(payload)
                values.extend(page_values)
                if next_token is None:
                    break
                if next_token in seen_tokens:
                    raise ValueError("corporate action pagination cycle")
                seen_tokens.add(next_token)
                page_token = next_token
            else:
                raise ValueError("corporate action pagination exceeds page limit")
        return tuple(pages), tuple(values)

    @staticmethod
    def _payload(payload: object) -> tuple[list[tuple[str, object]], str | None]:
        if not isinstance(payload, dict) or set(payload) != _ROOT_KEYS:
            raise ValueError("response schema is invalid")
        groups = payload["corporate_actions"]
        if not isinstance(groups, dict) or not set(groups) <= _ACTION_GROUPS:
            raise ValueError("response schema is invalid")
        values: list[tuple[str, object]] = []
        for group, items in groups.items():
            if not isinstance(items, list):
                raise ValueError("response schema is invalid")
            values.extend((group, item) for item in items)
        token = payload["next_page_token"]
        if token is not None and (type(token) is not str or not token or len(token) > 4096):
            raise ValueError("response pagination is invalid")
        return values, token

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
    def _item(
        request: EvidenceRequest,
        group: str,
        raw: object,
        received_at: datetime,
        *,
        provider_symbols: dict[str, str],
    ) -> CorporateActionCandidate | None:
        common = {
            "id",
            "symbol",
            "process_date",
            "ex_date",
        }
        settlement_dates = {"record_date", "payable_date"}
        optional = {"isin", "currency"}
        if group == "cash_dividends":
            expected = common | {"cusip", "rate", "foreign", "special"}
            optional |= {
                "sub_type",
                "due_bill_on_date",
                "due_bill_off_date",
                *settlement_dates,
            }
        elif group in {"forward_splits", "reverse_splits"}:
            expected = common | {"old_rate", "new_rate"}
            optional |= {
                "cusip",
                "old_cusip",
                "new_cusip",
                "new_symbol",
                "due_bill_redemption_date",
                *settlement_dates,
            }
        else:
            raise ValueError("corporate action schema is invalid")
        if (
            not isinstance(raw, dict)
            or not expected <= set(raw)
            or not set(raw) <= expected | optional
        ):
            raise ValueError("corporate action schema is invalid")
        provider_ticker = raw["symbol"]
        if type(provider_ticker) is not str or provider_ticker not in provider_symbols:
            raise ValueError("corporate action symbol is invalid")
        ticker = provider_symbols[provider_ticker]
        if ticker not in request.symbols:
            raise ValueError("corporate action symbol is invalid")
        if group in {"forward_splits", "reverse_splits"}:
            ratio = (_decimal(raw["new_rate"]) / _decimal(raw["old_rate"])).normalize()
            if (group == "reverse_splits" and ratio >= 1) or (
                group == "forward_splits" and ratio <= 1
            ):
                raise ValueError("corporate action split ratio is invalid")
            cash = None
            currency = None
            action_type = "split"
        else:
            ratio = None
            cash = _decimal(raw["rate"]).normalize()
            foreign = raw["foreign"]
            if type(foreign) is not bool:
                raise ValueError("corporate action currency is invalid")
            currency = raw.get("currency") if foreign else raw.get("currency", "USD")
            if not foreign and currency != "USD":
                raise ValueError("corporate action currency is invalid")
            action_type = "dividend"
        effective = _date(raw["ex_date"])
        if not request.start <= effective <= request.end:
            return None
        return CorporateActionCandidate.create(
            provider="alpaca_corporate_actions",
            provider_event_id=raw["id"],
            ticker=ticker,
            action_type=action_type,
            declaration_date=_date(raw["process_date"]),
            effective_date=effective,
            record_date=_optional_date(raw.get("record_date")),
            payable_date=_optional_date(raw.get("payable_date")),
            ratio=ratio,
            cash=cash,
            currency=currency,
            received_at=received_at,
        )


def parse_corporate_action_pages(
    request: EvidenceRequest,
    pages: tuple[bytes, ...],
    received_at: datetime,
) -> tuple[CorporateActionCandidate, ...]:
    """Reparse immutable Alpaca pages using the production schema rules."""
    if (
        not isinstance(request, EvidenceRequest)
        or request.provider != "alpaca_corporate_actions"
        or request.kind != "corporate_actions"
        or not isinstance(pages, tuple)
        or not pages
        or not isinstance(received_at, datetime)
        or received_at.tzinfo is None
        or received_at.utcoffset() is None
    ):
        raise ValueError("corporate action evidence is invalid")
    provider_symbols = {symbol.replace("-", "."): symbol for symbol in request.symbols}
    if len(provider_symbols) != len(request.symbols):
        raise ValueError("corporate action symbol mapping is ambiguous")
    candidates: list[CorporateActionCandidate] = []
    for page in pages:
        if not isinstance(page, bytes) or len(page) > _MAX_BYTES:
            raise ValueError("corporate action evidence is invalid")
        payload = json.loads(page, object_pairs_hook=_unique_object)
        values, _next_token = AlpacaCorporateActionsProvider._payload(payload)
        for group, raw in values:
            item = AlpacaCorporateActionsProvider._item(
                request,
                group,
                raw,
                received_at.astimezone(UTC),
                provider_symbols=provider_symbols,
            )
            if item is not None:
                candidates.append(item)
    ordered = tuple(
        sorted(
            candidates,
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
    return ordered


__all__ = [
    "AlpacaCorporateActionsProvider",
    "CorporateActionCapture",
    "parse_corporate_action_pages",
]

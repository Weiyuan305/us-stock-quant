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

_URL = "https://api.alpaca.markets/v2/corporate_actions/announcements"
_MAX_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class CorporateActionCapture:
    request: EvidenceRequest
    pages: tuple[CapturedPage, ...]
    items: tuple[CorporateActionCandidate, ...]
    received_at: datetime
    parser_version: str


def _date(value: object) -> date:
    if type(value) is not str:
        raise ValueError("corporate action date is invalid")
    return date.fromisoformat(value)


def _decimal(value: object) -> Decimal:
    if type(value) is not str:
        raise ValueError("corporate action number is invalid")
    try:
        result = Decimal(value)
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
        params = {
            "symbols": ",".join(request.symbols),
            "since": start.isoformat(),
            "until": end.isoformat(),
            "sort": "asc",
        }
        try:
            with httpx.Client(
                timeout=30, follow_redirects=False, transport=self._transport
            ) as client:
                response = client.get(_URL, params=params, headers=headers)
            if 300 <= response.status_code < 400:
                raise EvidenceProviderError("evidence_invalid_response", False)
            if response.status_code >= 400:
                self._raise_http(response.status_code)
            if len(response.content) > _MAX_BYTES:
                raise ValueError("response is too large")
            payload = json.loads(response.content)
            if not isinstance(payload, list):
                raise ValueError("response schema is invalid")
            received_at = self._clock().astimezone(UTC)
            items = tuple(
                sorted(
                    (self._item(request, value, received_at) for value in payload),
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
            page = CapturedPage.from_bytes(1, response.content)
            return CorporateActionCapture(
                request, (page,), items, received_at, "alpaca-corporate-actions-v1"
            )
        except EvidenceProviderError:
            raise
        except httpx.HTTPError as error:
            raise EvidenceProviderError("evidence_provider_unavailable", True) from error
        except (KeyError, TypeError, ValueError, OverflowError, json.JSONDecodeError):
            raise EvidenceProviderError("evidence_invalid_response", False) from None

    @staticmethod
    def _raise_http(status: int) -> None:
        if status in {401, 402, 403}:
            raise EvidenceProviderError("evidence_entitlement_unavailable", False)
        if status == 429:
            raise EvidenceProviderError("evidence_rate_limited", True)
        if status >= 500:
            raise EvidenceProviderError("evidence_provider_unavailable", True)
        raise EvidenceProviderError("evidence_invalid_response", False)

    @staticmethod
    def _item(
        request: EvidenceRequest, raw: object, received_at: datetime
    ) -> CorporateActionCandidate:
        if not isinstance(raw, dict) or set(raw) != {
            "id",
            "ca_type",
            "initiating_symbol",
            "declaration_date",
            "ex_date",
            "record_date",
            "payable_date",
            "old_rate",
            "new_rate",
            "cash",
            "currency",
        }:
            raise ValueError("corporate action schema is invalid")
        ticker = raw["initiating_symbol"]
        if type(ticker) is not str or ticker not in request.symbols:
            raise ValueError("corporate action symbol is invalid")
        action = raw["ca_type"]
        if action == "split":
            old = _decimal(raw["old_rate"])
            ratio = (_decimal(raw["new_rate"]) / old).normalize()
            cash = None
            currency = None
            action_type = "split"
        elif action == "cash_dividend":
            ratio = None
            cash = _decimal(raw["cash"]).normalize()
            currency = raw["currency"]
            action_type = "dividend"
        else:
            raise ValueError("corporate action type is invalid")
        effective = _date(raw["ex_date"])
        if not request.start <= effective <= request.end:
            raise ValueError("corporate action is outside requested range")
        return CorporateActionCandidate.create(
            provider="alpaca_corporate_actions",
            provider_event_id=raw["id"],
            ticker=ticker,
            action_type=action_type,
            declaration_date=_date(raw["declaration_date"]),
            effective_date=effective,
            record_date=_date(raw["record_date"]),
            payable_date=_date(raw["payable_date"]),
            ratio=ratio,
            cash=cash,
            currency=currency,
            received_at=received_at,
        )


__all__ = ["AlpacaCorporateActionsProvider", "CorporateActionCapture"]

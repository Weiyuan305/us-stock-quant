from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from us_stock_quant.infrastructure.alpaca_corporate_actions_provider import (
    AlpacaCorporateActionsProvider,
)
from us_stock_quant.infrastructure.alpaca_sip_provider import EvidenceProviderError

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "evidence"
NOW = datetime(2024, 6, 12, 12, tzinfo=UTC)


def test_alpaca_actions_use_header_credentials_and_preserve_public_fields() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200, content=(FIXTURES / "alpaca_corporate_actions.json").read_bytes()
        )

    provider = AlpacaCorporateActionsProvider(
        SecretStr("test-key"),
        SecretStr("test-secret"),
        transport=httpx.MockTransport(handler),
        clock=lambda: NOW,
    )
    captured = provider.fetch(
        symbols=("NVDA", "AAPL"), start=date(2024, 5, 1), end=date(2024, 6, 30)
    )

    assert [item.provider_event_id for item in captured.items] == [
        "alpaca-dividend-1",
        "alpaca-split-1",
    ]
    split = next(item for item in captured.items if item.action_type == "split")
    assert str(split.ratio) == "1E+1"
    dividend = next(item for item in captured.items if item.action_type == "dividend")
    assert (str(dividend.cash), dividend.currency) == ("0.25", "USD")
    assert dividend.record_date == date(2024, 5, 13)
    assert dividend.payable_date == date(2024, 5, 16)
    request = requests[0]
    assert request.url.host == "api.alpaca.markets"
    assert request.url.params["symbols"] == "AAPL,NVDA"
    assert request.url.params["since"] == "2024-05-01"
    assert request.url.params["until"] == "2024-06-30"
    assert request.headers["APCA-API-KEY-ID"] == "test-key"
    assert "test-key" not in str(request.url)


@pytest.mark.parametrize(
    "status,code",
    [
        (403, "evidence_entitlement_unavailable"),
        (429, "evidence_rate_limited"),
        (503, "evidence_provider_unavailable"),
    ],
)
def test_alpaca_actions_map_safe_provider_errors(status: int, code: str) -> None:
    provider = AlpacaCorporateActionsProvider(
        SecretStr("private-key"),
        SecretStr("private-secret"),
        transport=httpx.MockTransport(lambda _request: httpx.Response(status)),
        clock=lambda: NOW,
    )
    with pytest.raises(EvidenceProviderError) as captured:
        provider.fetch(symbols=("AAPL",), start=date(2024, 1, 1), end=date(2024, 2, 1))
    assert captured.value.code == code
    assert "private" not in str(captured.value)


@pytest.mark.parametrize(
    "mutation",
    [
        lambda item: item.update({"initiating_symbol": "MSFT"}),
        lambda item: item.update({"declaration_date": None}),
        lambda item: item.update({"new_rate": True}),
        lambda item: item.update({"extra": "unexpected"}),
        lambda item: item.update({"ex_date": "2025-01-01"}),
    ],
)
def test_alpaca_actions_reject_non_authoritative_rows(mutation) -> None:  # type: ignore[no-untyped-def]
    payload = json.loads((FIXTURES / "alpaca_corporate_actions.json").read_text())
    mutation(payload[0])
    provider = AlpacaCorporateActionsProvider(
        SecretStr("test-key"),
        SecretStr("test-secret"),
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, json=payload)),
        clock=lambda: NOW,
    )
    with pytest.raises(EvidenceProviderError, match="could not be completed"):
        provider.fetch(symbols=("NVDA", "AAPL"), start=date(2024, 5, 1), end=date(2024, 6, 30))

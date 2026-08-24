from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from us_stock_quant.infrastructure.alpaca_sip_provider import EvidenceProviderError
from us_stock_quant.infrastructure.massive_corporate_actions_provider import (
    MassiveCorporateActionsProvider,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "evidence"
NOW = datetime(2024, 6, 12, 12, tzinfo=UTC)


def test_massive_actions_fetch_both_endpoints_and_normalize_exact_economics() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        ticker = request.url.params["ticker"]
        if request.url.path.endswith("/splits") and ticker == "NVDA":
            return httpx.Response(200, content=(FIXTURES / "massive_splits.json").read_bytes())
        if request.url.path.endswith("/dividends") and ticker == "AAPL":
            return httpx.Response(200, content=(FIXTURES / "massive_dividends.json").read_bytes())
        return httpx.Response(200, json={"status": "OK", "results": [], "next_url": None})

    captured = MassiveCorporateActionsProvider(
        SecretStr("test-massive-key"), transport=httpx.MockTransport(handler), clock=lambda: NOW
    ).fetch(symbols=("NVDA", "AAPL"), start=date(2024, 5, 1), end=date(2024, 6, 30))

    assert len(requests) == 4
    assert all(request.url.host == "api.massive.com" for request in requests)
    assert all(
        request.headers["Authorization"] == "Bearer test-massive-key" for request in requests
    )
    assert all("test-massive-key" not in str(request.url) for request in requests)
    assert [(item.ticker, item.action_type) for item in captured.items] == [
        ("AAPL", "dividend"),
        ("NVDA", "split"),
    ]


def test_massive_rejects_cross_origin_or_credential_pagination() -> None:
    for next_url in (
        "https://evil.example/v3/reference/splits",
        "https://api.massive.com/v3/reference/splits?apiKey=private",
    ):
        payload = json.loads((FIXTURES / "massive_splits.json").read_text())
        payload["next_url"] = next_url
        provider = MassiveCorporateActionsProvider(
            SecretStr("test-key"),
            transport=httpx.MockTransport(
                lambda _request, value=payload: httpx.Response(200, json=value)
            ),
            clock=lambda: NOW,
        )
        with pytest.raises(EvidenceProviderError):
            provider.fetch(symbols=("NVDA",), start=date(2024, 5, 1), end=date(2024, 6, 30))


def test_massive_rejects_partial_symbol_coverage() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        payload = {"status": "OK", "results": [], "next_url": None}
        if request.url.path.endswith("/splits"):
            payload = json.loads((FIXTURES / "massive_splits.json").read_text())
        return httpx.Response(200, json=payload)

    provider = MassiveCorporateActionsProvider(
        SecretStr("test-key"), transport=httpx.MockTransport(handler), clock=lambda: NOW
    )
    with pytest.raises(EvidenceProviderError, match="could not be completed"):
        provider.fetch(
            symbols=("NVDA", "AAPL", "MSFT"), start=date(2024, 5, 1), end=date(2024, 6, 30)
        )

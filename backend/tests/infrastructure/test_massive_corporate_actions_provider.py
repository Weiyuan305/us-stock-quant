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


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, "evidence_authentication_failed"),
        (403, "evidence_entitlement_unavailable"),
    ],
)
def test_massive_actions_distinguish_authentication_from_entitlement(
    status: int,
    code: str,
) -> None:
    provider = MassiveCorporateActionsProvider(
        SecretStr("test-key"),
        transport=httpx.MockTransport(lambda _request: httpx.Response(status)),
        clock=lambda: NOW,
    )

    with pytest.raises(EvidenceProviderError) as captured:
        provider.fetch(
            symbols=("AAPL",),
            start=date(2024, 5, 1),
            end=date(2024, 6, 30),
        )

    assert captured.value.code == code
    assert captured.value.provider == "massive_corporate_actions"


def test_massive_current_endpoints_normalize_complete_dividend_economics() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/dividends"):
            return httpx.Response(200, content=(FIXTURES / "massive_dividends.json").read_bytes())
        return httpx.Response(
            200,
            json={"status": "OK", "request_id": "request-empty", "results": []},
        )

    captured = MassiveCorporateActionsProvider(
        SecretStr("test-massive-key"), transport=httpx.MockTransport(handler), clock=lambda: NOW
    ).fetch(symbols=("NVDA", "AAPL"), start=date(2024, 5, 1), end=date(2024, 6, 30))

    assert len(requests) == 2
    assert all(request.url.host == "api.massive.com" for request in requests)
    assert all(request.url.path.startswith("/stocks/v1/") for request in requests)
    assert all(request.url.params["ticker.any_of"] == "AAPL,NVDA" for request in requests)
    assert all(
        request.headers["Authorization"] == "Bearer test-massive-key" for request in requests
    )
    assert all("test-massive-key" not in str(request.url) for request in requests)
    assert [(item.ticker, item.action_type) for item in captured.items] == [("AAPL", "dividend")]


def test_massive_split_without_lifecycle_dates_is_retained_raw_but_not_promoted() -> None:
    provider = MassiveCorporateActionsProvider(
        SecretStr("test-key"),
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                content=(FIXTURES / "massive_splits.json").read_bytes()
                if request.url.path.endswith("/splits")
                else json.dumps(
                    {"status": "OK", "request_id": "request-empty", "results": []}
                ).encode(),
            )
        ),
        clock=lambda: NOW,
    )

    captured = provider.fetch(symbols=("NVDA",), start=date(2024, 5, 1), end=date(2024, 6, 30))

    assert captured.pages
    assert captured.items == ()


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


def test_massive_actions_preserve_exact_source_for_network_failures() -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    provider = MassiveCorporateActionsProvider(
        SecretStr("test-key"),
        transport=httpx.MockTransport(fail),
        clock=lambda: NOW,
    )

    with pytest.raises(EvidenceProviderError) as captured:
        provider.fetch(symbols=("NVDA",), start=date(2024, 5, 1), end=date(2024, 6, 30))

    assert captured.value.code == "evidence_provider_unavailable"
    assert captured.value.provider == "massive_corporate_actions"
    assert captured.value.dataset == "us_equity_corporate_actions"


def test_massive_global_query_ignores_events_outside_requested_universe() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        payload = {"status": "OK", "results": [], "next_url": None}
        if request.url.path.endswith("/splits"):
            payload = json.loads((FIXTURES / "massive_splits.json").read_text())
        return httpx.Response(200, json=payload)

    provider = MassiveCorporateActionsProvider(
        SecretStr("test-key"), transport=httpx.MockTransport(handler), clock=lambda: NOW
    )
    captured = provider.fetch(
        symbols=("AAPL", "MSFT"), start=date(2024, 5, 1), end=date(2024, 6, 30)
    )

    assert captured.pages
    assert captured.items == ()

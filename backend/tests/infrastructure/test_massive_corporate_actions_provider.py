from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from us_stock_quant.domain.market_evidence import EvidenceRequest
from us_stock_quant.infrastructure.alpaca_sip_provider import EvidenceProviderError
from us_stock_quant.infrastructure.massive_corporate_actions_provider import (
    MassiveCorporateActionsProvider,
    parse_massive_corporate_action_pages,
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
        requests_per_minute=None,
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
        SecretStr("test-massive-key"),
        transport=httpx.MockTransport(handler),
        clock=lambda: NOW,
        requests_per_minute=None,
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
    assert (
        parse_massive_corporate_action_pages(
            captured.request,
            tuple(page.content for page in captured.pages),
            captured.received_at,
        )
        == captured.items
    )


def test_massive_raw_page_reparser_rejects_an_unscoped_event() -> None:
    payload = json.loads((FIXTURES / "massive_dividends.json").read_text())
    payload["results"][0]["ticker"] = "MSFT"

    with pytest.raises(ValueError, match="scope"):
        parse_massive_corporate_action_pages(
            EvidenceRequest.corporate_actions(
                "massive_corporate_actions",
                ("AAPL",),
                date(2024, 5, 1),
                date(2024, 6, 30),
            ),
            (json.dumps(payload).encode(),),
            NOW,
        )


def test_massive_dividend_accepts_official_optional_declaration_date() -> None:
    dividend = {
        "id": "massive-acn-2022-01-12",
        "ticker": "ACN",
        "ex_dividend_date": "2022-01-12",
        "record_date": "2022-01-13",
        "pay_date": "2022-02-15",
        "cash_amount": 0.97,
        "currency": "USD",
        "distribution_type": "recurring",
        "frequency": 4,
        "historical_adjustment_factor": 0.99,
        "split_adjusted_cash_amount": 0.97,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": "OK",
                "request_id": "optional-declaration-date",
                "results": [dividend] if request.url.path.endswith("/dividends") else [],
            },
        )

    captured = MassiveCorporateActionsProvider(
        SecretStr("test-key"),
        transport=httpx.MockTransport(handler),
        clock=lambda: NOW,
        requests_per_minute=None,
    ).fetch(symbols=("ACN",), start=date(2022, 1, 1), end=date(2022, 1, 31))

    assert len(captured.items) == 1
    assert captured.items[0].declaration_date is None
    assert captured.items[0].cash == Decimal("0.97")
    assert captured.items[0].currency == "USD"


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
        requests_per_minute=None,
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
            requests_per_minute=None,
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
        requests_per_minute=None,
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
        SecretStr("test-key"),
        transport=httpx.MockTransport(handler),
        clock=lambda: NOW,
        requests_per_minute=None,
    )
    captured = provider.fetch(
        symbols=("AAPL", "MSFT"), start=date(2024, 5, 1), end=date(2024, 6, 30)
    )

    assert captured.pages
    assert captured.items == ()


def test_massive_actions_batch_large_universe_without_oversized_query() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"status": "OK", "results": []})

    symbols = tuple(f"S{index:03d}" for index in range(201))
    captured = MassiveCorporateActionsProvider(
        SecretStr("test-key"),
        transport=httpx.MockTransport(handler),
        clock=lambda: NOW,
        requests_per_minute=None,
    ).fetch(symbols=symbols, start=date(2024, 5, 1), end=date(2024, 6, 30))

    assert len(requests) == 6
    assert len(captured.pages) == 6
    assert captured.items == ()
    for kind in ("splits", "dividends"):
        kind_requests = [request for request in requests if request.url.path.endswith(kind)]
        batches = [request.url.params["ticker.any_of"].split(",") for request in kind_requests]
        assert [len(batch) for batch in batches] == [100, 100, 1]
        assert sorted(symbol for batch in batches for symbol in batch) == sorted(symbols)


def test_massive_actions_paces_every_http_request() -> None:
    elapsed = [0.0]
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        elapsed[0] += seconds

    provider = MassiveCorporateActionsProvider(
        SecretStr("test-key"),
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(200, json={"status": "OK", "results": []})
        ),
        clock=lambda: NOW,
        requests_per_minute=5,
        monotonic=lambda: elapsed[0],
        sleeper=sleep,
    )

    provider.fetch(symbols=("AAPL",), start=date(2024, 5, 1), end=date(2024, 6, 30))

    assert sleeps == [pytest.approx(12.0)]


def test_massive_actions_preserve_distinct_cursor_urls_across_three_pages() -> None:
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        if request.url.path.endswith("/dividends"):
            return httpx.Response(200, json={"status": "OK", "results": []})
        cursor = request.url.params.get("cursor")
        next_url = {
            None: "https://api.massive.com/stocks/v1/splits?cursor=page-2",
            "page-2": "https://api.massive.com/stocks/v1/splits?cursor=page-3",
            "page-3": None,
        }[cursor]
        return httpx.Response(
            200,
            json={"status": "OK", "results": [], "next_url": next_url},
        )

    captured = MassiveCorporateActionsProvider(
        SecretStr("test-key"),
        transport=httpx.MockTransport(handler),
        clock=lambda: NOW,
        requests_per_minute=None,
    ).fetch(symbols=("AAPL",), start=date(2024, 5, 1), end=date(2024, 6, 30))

    assert len(captured.pages) == 4
    assert "cursor=page-2" in requests[1]
    assert "cursor=page-3" in requests[2]

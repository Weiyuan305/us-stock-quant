from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from us_stock_quant.infrastructure.massive_history_provider import MassiveHistoryProvider
from us_stock_quant.infrastructure.provider_errors import ProviderError

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def _fixture() -> dict[str, object]:
    return json.loads((FIXTURES / "massive_intc_daily.json").read_text())


def test_massive_maps_adjusted_daily_bars_and_uses_header_key() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.headers["authorization"] == "Bearer test-key"
        assert "test-key" not in str(request.url)
        assert request.url.params["adjusted"] == "true"
        assert request.url.params["sort"] == "asc"
        assert request.url.params["limit"] == "50000"
        return httpx.Response(200, json=_fixture(), request=request)

    provider = MassiveHistoryProvider(SecretStr("test-key"), transport=httpx.MockTransport(handler))

    frame = provider.prices(["intc"], date(2026, 8, 1), date(2026, 8, 14))

    assert requests[0].url.path == "/v2/aggs/ticker/INTC/range/1/day/2026-08-01/2026-08-14"
    assert frame["ticker"].unique().tolist() == ["INTC"]
    assert frame["session"].tolist() == [date(2026, 8, 12), date(2026, 8, 13)]
    assert frame["adjusted_close"].tolist() == [22.5, 23.0]
    assert frame["adjustment_factor"].tolist() == [1.0, 1.0]
    assert "test-key" not in repr(provider)


def test_massive_follows_only_same_origin_next_url() -> None:
    requested: list[str] = []
    first = _fixture()
    first["results"] = list(first["results"])[:1]  # type: ignore[arg-type]
    first["next_url"] = "https://api.massive.com/v2/aggs/ticker/INTC/range/1/day/a/b?cursor=next"
    second = _fixture()
    second["results"] = list(second["results"])[1:]  # type: ignore[arg-type]

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        assert request.headers["authorization"] == "Bearer test-key"
        return httpx.Response(200, json=first if len(requested) == 1 else second, request=request)

    frame = MassiveHistoryProvider(
        SecretStr("test-key"), transport=httpx.MockTransport(handler)
    ).prices(["INTC"], date(2026, 8, 1), date(2026, 8, 14))

    assert len(requested) == 2
    assert frame["session"].tolist() == [date(2026, 8, 12), date(2026, 8, 13)]


def test_massive_rejects_cross_host_next_url_without_sending_key() -> None:
    requests: list[httpx.Request] = []
    payload = _fixture()
    payload["next_url"] = "https://evil.invalid/page"

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=payload, request=request)

    provider = MassiveHistoryProvider(SecretStr("test-key"), transport=httpx.MockTransport(handler))

    with pytest.raises(ProviderError) as captured:
        provider.prices(["INTC"], date(2026, 8, 1), date(2026, 8, 14))

    assert captured.value.category == "schema_changed"
    assert len(requests) == 1
    assert all("evil.invalid" not in str(request.url) for request in requests)
    assert "test-key" not in str(captured.value)


@pytest.mark.parametrize(
    ("status", "category", "retryable"),
    [
        (401, "authentication", False),
        (403, "license", False),
        (429, "rate_limited", True),
        (503, "unavailable", True),
    ],
)
def test_massive_maps_http_errors_safely(status: int, category: str, retryable: bool) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, text="api_key=must-not-survive", request=request)

    provider = MassiveHistoryProvider(SecretStr("test-key"), transport=httpx.MockTransport(handler))

    with pytest.raises(ProviderError) as captured:
        provider.prices(["INTC"], date(2026, 8, 1), date(2026, 8, 14))

    assert captured.value.category == category
    assert captured.value.retryable is retryable
    assert "must-not-survive" not in str(captured.value)


@pytest.mark.parametrize(
    "payload",
    [
        {"status": "OK", "results": "not-a-list"},
        {"status": "OK", "results": [{"o": 1, "h": 2, "l": 0, "c": 1, "v": 1, "t": 0}]},
        {
            "status": "OK",
            "results": [{"o": 2, "h": 1, "l": 0.5, "c": 1, "v": 1, "t": 1786507200000}],
        },
    ],
)
def test_massive_rejects_hostile_schema(payload: object) -> None:
    provider = MassiveHistoryProvider(
        SecretStr("test-key"),
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json=payload, request=request)
        ),
    )

    with pytest.raises(ProviderError) as captured:
        provider.prices(["INTC"], date(2026, 8, 1), date(2026, 8, 14))

    assert captured.value.category == "schema_changed"
    assert str(captured.value) == "Massive history response schema changed"


def test_massive_rejects_rows_outside_requested_dates() -> None:
    provider = MassiveHistoryProvider(
        SecretStr("test-key"),
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json=_fixture(), request=request)
        ),
    )

    with pytest.raises(ProviderError) as captured:
        provider.prices(["INTC"], date(2026, 8, 13), date(2026, 8, 14))

    assert captured.value.category == "schema_changed"

from datetime import UTC, datetime

import httpx
import pytest
from pydantic import SecretStr

from us_stock_quant.infrastructure.massive_eod_provider import MassiveEodProvider
from us_stock_quant.infrastructure.provider_errors import ProviderError

NOW = datetime(2026, 8, 8, 12, 0, tzinfo=UTC)
FRIDAY_OPEN_MS = int(datetime(2026, 8, 7, 4, 0, tzinfo=UTC).timestamp() * 1000)


def test_massive_fetches_latest_completed_session_once_for_all_symbols() -> None:
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        assert request.headers["authorization"] == "Bearer test-key"
        assert "test-key" not in str(request.url)
        assert request.url.params["adjusted"] == "true"
        return httpx.Response(
            200,
            json={
                "status": "OK",
                "results": [
                    {"T": "AAPL", "c": 220.0, "t": FRIDAY_OPEN_MS},
                    {"T": "MSFT", "c": 450.0, "t": FRIDAY_OPEN_MS},
                    {"T": "TSLA", "c": 300.0, "t": FRIDAY_OPEN_MS},
                ],
            },
            request=request,
        )

    provider = MassiveEodProvider(
        SecretStr("test-key"),
        transport=httpx.MockTransport(handler),
        clock=lambda: NOW,
    )

    closes = provider.latest_closes(["AAPL", "MSFT", "AAPL"])

    assert closes == {"AAPL": 220.0, "MSFT": 450.0}
    assert requests == ["/v2/aggs/grouped/locale/us/market/stocks/2026-08-07"]
    assert provider.last_session.isoformat() == "2026-08-07"
    assert "test-key" not in repr(provider)


def test_massive_returns_partial_results_for_cascade_to_fill() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": "OK",
                "results": [{"T": "AAPL", "c": 220.0, "t": FRIDAY_OPEN_MS}],
            },
            request=request,
        )

    provider = MassiveEodProvider(
        SecretStr("test-key"),
        transport=httpx.MockTransport(handler),
        clock=lambda: NOW,
    )

    assert provider.latest_closes(["AAPL", "MSFT"]) == {"AAPL": 220.0}


@pytest.mark.parametrize(
    ("status", "category", "retryable"),
    [
        (401, "authentication", False),
        (403, "license", False),
        (429, "rate_limited", True),
        (503, "unavailable", True),
    ],
)
def test_massive_maps_http_failures_without_response_or_key_leakage(
    status: int,
    category: str,
    retryable: bool,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, text="api_key=must-not-survive", request=request)

    provider = MassiveEodProvider(
        SecretStr("test-key"), transport=httpx.MockTransport(handler), clock=lambda: NOW
    )

    with pytest.raises(ProviderError) as captured:
        provider.latest_closes(["AAPL"])

    assert captured.value.category == category
    assert captured.value.retryable is retryable
    assert "must-not-survive" not in str(captured.value)
    assert "test-key" not in repr(captured.value)


@pytest.mark.parametrize(
    "payload",
    [
        {"status": "OK", "results": "not-a-list"},
        {
            "status": "OK",
            "results": [{"T": "AAPL", "c": -1, "t": FRIDAY_OPEN_MS}],
        },
        {
            "status": "OK",
            "results": [
                {
                    "T": "AAPL",
                    "c": 220,
                    "t": int(datetime(2026, 8, 6, 4, tzinfo=UTC).timestamp() * 1000),
                }
            ],
        },
        {
            "status": "OK",
            "results": [
                {"T": "AAPL", "c": 220, "t": FRIDAY_OPEN_MS},
                {"T": "AAPL", "c": 221, "t": FRIDAY_OPEN_MS},
            ],
        },
    ],
)
def test_massive_rejects_ambiguous_or_hostile_payload(payload: object) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload, request=request)

    provider = MassiveEodProvider(
        SecretStr("test-key"), transport=httpx.MockTransport(handler), clock=lambda: NOW
    )

    with pytest.raises(ProviderError) as captured:
        provider.latest_closes(["AAPL"])

    assert captured.value.category == "schema_changed"
    assert str(captured.value) == "Massive EOD response schema changed"

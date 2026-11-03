from datetime import UTC, date, datetime

import httpx
import pytest
from pydantic import SecretStr

from us_stock_quant.domain.market_evidence import EvidenceRequest
from us_stock_quant.infrastructure.alpaca_sip_provider import EvidenceProviderError
from us_stock_quant.infrastructure.massive_evidence_provider import (
    MassiveBarsEvidenceProvider,
)

START = date(2026, 8, 20)
END = date(2026, 8, 21)
NOW = datetime(2026, 8, 22, 12, tzinfo=UTC)
TEST_TOKEN = "TEST_PLACEHOLDER_MASSIVE"


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, "evidence_authentication_failed"),
        (403, "evidence_entitlement_unavailable"),
    ],
)
def test_massive_bars_distinguish_authentication_from_entitlement(
    status: int,
    code: str,
) -> None:
    provider = MassiveBarsEvidenceProvider(
        SecretStr(TEST_TOKEN),
        transport=httpx.MockTransport(lambda _request: httpx.Response(status)),
        clock=lambda: NOW,
    )

    with pytest.raises(EvidenceProviderError) as captured:
        provider.fetch(EvidenceRequest.massive_daily_bars(("AAPL",), START, END))

    assert captured.value.code == code
    assert captured.value.provider == "massive_bars"


def test_massive_request_is_raw_and_content_addressed() -> None:
    request = EvidenceRequest.massive_daily_bars(
        symbols=("MSFT", "AAPL", "AAPL"),
        start=START,
        end=END,
    )

    assert request.provider == "massive_bars"
    assert request.adjustment == "raw"
    assert request.symbols == ("AAPL", "MSFT")
    assert len(request.checksum) == 64


@pytest.mark.parametrize("response_status", ["OK", "DELAYED"])
def test_provider_captures_raw_pages_without_putting_credentials_in_urls(
    response_status: str,
) -> None:
    timestamp = int(datetime(2026, 8, 20, 20, tzinfo=UTC).timestamp() * 1000)
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        ticker = request.url.path.split("/")[4]
        assert request.headers["Authorization"] == f"Bearer {TEST_TOKEN}"
        assert request.url.params["adjusted"] == "false"
        assert request.url.params["sort"] == "asc"
        assert request.url.params["limit"] == "50000"
        assert TEST_TOKEN not in str(request.url)
        return httpx.Response(
            200,
            json={
                "ticker": ticker,
                "queryCount": 1,
                "resultsCount": 1,
                "adjusted": False,
                "results": [
                    {
                        "o": 100.0,
                        "h": 102.0,
                        "l": 99.0,
                        "c": 101.0,
                        "v": 1_000_000,
                        "n": 10_000,
                        "vw": 100.5,
                        "t": timestamp,
                    }
                ],
                "status": response_status,
                "request_id": f"request-{ticker}",
                "count": 1,
            },
        )

    provider = MassiveBarsEvidenceProvider(
        SecretStr(TEST_TOKEN),
        transport=httpx.MockTransport(handler),
        clock=lambda: NOW,
        requests_per_minute=None,
    )
    request = EvidenceRequest.massive_daily_bars(("AAPL", "MSFT"), START, END)

    captured = provider.fetch(request)

    assert captured.request == request
    assert captured.parser_version == "massive-raw-bars-v1"
    assert [row.ticker for row in captured.rows] == ["AAPL", "MSFT"]
    assert len(captured.pages) == 2
    assert len(calls) == 2
    assert TEST_TOKEN not in repr(provider)


def test_provider_paces_multi_symbol_requests_for_the_free_plan() -> None:
    timestamp = int(datetime(2026, 8, 20, 20, tzinfo=UTC).timestamp() * 1000)
    elapsed = [0.0]
    waits: list[float] = []

    def sleeper(seconds: float) -> None:
        waits.append(seconds)
        elapsed[0] += seconds

    def handler(request: httpx.Request) -> httpx.Response:
        ticker = request.url.path.split("/")[4]
        return httpx.Response(
            200,
            json={
                "ticker": ticker,
                "queryCount": 1,
                "resultsCount": 1,
                "adjusted": False,
                "results": [
                    {
                        "o": 100.0,
                        "h": 102.0,
                        "l": 99.0,
                        "c": 101.0,
                        "v": 1_000_000,
                        "n": 10_000,
                        "vw": 100.5,
                        "t": timestamp,
                    }
                ],
                "status": "OK",
            },
        )

    provider = MassiveBarsEvidenceProvider(
        SecretStr(TEST_TOKEN),
        transport=httpx.MockTransport(handler),
        clock=lambda: NOW,
        monotonic=lambda: elapsed[0],
        sleeper=sleeper,
    )

    provider.fetch(EvidenceRequest.massive_daily_bars(("AAPL", "MSFT"), START, END))

    assert waits == [12.0]


def test_provider_reports_each_completed_symbol_in_request_order() -> None:
    timestamp = int(datetime(2026, 8, 20, 20, tzinfo=UTC).timestamp() * 1000)
    completed: list[tuple[int, int]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        ticker = request.url.path.split("/")[4]
        return httpx.Response(
            200,
            json={
                "ticker": ticker,
                "queryCount": 1,
                "resultsCount": 1,
                "adjusted": False,
                "results": [
                    {
                        "o": 100.0,
                        "h": 102.0,
                        "l": 99.0,
                        "c": 101.0,
                        "v": 1_000_000,
                        "n": 10_000,
                        "vw": 100.5,
                        "t": timestamp,
                    }
                ],
                "status": "OK",
            },
        )

    provider = MassiveBarsEvidenceProvider(
        SecretStr(TEST_TOKEN),
        transport=httpx.MockTransport(handler),
        clock=lambda: NOW,
        requests_per_minute=None,
    )

    provider.fetch(
        EvidenceRequest.massive_daily_bars(("AAPL", "MSFT", "NVDA"), START, END),
        progress=lambda done, total: completed.append((done, total)),
    )

    assert completed == [(1, 3), (2, 3), (3, 3)]


def test_provider_normalizes_official_index_bars_without_inventing_trade_activity() -> None:
    timestamp = int(datetime(2026, 8, 20, 20, tzinfo=UTC).timestamp() * 1000)

    def handler(request: httpx.Request) -> httpx.Response:
        assert "I:VIX" in request.url.path
        return httpx.Response(
            200,
            json={
                "ticker": "I:VIX",
                "queryCount": 1,
                "resultsCount": 1,
                "results": [{"o": 15.0, "h": 16.0, "l": 14.0, "c": 15.5, "t": timestamp}],
                "status": "OK",
                "request_id": "request-vix",
                "count": 1,
            },
        )

    captured = MassiveBarsEvidenceProvider(
        SecretStr(TEST_TOKEN),
        transport=httpx.MockTransport(handler),
        clock=lambda: NOW,
    ).fetch(EvidenceRequest.massive_daily_bars(("I:VIX",), START, END))

    assert captured.rows[0].ticker == "I:VIX"
    assert captured.rows[0].volume == 0.0
    assert captured.rows[0].trade_count == 0
    assert captured.rows[0].vwap == 15.5


def test_provider_rejects_cross_origin_or_credential_pagination_url() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "ticker": "AAPL",
                "queryCount": 0,
                "resultsCount": 0,
                "adjusted": False,
                "results": [],
                "status": "OK",
                "request_id": "request-aapl",
                "count": 0,
                "next_url": "https://evil.example/path?api_key=TEST_PLACEHOLDER",
            },
        )

    provider = MassiveBarsEvidenceProvider(
        SecretStr(TEST_TOKEN),
        transport=httpx.MockTransport(handler),
        clock=lambda: NOW,
    )

    with pytest.raises(EvidenceProviderError) as captured:
        provider.fetch(EvidenceRequest.massive_daily_bars(("AAPL",), START, END))
    assert captured.value.code == "evidence_invalid_response"
    assert captured.value.retryable is False
    assert captured.value.provider == "massive_bars"
    assert captured.value.dataset == "us_equity_daily_bars"


def test_provider_preserves_exact_source_for_network_failures() -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    provider = MassiveBarsEvidenceProvider(
        SecretStr(TEST_TOKEN),
        transport=httpx.MockTransport(fail),
        clock=lambda: NOW,
    )

    with pytest.raises(EvidenceProviderError) as captured:
        provider.fetch(EvidenceRequest.massive_daily_bars(("AAPL",), START, END))

    assert captured.value.code == "evidence_provider_unavailable"
    assert captured.value.provider == "massive_bars"
    assert captured.value.dataset == "us_equity_daily_bars"


def test_massive_bars_preserve_distinct_cursor_urls_across_three_pages() -> None:
    sessions = (
        datetime(2026, 8, 20, 20, tzinfo=UTC),
        datetime(2026, 8, 21, 20, tzinfo=UTC),
    )
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        cursor = request.url.params.get("cursor")
        index = {None: 0, "page-2": 1, "page-3": 2}[cursor]
        next_url = (
            None
            if index == 2
            else f"https://api.massive.com/v2/aggs/ticker/AAPL/range/1/day/"
            f"{START.isoformat()}/{END.isoformat()}?cursor=page-{index + 2}"
        )
        return httpx.Response(
            200,
            json={
                "ticker": "AAPL",
                "adjusted": False,
                "status": "OK",
                "results": (
                    []
                    if index == 0
                    else [
                        {
                            "o": 100.0,
                            "h": 102.0,
                            "l": 99.0,
                            "c": 101.0,
                            "v": 1_000_000,
                            "n": 10_000,
                            "vw": 100.5,
                            "t": int(sessions[index - 1].timestamp() * 1000),
                        }
                    ]
                ),
                "next_url": next_url,
            },
        )

    captured = MassiveBarsEvidenceProvider(
        SecretStr(TEST_TOKEN),
        transport=httpx.MockTransport(handler),
        clock=lambda: NOW,
        requests_per_minute=None,
    ).fetch(EvidenceRequest.massive_daily_bars(("AAPL",), START, END))

    assert len(captured.pages) == 3
    assert len(captured.rows) == 2
    assert "cursor=page-2" in requests[1]
    assert "cursor=page-3" in requests[2]

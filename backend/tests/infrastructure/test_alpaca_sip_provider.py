from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.market_evidence import EvidenceRequest
from us_stock_quant.infrastructure.alpaca_sip_provider import (
    AlpacaSipEvidenceProvider,
    EvidenceProviderError,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "evidence"
NOW = datetime(2024, 1, 6, 12, tzinfo=UTC)
REQUEST = EvidenceRequest.sip_daily_bars(("AAPL",), date(2024, 1, 2), date(2024, 1, 3))


def _fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def test_fetch_uses_exact_sip_raw_daily_contract_and_preserves_pages() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        page = (
            "alpaca_sip_bars_page_2.json"
            if request.url.params.get("page_token")
            else "alpaca_sip_bars_page_1.json"
        )
        return httpx.Response(200, content=_fixture(page))

    provider = AlpacaSipEvidenceProvider(
        SecretStr("key"),
        SecretStr("secret"),
        transport=httpx.MockTransport(handler),
        clock=lambda: NOW,
    )

    captured = provider.fetch(REQUEST)

    assert len(requests) == 2
    first = requests[0]
    assert first.url.scheme == "https"
    assert first.url.host == "data.alpaca.markets"
    assert first.url.path == "/v2/stocks/bars"
    assert first.url.params["symbols"] == "AAPL"
    assert first.url.params["timeframe"] == "1Day"
    assert first.url.params["feed"] == "sip"
    assert first.url.params["adjustment"] == "raw"
    assert first.url.params["start"] == "2024-01-02T00:00:00Z"
    assert first.url.params["end"] == "2024-01-03T21:00:00Z"
    assert first.headers["APCA-API-KEY-ID"] == "key"
    assert first.headers["APCA-API-SECRET-KEY"] == "secret"
    assert requests[1].url.params["page_token"] == "page-2"
    assert tuple(page.content for page in captured.pages) == (
        _fixture("alpaca_sip_bars_page_1.json"),
        _fixture("alpaca_sip_bars_page_2.json"),
    )
    assert tuple((row.session, row.ticker, row.vwap) for row in captured.rows) == (
        (date(2024, 1, 2), "AAPL", 186.5),
        (date(2024, 1, 3), "AAPL", 187.5),
    )
    calendar = TradingCalendar()
    assert tuple(row.available_at for row in captured.rows) == (
        calendar.session_close(date(2024, 1, 2)),
        calendar.session_close(date(2024, 1, 3)),
    )
    assert captured.received_at == NOW


def test_fetch_uses_the_official_all_adjusted_contract_when_requested() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "bars": {
                    "AAPL": [
                        {
                            "o": 90,
                            "h": 91,
                            "l": 89,
                            "c": 90,
                            "v": 2_000,
                            "n": 100,
                            "vw": 90,
                            "t": "2024-01-02T05:00:00Z",
                        }
                    ]
                },
                "next_page_token": None,
            },
        )

    request = EvidenceRequest.sip_daily_bars(
        ("AAPL",),
        date(2024, 1, 2),
        date(2024, 1, 2),
        adjustment="all",
    )
    captured = AlpacaSipEvidenceProvider(
        SecretStr("key"),
        SecretStr("secret"),
        transport=httpx.MockTransport(handler),
        clock=lambda: NOW,
    ).fetch(request)

    assert requests[0].url.params["adjustment"] == "all"
    assert captured.request == request


def test_fetch_translates_class_share_symbol_at_provider_boundary() -> None:
    request = EvidenceRequest.sip_daily_bars(
        ("BF-B",),
        date(2024, 1, 2),
        date(2024, 1, 2),
    )

    def handler(http_request: httpx.Request) -> httpx.Response:
        assert http_request.url.params["symbols"] == "BF.B"
        return httpx.Response(
            200,
            json={
                "bars": {
                    "BF.B": [
                        {
                            "o": 57,
                            "h": 58,
                            "l": 56,
                            "c": 57.5,
                            "v": 1000,
                            "n": 100,
                            "vw": 57.25,
                            "t": "2024-01-02T05:00:00Z",
                        }
                    ]
                },
                "next_page_token": None,
            },
        )

    captured = AlpacaSipEvidenceProvider(
        SecretStr("key"),
        SecretStr("secret"),
        transport=httpx.MockTransport(handler),
        clock=lambda: NOW,
    ).fetch(request)

    assert tuple(row.ticker for row in captured.rows) == ("BF-B",)


def test_fetch_batches_large_symbol_universe_without_silent_truncation() -> None:
    symbols = tuple(f"X{index:03d}" for index in range(101))
    request = EvidenceRequest.sip_daily_bars(
        symbols,
        date(2024, 1, 2),
        date(2024, 1, 2),
    )
    batches: list[tuple[str, ...]] = []

    def handler(http_request: httpx.Request) -> httpx.Response:
        batch = tuple(http_request.url.params["symbols"].split(","))
        batches.append(batch)
        symbol = batch[0]
        return httpx.Response(
            200,
            json={
                "bars": {
                    symbol: [
                        {
                            "o": 1,
                            "h": 2,
                            "l": 1,
                            "c": 1.5,
                            "v": 100,
                            "n": 10,
                            "vw": 1.5,
                            "t": "2024-01-02T05:00:00Z",
                        }
                    ]
                },
                "next_page_token": None,
            },
        )

    captured = AlpacaSipEvidenceProvider(
        SecretStr("key"),
        SecretStr("secret"),
        transport=httpx.MockTransport(handler),
        clock=lambda: NOW,
    ).fetch(request)

    assert tuple(len(batch) for batch in batches) == (100, 1)
    assert tuple(page.sequence for page in captured.pages) == (1, 2)
    assert {row.ticker for row in captured.rows} == {"X000", "X100"}


def test_fetch_keeps_valid_rows_when_one_requested_symbol_has_no_history() -> None:
    request = EvidenceRequest.sip_daily_bars(
        ("AAPL", "MISSING"),
        date(2024, 1, 2),
        date(2024, 1, 2),
    )
    provider = AlpacaSipEvidenceProvider(
        SecretStr("key"),
        SecretStr("secret"),
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                200,
                json={
                    "bars": {
                        "AAPL": [
                            {
                                "o": 185,
                                "h": 188,
                                "l": 184,
                                "c": 187,
                                "v": 1000,
                                "n": 100,
                                "vw": 186.5,
                                "t": "2024-01-02T05:00:00Z",
                            }
                        ]
                    },
                    "next_page_token": None,
                },
            )
        ),
        clock=lambda: NOW,
    )

    captured = provider.fetch(request)

    assert tuple(row.ticker for row in captured.rows) == ("AAPL",)


def test_fetch_skips_exact_zero_liquidity_terminal_sentinel() -> None:
    request = EvidenceRequest.sip_daily_bars(
        ("AAPL", "ATVI"),
        date(2023, 10, 13),
        date(2023, 10, 13),
    )
    provider = AlpacaSipEvidenceProvider(
        SecretStr("key"),
        SecretStr("secret"),
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                200,
                json={
                    "bars": {
                        "AAPL": [
                            {
                                "o": 178,
                                "h": 180,
                                "l": 177,
                                "c": 179,
                                "v": 1000,
                                "n": 100,
                                "vw": 178.5,
                                "t": "2023-10-13T04:00:00Z",
                            }
                        ],
                        "ATVI": [
                            {
                                "o": 94.42,
                                "h": 94.42,
                                "l": 94.42,
                                "c": 94.42,
                                "v": 0,
                                "n": 0,
                                "vw": 0,
                                "t": "2023-10-13T04:00:00Z",
                            }
                        ],
                    },
                    "next_page_token": None,
                },
            )
        ),
        clock=lambda: NOW,
    )

    captured = provider.fetch(request)

    assert tuple(row.ticker for row in captured.rows) == ("AAPL",)
    assert len(captured.pages) == 1


def test_probe_uses_a_completed_session_outside_the_free_sip_delay() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "bars": {
                    "SPY": [
                        {
                            "o": 470,
                            "h": 472,
                            "l": 469,
                            "c": 471,
                            "v": 1000,
                            "n": 100,
                            "vw": 470.5,
                            "t": "2024-01-05T05:00:00Z",
                        }
                    ]
                },
                "next_page_token": None,
            },
        )

    availability = AlpacaSipEvidenceProvider(
        SecretStr("key"),
        SecretStr("secret"),
        transport=httpx.MockTransport(handler),
        clock=lambda: NOW,
    ).probe()

    assert availability.state == "available"
    assert requests[0].url.params["end"] == "2024-01-05T21:00:00Z"


@pytest.mark.parametrize(
    ("status", "code", "retryable"),
    [
        (401, "evidence_authentication_failed", False),
        (403, "evidence_entitlement_unavailable", False),
        (429, "evidence_rate_limited", True),
        (503, "evidence_provider_unavailable", True),
    ],
)
def test_probe_maps_only_fixed_safe_errors(status: int, code: str, retryable: bool) -> None:
    provider = AlpacaSipEvidenceProvider(
        SecretStr("key"),
        SecretStr("secret"),
        transport=httpx.MockTransport(lambda _request: httpx.Response(status, text="secret")),
        clock=lambda: NOW,
    )

    availability = provider.probe()

    assert availability.state == "unavailable"
    assert availability.code == code
    assert availability.retryable is retryable
    assert "secret" not in repr(availability)


def test_fetch_classifies_recent_session_sip_embargo_as_retryable() -> None:
    observed = datetime(2024, 1, 5, 21, 10, tzinfo=UTC)
    request = EvidenceRequest.sip_daily_bars(
        ("SPY",),
        date(2024, 1, 5),
        date(2024, 1, 5),
    )
    provider = AlpacaSipEvidenceProvider(
        SecretStr("key"),
        SecretStr("secret"),
        transport=httpx.MockTransport(lambda _request: httpx.Response(403, text="secret")),
        clock=lambda: observed,
    )

    with pytest.raises(EvidenceProviderError) as captured:
        provider.fetch(request)

    assert captured.value.code == "evidence_rate_limited"
    assert captured.value.retryable is True
    assert captured.value.provider == "alpaca_sip"
    assert captured.value.dataset == "us_equity_daily_bars"
    assert "secret" not in str(captured.value)


@pytest.mark.parametrize(
    "payload",
    [
        {"bars": {"MSFT": []}, "next_page_token": None},
        {
            "bars": {
                "AAPL": [
                    {
                        "o": True,
                        "h": 2,
                        "l": 1,
                        "c": 1,
                        "v": 1,
                        "n": 1,
                        "vw": 1,
                        "t": "2024-01-02T05:00:00Z",
                    }
                ]
            },
            "next_page_token": None,
        },
        {
            "bars": {
                "AAPL": [
                    {"o": 1, "h": 2, "l": 1, "c": 1, "v": 1, "n": 1, "t": "2024-01-02T05:00:00Z"}
                ]
            },
            "next_page_token": None,
        },
        {
            "bars": {
                "AAPL": [
                    {
                        "o": 1,
                        "h": 2,
                        "l": 1,
                        "c": 1,
                        "v": 1,
                        "n": 1,
                        "vw": 1,
                        "t": "2024-01-04T05:00:00Z",
                    }
                ]
            },
            "next_page_token": None,
        },
    ],
)
def test_fetch_rejects_wrong_scope_or_schema(payload: dict[str, object]) -> None:
    provider = AlpacaSipEvidenceProvider(
        SecretStr("key"),
        SecretStr("secret"),
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, json=payload)),
        clock=lambda: NOW,
    )

    with pytest.raises(EvidenceProviderError) as captured:
        provider.fetch(REQUEST)

    assert captured.value.code == "evidence_invalid_response"
    assert captured.value.provider == "alpaca_sip"
    assert captured.value.dataset == "us_equity_daily_bars"
    assert "secret" not in str(captured.value)


def test_fetch_preserves_exact_source_for_network_failures() -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    provider = AlpacaSipEvidenceProvider(
        SecretStr("key"),
        SecretStr("secret"),
        transport=httpx.MockTransport(fail),
        clock=lambda: NOW,
    )

    with pytest.raises(EvidenceProviderError) as captured:
        provider.fetch(REQUEST)

    assert captured.value.code == "evidence_provider_unavailable"
    assert captured.value.provider == "alpaca_sip"
    assert captured.value.dataset == "us_equity_daily_bars"


def test_fetch_rejects_pagination_cycle_without_repeating_request() -> None:
    payload = json.loads(_fixture("alpaca_sip_bars_page_1.json"))
    provider = AlpacaSipEvidenceProvider(
        SecretStr("key"),
        SecretStr("secret"),
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, json=payload)),
        clock=lambda: NOW,
    )

    with pytest.raises(EvidenceProviderError) as captured:
        provider.fetch(REQUEST)

    assert captured.value.code == "evidence_invalid_response"


def test_fetch_rejects_redirect_and_oversized_response() -> None:
    redirect = AlpacaSipEvidenceProvider(
        SecretStr("key"),
        SecretStr("secret"),
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(302, headers={"Location": "https://evil.test"})
        ),
        clock=lambda: NOW,
    )
    oversized = AlpacaSipEvidenceProvider(
        SecretStr("key"),
        SecretStr("secret"),
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(200, content=b"x" * (16 * 1024 * 1024 + 1))
        ),
        clock=lambda: NOW,
    )

    for provider in (redirect, oversized):
        with pytest.raises(EvidenceProviderError) as captured:
            provider.fetch(REQUEST)
        assert captured.value.code == "evidence_invalid_response"

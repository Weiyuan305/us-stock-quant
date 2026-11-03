from datetime import UTC, date, datetime
from hashlib import sha256

import httpx
import pytest
from pydantic import SecretStr

from us_stock_quant.infrastructure.provider_errors import ProviderError
from us_stock_quant.infrastructure.twelve_data_history_provider import (
    TwelveDataHistoryProvider,
)

START = date(2026, 8, 26)
END = date(2026, 8, 27)
NOW = datetime(2026, 8, 28, 12, tzinfo=UTC)
RAW_RESPONSE = (
    b'{"meta":{"symbol":"INTC","interval":"1day","exchange_timezone":'
    b'"America/New_York"},"status":"ok","values":['
    b'{"datetime":"2026-08-26","open":"34.00","high":"35.00","low":"33.50",'
    b'"close":"34.50","volume":"1000"},'
    b'{"datetime":"2026-08-27","open":"34.50","high":"36.00","low":"34.25",'
    b'"close":"35.75","volume":"1200"}]}'
)


def test_daily_bars_requests_unadjusted_point_in_time_series() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/time_series"
        assert request.headers["authorization"] == "apikey test-key"
        assert dict(request.url.params) == {
            "symbol": "INTC",
            "interval": "1day",
            "start_date": "2026-08-26",
            # Twelve Data treats a date-only end_date as an exclusive midnight
            # boundary. Request the following calendar day while the parser
            # continues to enforce the caller's inclusive END boundary.
            "end_date": "2026-08-28",
            "adjust": "none",
            "order": "ASC",
            "outputsize": "5000",
            "format": "JSON",
        }
        return httpx.Response(200, content=RAW_RESPONSE, request=request)

    provider = TwelveDataHistoryProvider(
        SecretStr("test-key"),
        transport=httpx.MockTransport(handler),
        clock=lambda: NOW,
    )

    capture = provider.daily_bars("INTC", START, END, adjust="none")

    assert capture.frame.columns.tolist() == [
        "session",
        "ticker",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "available_at",
    ]
    assert capture.credit_cost == 1
    assert capture.raw_sha256 == sha256(RAW_RESPONSE).hexdigest()
    assert capture.frame["session"].tolist() == [START, END]
    assert capture.frame["available_at"].map(lambda item: item.tzinfo is not None).all()
    assert type(capture.available_at) is datetime
    assert "test-key" not in repr(provider)


def test_daily_bars_rejects_duplicate_sessions_and_provider_errors() -> None:
    duplicate = RAW_RESPONSE.replace(b"2026-08-27", b"2026-08-26")
    provider = TwelveDataHistoryProvider(
        SecretStr("test-key"),
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, content=duplicate, request=request)
        ),
        clock=lambda: NOW,
    )
    with pytest.raises(ProviderError) as schema:
        provider.daily_bars("INTC", START, END, adjust="none")
    assert schema.value.category == "schema_changed"
    assert schema.value.retryable is False

    throttled = TwelveDataHistoryProvider(
        SecretStr("test-key"),
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                429,
                headers={"Retry-After": "3600"},
                json={"code": 429, "message": "limit", "status": "error"},
                request=request,
            )
        ),
        clock=lambda: NOW,
    )
    with pytest.raises(ProviderError) as limited:
        throttled.daily_bars("INTC", START, END, adjust="none")
    assert limited.value.category == "rate_limited"
    assert limited.value.retry_after_seconds == 3600
    assert limited.value.consumed_requests == 1


def test_daily_credit_limit_retries_at_the_next_utc_day() -> None:
    provider = TwelveDataHistoryProvider(
        SecretStr("test-key"),
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                429,
                json={
                    "code": 429,
                    "message": "You have run out of API credits for the day.",
                    "status": "error",
                },
                request=request,
            )
        ),
        clock=lambda: NOW,
    )

    with pytest.raises(ProviderError) as captured:
        provider.daily_bars("INTC", START, END, adjust="none")

    assert captured.value.category == "rate_limited"
    assert captured.value.retry_after_seconds == 12 * 60 * 60


def test_daily_credit_retry_rounds_up_past_the_utc_boundary() -> None:
    observed = NOW.replace(microsecond=900_000)
    provider = TwelveDataHistoryProvider(
        SecretStr("test-key"),
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                429,
                json={
                    "code": 429,
                    "message": "You have run out of API credits for the day.",
                    "status": "error",
                },
                request=request,
            )
        ),
        clock=lambda: observed,
    )

    with pytest.raises(ProviderError) as captured:
        provider.daily_bars("INTC", START, END, adjust="none")

    assert captured.value.retry_after_seconds == 12 * 60 * 60

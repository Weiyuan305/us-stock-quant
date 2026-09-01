from datetime import UTC, datetime, timedelta

import httpx
import pytest
from pydantic import SecretStr

from us_stock_quant.domain.market_data import QuoteLatency
from us_stock_quant.infrastructure.provider_errors import ProviderError
from us_stock_quant.infrastructure.twelve_data_provider import CreditBudget, TwelveDataProvider

NOW = datetime(2026, 8, 7, 15, 0, tzinfo=UTC)


def test_credit_budget_allows_eight_per_minute_and_eight_hundred_per_day() -> None:
    budget = CreditBudget(per_minute=8, per_day=800)

    assert budget.reserve(8, NOW)
    assert not budget.reserve(1, NOW)
    assert budget.reserve(1, NOW + timedelta(minutes=1))


def test_credit_budget_resets_at_utc_midnight() -> None:
    budget = CreditBudget(per_minute=800, per_day=1)

    assert budget.reserve(1, datetime(2026, 8, 7, 23, 59, tzinfo=UTC))
    assert budget.reserve(1, datetime(2026, 8, 8, 0, 0, tzinfo=UTC))


def test_latest_quotes_preserve_source_and_market_time() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "apikey test-key"
        return httpx.Response(
            200,
            json={
                "AAPL": {
                    "symbol": "AAPL",
                    "close": "220",
                    "previous_close": "219",
                    "timestamp": "1786114800",
                    "is_market_open": True,
                },
                "MSFT": {
                    "symbol": "MSFT",
                    "close": "450",
                    "previous_close": "449",
                    "timestamp": "1786114800",
                    "is_market_open": True,
                },
            },
            request=request,
        )

    provider = TwelveDataProvider(
        SecretStr("test-key"),
        transport=httpx.MockTransport(handler),
        clock=lambda: NOW,
    )
    quotes = provider.latest_quotes(["AAPL", "MSFT"])

    assert [item.ticker for item in quotes] == ["AAPL", "MSFT"]
    assert all(item.provider == "twelve-data" for item in quotes)
    assert all(
        item.latency_state in {QuoteLatency.REALTIME, QuoteLatency.DELAYED} for item in quotes
    )


def test_local_budget_rejection_makes_no_request_and_is_not_an_empty_success() -> None:
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json={}, request=request)

    provider = TwelveDataProvider(
        SecretStr("test-key"),
        budget=CreditBudget(per_minute=0, per_day=0),
        transport=httpx.MockTransport(handler),
        clock=lambda: NOW,
    )

    with pytest.raises(ProviderError) as limited:
        provider.latest_quotes(["AAPL"])

    assert limited.value.category == "rate_limited"
    assert limited.value.retryable is True
    assert limited.value.consumed_requests == 0
    assert called is False

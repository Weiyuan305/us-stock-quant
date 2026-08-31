from datetime import UTC, datetime

import httpx
import pytest

from us_stock_quant.infrastructure.fred_rate_provider import FredRateProvider
from us_stock_quant.infrastructure.provider_errors import ProviderError


def test_fred_provider_reads_h15_ten_year_and_three_month_series() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        series = request.url.params["id"]
        return httpx.Response(
            200,
            content=(
                f"observation_date,{series}\n"
                f"2026-08-25,{4.2 if series == 'DGS10' else 3.9}\n"
                "2026-08-26,\n"
            ).encode(),
            headers={"content-type": "application/csv"},
        )

    frame = FredRateProvider(
        transport=httpx.MockTransport(handler),
        clock=lambda: datetime(2026, 8, 27, tzinfo=UTC),
    ).rates(2026)

    assert [(row.term, row.value) for row in frame.itertuples()] == [
        ("10Y", 4.2),
        ("3M", 3.9),
    ]
    assert set(frame["provider"]) == {"federal-reserve-fred"}
    assert {request.url.params["id"] for request in calls} == {"DGS10", "DGS3MO"}
    assert all(request.url.params["cosd"] == "2026-01-01" for request in calls)
    assert all(request.url.params["coed"] == "2026-12-31" for request in calls)


def test_fred_provider_rejects_an_observation_after_the_capture_time() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        series = request.url.params["id"]
        return httpx.Response(
            200,
            content=f"observation_date,{series}\n2026-08-28,4.0\n".encode(),
        )

    provider = FredRateProvider(
        transport=httpx.MockTransport(handler),
        clock=lambda: datetime(2026, 8, 27, 12, tzinfo=UTC),
    )

    with pytest.raises(ProviderError) as captured:
        provider.rates(2026)

    assert captured.value.category == "schema_changed"
    assert captured.value.retryable is False
    assert captured.value.provider == "federal_reserve_fred"
    assert captured.value.dataset == "daily_rates"

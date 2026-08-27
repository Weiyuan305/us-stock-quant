from datetime import UTC, date, datetime

import httpx
import pytest

from us_stock_quant.domain.market_evidence import EvidenceRequest
from us_stock_quant.infrastructure.alpaca_sip_provider import EvidenceProviderError
from us_stock_quant.infrastructure.cboe_index_provider import CboeVixEvidenceProvider


def test_cboe_request_is_fixed_to_official_vix_history() -> None:
    request = EvidenceRequest.cboe_vix_daily_bars(
        date(2026, 8, 24),
        date(2026, 8, 26),
    )

    assert request.provider == "cboe_indices"
    assert request.symbols == ("I:VIX",)
    assert request.feed == "cboe_official_history"
    assert request.adjustment == "raw"


def test_cboe_provider_captures_exact_csv_and_normalizes_index_rows() -> None:
    raw = (
        b"DATE,OPEN,HIGH,LOW,CLOSE\n"
        b"08/24/2026,14.000000,15.000000,13.500000,14.500000\n"
        b"08/25/2026,14.500000,16.000000,14.000000,15.500000\n"
        b"08/26/2026,15.500000,15.750000,14.750000,15.000000\n"
    )
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, content=raw, headers={"content-type": "text/csv"})

    captured = CboeVixEvidenceProvider(
        transport=httpx.MockTransport(handler),
        clock=lambda: datetime(2026, 8, 27, 12, tzinfo=UTC),
    ).fetch(EvidenceRequest.cboe_vix_daily_bars(date(2026, 8, 24), date(2026, 8, 26)))

    assert len(requests) == 1
    assert requests[0].url.host == "cdn.cboe.com"
    assert captured.pages[0].content == raw
    assert [row.session for row in captured.rows] == [
        date(2026, 8, 24),
        date(2026, 8, 25),
        date(2026, 8, 26),
    ]
    assert {row.ticker for row in captured.rows} == {"I:VIX"}
    assert all(row.volume == 0 and row.trade_count == 0 for row in captured.rows)
    assert {row.available_at for row in captured.rows} == {datetime(2026, 8, 27, 12, tzinfo=UTC)}
    assert captured.rows[-1].close == 15.0


def test_cboe_provider_preserves_exact_source_for_network_failures() -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    provider = CboeVixEvidenceProvider(
        transport=httpx.MockTransport(fail),
        clock=lambda: datetime(2026, 8, 27, 12, tzinfo=UTC),
    )

    with pytest.raises(EvidenceProviderError) as captured:
        provider.fetch(EvidenceRequest.cboe_vix_daily_bars(date(2026, 8, 24), date(2026, 8, 26)))

    assert captured.value.code == "evidence_provider_unavailable"
    assert captured.value.provider == "cboe_indices"
    assert captured.value.dataset == "us_index_daily_bars"

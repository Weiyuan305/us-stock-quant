import httpx
import pytest

from us_stock_quant.infrastructure.nasdaq_provider import NasdaqUniverseProvider
from us_stock_quant.infrastructure.provider_errors import ProviderError

NASDAQ = """Symbol|Security Name|Market Category|Test Issue|Financial Status
AAPL|Apple Inc.|Q|N|N
TEST|Test Security|Q|Y|N
File Creation Time: 0807202603:00||||
"""
OTHER = """ACT Symbol|Security Name|Exchange|Test Issue
IBM|IBM Common Stock|N|N
BRK.B|Berkshire Hathaway|N|N
File Creation Time: 0807202603:00|||
"""


def test_nasdaq_mapping_combines_nasdaq_and_other_listings() -> None:
    frame = NasdaqUniverseProvider.map_files(NASDAQ, OTHER)
    indexed = frame.set_index("ticker")

    assert indexed.loc["AAPL", "active"]
    assert not indexed.loc["TEST", "active"]
    assert indexed.loc["IBM", "exchange"] == "NYSE"
    assert indexed.loc["BRK-B", "name"] == "Berkshire Hathaway"
    assert frame.attrs["source_timestamps"] == ["0807202603:00", "0807202603:00"]


def test_nasdaq_maps_rate_limit_without_leaking_body() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, text="provider internal details", request=request)

    provider = NasdaqUniverseProvider(transport=httpx.MockTransport(handler))

    with pytest.raises(ProviderError) as captured:
        provider.current()
    assert captured.value.category == "rate_limited"
    assert captured.value.status_code == 429
    assert captured.value.provider == "nasdaq_trader"
    assert captured.value.dataset == "us_equity_listings"
    assert "internal details" not in str(captured.value)

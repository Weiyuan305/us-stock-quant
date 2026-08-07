import asyncio
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from us_stock_quant.infrastructure.alpaca_provider import AlpacaQuoteProvider
from us_stock_quant.infrastructure.sec_provider import SecFundamentalProvider
from us_stock_quant.infrastructure.settings import ProviderSettings
from us_stock_quant.infrastructure.treasury_provider import TreasuryRateProvider
from us_stock_quant.infrastructure.twelve_data_provider import TwelveDataProvider


def _live_settings() -> ProviderSettings:
    if os.environ.get("NORTHSTAR_LIVE_SMOKE") != "1":
        pytest.skip("set NORTHSTAR_LIVE_SMOKE=1 to call official providers")
    root = Path(__file__).resolve().parents[3]
    settings = ProviderSettings.load(root)
    status = settings.configuration_status()
    if not all(status[name] for name in ("alpaca", "twelve_data", "sec")):
        pytest.skip("Alpaca, Twelve Data, and SEC configuration are all required")
    return settings


@pytest.mark.integration
def test_official_providers_return_one_approved_record() -> None:
    settings = _live_settings()
    assert settings.alpaca_api_key is not None
    assert settings.alpaca_secret_key is not None
    assert settings.twelve_data_api_key is not None
    assert settings.sec_user_agent is not None

    async def first_alpaca_quote() -> str:
        provider = AlpacaQuoteProvider(settings.alpaca_api_key, settings.alpaca_secret_key)
        async with asyncio.timeout(30):
            async for quote in provider.stream(("AAPL",)):
                return quote.ticker
        raise AssertionError("Alpaca stream ended before returning a quote")

    assert asyncio.run(first_alpaca_quote()) == "AAPL"
    twelve = TwelveDataProvider(settings.twelve_data_api_key).latest_quotes(["AAPL"])
    assert len(twelve) == 1 and twelve[0].ticker == "AAPL"

    sec = SecFundamentalProvider(settings.sec_user_agent.get_secret_value()).fundamentals(
        ["AAPL"], datetime.now(UTC), {"AAPL": twelve[0].price}
    )
    assert not sec.empty and sec.iloc[0]["ticker"] == "AAPL"

    treasury = TreasuryRateProvider().rates(datetime.now(UTC).year)
    assert not treasury.empty and treasury.iloc[-1]["provider"] == "us-treasury"

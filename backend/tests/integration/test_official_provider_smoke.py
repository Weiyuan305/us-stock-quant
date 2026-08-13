import os
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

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
def test_alpaca_official_snapshot_authentication() -> None:
    settings = _live_settings()
    assert settings.alpaca_api_key is not None
    assert settings.alpaca_secret_key is not None

    response = httpx.get(
        "https://data.alpaca.markets/v2/stocks/AAPL/snapshot",
        params={"feed": "iex"},
        headers={
            "APCA-API-KEY-ID": settings.alpaca_api_key.get_secret_value(),
            "APCA-API-SECRET-KEY": settings.alpaca_secret_key.get_secret_value(),
        },
        timeout=30,
        follow_redirects=False,
    )
    assert response.status_code == 200
    payload = response.json()
    assert isinstance(payload, dict) and payload.get("symbol") == "AAPL"
    assert any(isinstance(payload.get(key), dict) for key in ("latestTrade", "dailyBar"))


@pytest.mark.integration
def test_twelve_data_official_quote() -> None:
    settings = _live_settings()
    assert settings.twelve_data_api_key is not None
    twelve = TwelveDataProvider(settings.twelve_data_api_key).latest_quotes(["AAPL"])
    assert len(twelve) == 1 and twelve[0].ticker == "AAPL"


@pytest.mark.integration
def test_sec_official_company_facts() -> None:
    settings = _live_settings()
    assert settings.twelve_data_api_key is not None
    assert settings.sec_user_agent is not None
    twelve = TwelveDataProvider(settings.twelve_data_api_key).latest_quotes(["AAPL"])
    assert len(twelve) == 1
    sec = SecFundamentalProvider(settings.sec_user_agent.get_secret_value()).fundamentals(
        ["AAPL"], datetime.now(UTC), {"AAPL": twelve[0].price}
    )
    assert not sec.empty and sec.iloc[0]["ticker"] == "AAPL"


@pytest.mark.integration
def test_treasury_official_rates() -> None:
    _live_settings()
    treasury = TreasuryRateProvider().rates(datetime.now(UTC).year)
    assert not treasury.empty and treasury.iloc[-1]["provider"] == "us-treasury"

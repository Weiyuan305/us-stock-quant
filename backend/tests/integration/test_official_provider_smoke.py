import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.market_evidence import EvidenceRequest
from us_stock_quant.infrastructure.alpaca_corporate_actions_provider import (
    AlpacaCorporateActionsProvider,
)
from us_stock_quant.infrastructure.alpaca_sip_provider import (
    AlpacaSipEvidenceProvider,
)
from us_stock_quant.infrastructure.cboe_index_provider import CboeVixEvidenceProvider
from us_stock_quant.infrastructure.fred_rate_provider import FredRateProvider
from us_stock_quant.infrastructure.massive_corporate_actions_provider import (
    MassiveCorporateActionsProvider,
)
from us_stock_quant.infrastructure.massive_evidence_provider import MassiveBarsEvidenceProvider
from us_stock_quant.infrastructure.sec_provider import SecFundamentalProvider
from us_stock_quant.infrastructure.settings import ProviderSettings


def _live_settings() -> ProviderSettings:
    if os.environ.get("NORTHSTAR_LIVE_SMOKE") != "1":
        pytest.skip("set NORTHSTAR_LIVE_SMOKE=1 to call official providers")
    root = Path(__file__).resolve().parents[3]
    settings = ProviderSettings.load(root)
    status = settings.configuration_status()
    missing = [name for name in ("alpaca", "massive", "sec") if not status[name]]
    if missing:
        pytest.fail(f"formal provider configuration is missing: {','.join(missing)}")
    return settings


@pytest.mark.integration
def test_alpaca_official_snapshot_authentication() -> None:
    settings = _live_settings()
    assert settings.alpaca_api_key is not None
    assert settings.alpaca_secret_key is not None

    provider = AlpacaSipEvidenceProvider(
        settings.alpaca_api_key,
        settings.alpaca_secret_key,
    )
    availability = provider.probe()
    assert availability.state == "available", availability.code
    now = datetime.now(UTC)
    end = TradingCalendar().latest_completed_session(now - timedelta(minutes=15))
    captured = provider.fetch(
        EvidenceRequest.sip_daily_bars(
            ("AAPL", "SPY"),
            end - timedelta(days=14),
            end,
        )
    )
    assert {row.ticker for row in captured.rows} == {"AAPL", "SPY"}
    assert all(row.vwap > 0 for row in captured.rows)


@pytest.mark.integration
def test_sec_official_company_facts() -> None:
    settings = _live_settings()
    assert settings.sec_user_agent is not None
    bundle = SecFundamentalProvider(
        settings.sec_user_agent.get_secret_value()
    ).fundamentals_with_evidence(["AAPL"], datetime.now(UTC), {"AAPL": 200.0})
    assert not bundle.fundamentals.empty
    assert not bundle.facts.empty
    assert bundle.pages
    assert bundle.fundamentals.iloc[0]["ticker"] == "AAPL"


@pytest.mark.integration
def test_fred_official_rates() -> None:
    _live_settings()
    rates = FredRateProvider().rates(datetime.now(UTC).year)
    assert not rates.empty
    assert rates["provider"].eq("federal-reserve-fred").all()
    assert set(rates["term"]) == {"3M", "10Y"}


@pytest.mark.integration
def test_massive_official_equity_bars() -> None:
    settings = _live_settings()
    assert settings.massive_api_key is not None
    now = datetime.now(UTC)
    start = now.date() - timedelta(days=14)
    massive_bars = MassiveBarsEvidenceProvider(settings.massive_api_key)
    equities = massive_bars.fetch(
        EvidenceRequest.massive_daily_bars(("AAPL", "SPY"), start, now.date())
    )
    assert {row.ticker for row in equities.rows} == {"AAPL", "SPY"}


@pytest.mark.integration
def test_cboe_official_vix_history() -> None:
    _live_settings()
    now = datetime.now(UTC)
    captured = CboeVixEvidenceProvider().fetch(
        EvidenceRequest.cboe_vix_daily_bars(
            now.date() - timedelta(days=14),
            now.date(),
        )
    )
    assert {row.ticker for row in captured.rows} == {"I:VIX"}


@pytest.mark.integration
def test_alpaca_official_corporate_actions() -> None:
    settings = _live_settings()
    assert settings.alpaca_api_key is not None
    assert settings.alpaca_secret_key is not None
    now = datetime.now(UTC)
    action_start = now.date() - timedelta(days=120)
    alpaca = AlpacaCorporateActionsProvider(
        settings.alpaca_api_key,
        settings.alpaca_secret_key,
    ).fetch(symbols=("AAPL", "SPY"), start=action_start, end=now.date())
    assert alpaca.request.provider == "alpaca_corporate_actions"
    assert alpaca.pages


@pytest.mark.integration
def test_massive_official_corporate_actions() -> None:
    settings = _live_settings()
    assert settings.massive_api_key is not None
    now = datetime.now(UTC)
    action_start = now.date() - timedelta(days=120)
    massive = MassiveCorporateActionsProvider(settings.massive_api_key).fetch(
        symbols=("AAPL", "SPY"), start=action_start, end=now.date()
    )
    assert massive.request.provider == "massive_corporate_actions"
    assert massive.pages

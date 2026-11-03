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
from us_stock_quant.infrastructure.massive_evidence_provider import (
    MassiveBarsEvidenceProvider,
)
from us_stock_quant.infrastructure.nasdaq_provider import NasdaqUniverseProvider
from us_stock_quant.infrastructure.sec_provider import SecFundamentalProvider
from us_stock_quant.infrastructure.settings import ProviderSettings
from us_stock_quant.infrastructure.treasury_provider import TreasuryRateProvider
from us_stock_quant.infrastructure.wikimedia_sp500_provider import WikimediaSp500Provider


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
def test_us_treasury_official_rates() -> None:
    _live_settings()
    capture = TreasuryRateProvider().capture(datetime.now(UTC).year)
    assert not capture.frame.empty
    assert capture.frame["provider"].eq("us_treasury").all()
    assert set(capture.frame["term"]) == {"3M", "10Y"}
    assert len(capture.raw_sha256) == 64


@pytest.mark.integration
def test_massive_official_equity_bars() -> None:
    settings = _live_settings()
    assert settings.massive_api_key is not None
    now = datetime.now(UTC)
    end = TradingCalendar().latest_completed_session(now - timedelta(minutes=15))
    capture = MassiveBarsEvidenceProvider(
        settings.massive_api_key,
        requests_per_minute=None,
    ).fetch(
        EvidenceRequest.massive_daily_bars(
            ("AAPL",),
            end - timedelta(days=14),
            end,
        )
    )
    assert {row.ticker for row in capture.rows} == {"AAPL"}
    assert max(row.session for row in capture.rows) <= end
    assert capture.pages


@pytest.mark.integration
def test_nasdaq_trader_official_listings() -> None:
    _live_settings()
    listings = NasdaqUniverseProvider().current()
    assert not listings.empty
    assert {"AAPL", "INTC", "SPY"} <= set(listings["ticker"])
    assert listings.loc[listings["ticker"].isin({"AAPL", "INTC", "SPY"}), "active"].all()


@pytest.mark.integration
def test_wikimedia_official_point_in_time_membership() -> None:
    _live_settings()
    now = datetime.now(UTC)
    end = min(now.date(), TradingCalendar().latest_completed_session(now))
    evidence = WikimediaSp500Provider().historical(end, end, now)
    assert evidence.revision_timestamp <= now
    assert "AAPL" in set().union(*evidence.membership.values())
    assert {item.page_title for item in evidence.source_revisions} == {
        "List of S&P 500 companies",
        "Historical components of the S&P 500",
    }
    assert len(evidence.content_sha256) == 64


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

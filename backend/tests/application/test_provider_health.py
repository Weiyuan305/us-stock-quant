from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from us_stock_quant.application.provider_health import (
    LiveProviderCapabilityTester,
    ProviderHealthService,
)
from us_stock_quant.domain.market_data import MonitoringPlan
from us_stock_quant.infrastructure.news_provider_base import NewsProviderRegistry
from us_stock_quant.infrastructure.settings import ProviderSettings

NOW = datetime(2026, 8, 7, 15, 30, tzinfo=UTC)


def test_sec_capability_probe_unwraps_the_configured_user_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed: list[str] = []

    class Fundamentals:
        def __init__(self, user_agent: str, **_kwargs: object) -> None:
            assert type(user_agent) is str
            observed.append(user_agent)

        def fundamentals_with_evidence(self, *_args: object, **_kwargs: object) -> object:
            return object()

    monkeypatch.setattr(
        "us_stock_quant.application.provider_health.SecFundamentalProvider",
        Fundamentals,
    )
    tester = LiveProviderCapabilityTester(
        ProviderSettings(sec_user_agent=SecretStr("Northstar contact@example.com")),
        NewsProviderRegistry(),
        clock=lambda: NOW,
    )
    monkeypatch.setattr(tester, "_news_state", lambda _name: ("available", None))

    result = tester.test("sec", {})

    assert observed == ["Northstar contact@example.com"]
    assert result.state == "healthy"
    assert result.capabilities == {"filings": "available", "fundamentals": "available"}


class ExistingSnapshotWithoutOptionalData:
    def status(self, _mode):  # type: ignore[no-untyped-def]
        return {
            "created_at": NOW,
            "providers": {
                "listings": "nasdaq_trader",
                "bars_primary": "alpaca_sip",
                "bars_secondary": "twelve_data_bars",
                "corporate_actions": "alpaca_corporate_actions",
                "fundamentals": "unavailable",
                "macro": "us_treasury",
                "historical_universe": "wikimedia_sp500",
                "market_risk": "spy_rv20",
            },
        }


class EmptyQuotes:
    def list(self):  # type: ignore[no-untyped-def]
        return []


class LiveSnapshotWithCloseValidation(ExistingSnapshotWithoutOptionalData):
    def status(self, _mode):  # type: ignore[no-untyped-def]
        status = super().status(_mode)
        status["providers"]["close_check"] = "massive+twelve-data"
        return status


def test_configured_optional_providers_without_data_are_pending_not_failed() -> None:
    settings = ProviderSettings(
        alpaca_api_key=SecretStr("alpaca-key"),
        alpaca_secret_key=SecretStr("alpaca-secret"),
        twelve_data_api_key=SecretStr("twelve-key"),
        sec_user_agent=SecretStr("Northstar contact@example.com"),
    )
    quote_hub = SimpleNamespace(plan=MonitoringPlan(("AAPL",), ()))
    service = ProviderHealthService(
        settings,
        ExistingSnapshotWithoutOptionalData(),
        EmptyQuotes(),
        quote_hub,
        clock=lambda: NOW,
    )

    providers = {item["provider"]: item for item in service.status()["providers"]}

    assert providers["sec-edgar"] == {
        "provider": "sec-edgar",
        "role": "fundamentals",
        "configured": True,
        "state": "pending",
        "last_success_at": None,
        "message": "SEC user agent configured; no company facts recorded yet",
        "usage": {},
    }
    assert providers["alpaca-sip"]["state"] == "healthy"
    assert providers["twelve-data"]["state"] == "healthy"
    assert providers["twelve-data"]["role"] == "formal_secondary_bars"
    assert providers["alpaca-corporate-actions"]["state"] == "healthy"
    assert providers["wikimedia-sp500"]["state"] == "healthy"
    assert providers["us-treasury"]["state"] == "healthy"
    assert "massive-bars" not in providers
    assert "cboe-indices" not in providers
    assert "federal-reserve-fred" not in providers
    assert providers["alpaca"]["state"] == "pending"
    assert providers["alpaca"]["message"] == ("Credentials configured; no IEX quote recorded yet")
    assert providers["twelve-data"]["message"] == ("Verified in the active formal live snapshot")
    assert providers["twelve-data"]["usage"] == {"bootstrap_symbols": 1}


def test_quote_coverage_health_exposes_finnhub_and_legacy_massive_diagnostic() -> None:
    settings = ProviderSettings(
        finnhub_api_key=SecretStr("finnhub-key"),
        massive_api_key=SecretStr("massive-key"),
    )
    quote_hub = SimpleNamespace(
        plan=MonitoringPlan(tuple(f"S{index:02d}" for index in range(30)), ("AAPL",)),
        provider_assignments=lambda: {
            "alpaca": (),
            "finnhub": tuple(f"S{index:02d}" for index in range(30)) + ("AAPL",),
            "twelve-data": (),
        },
    )
    service = ProviderHealthService(
        settings,
        LiveSnapshotWithCloseValidation(),
        EmptyQuotes(),
        quote_hub,
        clock=lambda: NOW,
    )

    providers = {item["provider"]: item for item in service.status()["providers"]}

    assert providers["finnhub"] == {
        "provider": "finnhub",
        "role": "realtime_quote_overflow",
        "configured": True,
        "state": "pending",
        "last_success_at": None,
        "message": "Credential configured; no Finnhub quote recorded yet",
        "usage": {"streaming_symbols": 31, "streaming_limit": 50},
    }
    assert providers["massive"] == {
        "provider": "massive",
        "role": "legacy_diagnostic",
        "configured": True,
        "state": "healthy",
        "last_success_at": NOW,
        "message": "Massive close validation is active in the live snapshot",
        "usage": {},
    }

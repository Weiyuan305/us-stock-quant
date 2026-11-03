from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest
from pydantic import SecretStr

from us_stock_quant.application.provider_health import (
    LiveProviderCapabilityTester,
    ProviderHealthService,
)
from us_stock_quant.domain.market_data import (
    MarketSession,
    MonitoringPlan,
    NormalizedQuote,
    QuoteLatency,
)
from us_stock_quant.infrastructure.news_provider_base import NewsProviderRegistry
from us_stock_quant.infrastructure.settings import ProviderSettings

NOW = datetime(2026, 8, 7, 15, 30, tzinfo=UTC)


def test_ffiec_probe_uses_saved_keychain_token_without_exposing_it() -> None:
    class Tokens:
        def get(self) -> str:
            return "private-token-1234"

    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("RetrieveReportingPeriods"):
            return httpx.Response(200, json=["06/30/2025"])
        return httpx.Response(200, json=[{"ID_RSSD": 723158, "DateTime": "7/1/2025"}])

    tester = LiveProviderCapabilityTester(
        ProviderSettings(),
        NewsProviderRegistry(),
        clock=lambda: NOW,
        transport=httpx.MockTransport(respond),
        ffiec_tokens=Tokens(),  # type: ignore[arg-type]
    )
    result = tester.test("ffiec_pws", {"username": "private-user"})

    assert result.state == "healthy"
    assert result.capabilities == {
        "reporting_periods": "available",
        "submission_times": "available",
    }
    assert len(requests) == 2
    assert all(
        request.headers["Authentication"] == "Bearer private-token-1234" for request in requests
    )
    assert "private-token-1234" not in repr(result)


def test_non_ffiec_probe_never_reads_ffiec_keychain() -> None:
    class Tokens:
        def get(self) -> str:
            raise AssertionError("unrelated probe read FFIEC Keychain")

    tester = LiveProviderCapabilityTester(
        ProviderSettings(),
        NewsProviderRegistry(),
        clock=lambda: NOW,
        ffiec_tokens=Tokens(),  # type: ignore[arg-type]
    )

    assert tester.test("twelve_data", {}).state == "unconfigured"


def test_ffiec_keychain_failure_is_safe_and_does_not_escape_to_api() -> None:
    class Tokens:
        def get(self) -> str:
            raise RuntimeError("private Keychain failure")

    tester = LiveProviderCapabilityTester(
        ProviderSettings(),
        NewsProviderRegistry(),
        clock=lambda: NOW,
        ffiec_tokens=Tokens(),  # type: ignore[arg-type]
    )

    result = tester.test("ffiec_pws", {"username": "private-user"})
    assert result.state == "unavailable"
    assert result.error is not None and result.error.code == "internal_failure"
    assert "private" not in repr(result)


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
                "bars_secondary": "massive_bars",
                "corporate_actions": [
                    "alpaca_corporate_actions",
                    "massive_corporate_actions",
                ],
                "fundamentals": "unavailable",
                "macro": "us_treasury",
                "historical_universe": "wikimedia_sp500",
                "market_risk": "spy_rv20",
            },
        }


class EmptyQuotes:
    def list(self):  # type: ignore[no-untyped-def]
        return []


class PartialFinnhubQuotes:
    def list(self):  # type: ignore[no-untyped-def]
        return [
            NormalizedQuote(
                ticker="AAPL",
                price=200.0,
                bid=199.99,
                ask=200.01,
                last_size=10,
                market_timestamp=NOW,
                received_at=NOW,
                provider="finnhub",
                feed="websocket-trade",
                latency_state=QuoteLatency.REALTIME,
                market_session=MarketSession.REGULAR,
            )
        ]


class LiveSnapshotWithCloseValidation(ExistingSnapshotWithoutOptionalData):
    def status(self, _mode):  # type: ignore[no-untyped-def]
        status = super().status(_mode)
        status["providers"]["close_check"] = "massive+twelve-data"
        return status


class LegacyActiveSnapshot:
    def status(self, _mode):  # type: ignore[no-untyped-def]
        return {
            "created_at": NOW,
            "providers": {
                "bars": "yahoo-finance-free",
                "close_check": "twelve-data",
                "fundamentals": "sec-edgar",
                "macro": "us-treasury",
                "universe": "nasdaq-trader",
            },
        }

    def manifest(self, _mode):  # type: ignore[no-untyped-def]
        return {
            "metadata": {"historical_universe_state": "available"},
            "files": {
                "bars": {"path": "bars.parquet"},
                "fundamentals": {"path": "fundamentals.parquet"},
                "universe_history": {"path": "universe_history.parquet"},
            },
        }


def test_configured_optional_providers_without_data_are_pending_not_failed() -> None:
    settings = ProviderSettings(
        alpaca_api_key=SecretStr("alpaca-key"),
        alpaca_secret_key=SecretStr("alpaca-secret"),
        twelve_data_api_key=SecretStr("twelve-key"),
        massive_api_key=SecretStr("massive-key"),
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
    assert providers["massive-bars"]["state"] == "healthy"
    assert providers["massive-bars"]["role"] == "formal_secondary_bars"
    assert providers["twelve-data"]["state"] == "pending"
    assert providers["twelve-data"]["role"] == "supplemental_split_check"
    assert providers["alpaca-corporate-actions"]["state"] == "healthy"
    assert providers["massive-corporate-actions"]["state"] == "healthy"
    assert providers["massive-corporate-actions"]["role"] == ("corporate_actions_verification")
    assert providers["wikimedia-sp500"]["state"] == "healthy"
    assert providers["us-treasury"]["state"] == "healthy"
    assert "cboe-indices" not in providers
    assert "federal-reserve-fred" not in providers
    assert providers["alpaca"]["state"] == "pending"
    assert providers["alpaca"]["message"] == ("Credentials configured; no IEX quote recorded yet")
    assert providers["twelve-data"]["message"] == (
        "Configured; no verified LIVE snapshot is active yet"
    )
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
            "finnhub-rest": (),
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
        "usage": {
            "streaming_symbols": 31,
            "rest_polling_symbols": 0,
            "fresh_symbols": 0,
            "missing_or_stale_symbols": 31,
            "streaming_limit": 50,
        },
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


def test_realtime_provider_with_partial_fresh_symbol_coverage_is_degraded() -> None:
    settings = ProviderSettings(finnhub_api_key=SecretStr("finnhub-key"))
    quote_hub = SimpleNamespace(
        plan=MonitoringPlan(("AAPL", "MSFT"), ()),
        provider_assignments=lambda: {
            "alpaca": (),
            "finnhub": ("AAPL", "MSFT"),
            "finnhub-rest": (),
            "twelve-data": (),
        },
    )
    service = ProviderHealthService(
        settings,
        ExistingSnapshotWithoutOptionalData(),
        PartialFinnhubQuotes(),
        quote_hub,
        clock=lambda: NOW,
    )

    finnhub = next(item for item in service.status()["providers"] if item["provider"] == "finnhub")

    assert finnhub["state"] == "degraded"
    assert finnhub["usage"] == {
        "streaming_symbols": 2,
        "rest_polling_symbols": 0,
        "fresh_symbols": 1,
        "missing_or_stale_symbols": 1,
        "streaming_limit": 50,
    }


def test_legacy_live_manifest_is_normalized_without_inventing_formal_providers() -> None:
    settings = ProviderSettings(
        alpaca_api_key=SecretStr("alpaca-key"),
        alpaca_secret_key=SecretStr("alpaca-secret"),
        twelve_data_api_key=SecretStr("twelve-key"),
        sec_user_agent=SecretStr("Northstar contact@example.com"),
    )
    service = ProviderHealthService(
        settings,
        LegacyActiveSnapshot(),
        EmptyQuotes(),
        SimpleNamespace(plan=MonitoringPlan(("AAPL",), ())),
        clock=lambda: NOW,
    )

    providers = {item["provider"]: item for item in service.status()["providers"]}

    for provider in (
        "nasdaq-trader",
        "twelve-data",
        "sec-edgar",
        "wikimedia-sp500",
        "us-treasury",
    ):
        assert providers[provider]["state"] == "healthy"
        assert providers[provider]["last_success_at"] == NOW
    assert providers["alpaca-sip"]["state"] == "pending"
    assert providers["alpaca-sip"]["last_success_at"] is None
    assert providers["alpaca-corporate-actions"]["state"] == "pending"

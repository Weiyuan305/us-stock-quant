from datetime import UTC, datetime
from types import SimpleNamespace

from pydantic import SecretStr

from us_stock_quant.application.provider_health import ProviderHealthService
from us_stock_quant.domain.market_data import MonitoringPlan
from us_stock_quant.infrastructure.settings import ProviderSettings

NOW = datetime(2026, 8, 7, 15, 30, tzinfo=UTC)


class ExistingSnapshotWithoutOptionalData:
    def status(self, _mode):  # type: ignore[no-untyped-def]
        return {
            "created_at": NOW,
            "providers": {
                "universe": "nasdaq-trader",
                "bars": "yahoo-finance-free",
                "fundamentals": "unavailable",
                "macro": "us-treasury",
            },
        }


class EmptyQuotes:
    def list(self):  # type: ignore[no-untyped-def]
        return []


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
    assert providers["alpaca"]["state"] == "pending"
    assert providers["alpaca"]["message"] == (
        "Credentials configured; no IEX quote recorded yet"
    )
    assert providers["twelve-data"]["state"] == "pending"
    assert providers["twelve-data"]["message"] == (
        "Credential configured; no fallback quote recorded yet"
    )

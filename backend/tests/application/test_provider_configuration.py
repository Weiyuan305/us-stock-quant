from datetime import UTC, datetime

from us_stock_quant.application.provider_configuration import (
    ProviderCapabilityTester,
    ProviderConfigurationService,
    ProviderConnectionResult,
)
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.provider_configuration_repositories import (
    DesktopConfigurationRepository,
)
from us_stock_quant.infrastructure.settings import ProviderSettings

NOW = datetime(2026, 8, 31, 12, tzinfo=UTC)


class FakeTester(ProviderCapabilityTester):
    def test(self, provider_id, non_secret):  # type: ignore[no-untyped-def]
        assert provider_id == "alpaca"
        assert non_secret == {}
        return ProviderConnectionResult(
            provider_id="alpaca",
            state="degraded",
            capabilities={
                "quotes": "available",
                "bars": "unavailable",
                "corporate_actions": "unknown",
                "company_news": "available",
            },
            quota=None,
            checked_at=NOW,
            error=None,
        )


def test_service_lists_fixed_registry_without_secret_values(tmp_path) -> None:  # type: ignore[no-untyped-def]
    database = Database.from_path(tmp_path / "provider-config.sqlite3")
    database.initialize()
    try:
        service = ProviderConfigurationService(
            DesktopConfigurationRepository(database),
            ProviderSettings(
                alpaca_api_key="alpaca-key-marker",
                alpaca_secret_key="alpaca-secret-marker",
            ),
            FakeTester(),
            clock=lambda: NOW,
        )

        items = service.list()

        assert len(items) == 15
        alpaca = next(item for item in items if item["provider_id"] == "alpaca")
        assert alpaca["secret_present"] == {"api_key_id": True, "secret_key": True}
        assert alpaca["secret_suffix"] == {"api_key_id": None, "secret_key": None}
        assert "alpaca-key-marker" not in repr(items)
        assert "alpaca-secret-marker" not in repr(items)
    finally:
        database.engine.dispose()


def test_service_persists_only_valid_suffixes_and_runs_capability_tester(tmp_path) -> None:  # type: ignore[no-untyped-def]
    database = Database.from_path(tmp_path / "provider-config.sqlite3")
    database.initialize()
    try:
        service = ProviderConfigurationService(
            DesktopConfigurationRepository(database),
            ProviderSettings(
                alpaca_api_key="alpaca-key-marker",
                alpaca_secret_key="alpaca-secret-marker",
            ),
            FakeTester(),
            clock=lambda: NOW,
        )
        updated = service.update(
            "alpaca",
            enabled=True,
            non_secret={},
            secret_suffix={"api_key_id": "rker", "secret_key": "rker"},
        )

        assert updated["secret_suffix"] == {"api_key_id": "rker", "secret_key": "rker"}
        assert service.test("alpaca").capabilities == {
            "quotes": "available",
            "bars": "unavailable",
            "corporate_actions": "unknown",
            "company_news": "available",
        }
    finally:
        database.engine.dispose()

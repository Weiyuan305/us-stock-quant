from datetime import UTC, datetime

import pytest
from sqlalchemy import text

from us_stock_quant.domain.provider_configuration import (
    DesktopSetting,
    OnboardingCheckpoint,
    ProviderConfiguration,
)
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.provider_configuration_repositories import (
    DesktopConfigurationRepository,
)

NOW = datetime(2026, 8, 31, 12, tzinfo=UTC)


def test_repository_roundtrips_only_non_secret_provider_metadata(tmp_path) -> None:  # type: ignore[no-untyped-def]
    database = Database.from_path(tmp_path / "desktop.sqlite3")
    database.initialize()
    repository = DesktopConfigurationRepository(database)
    try:
        stored = repository.put_provider(
            ProviderConfiguration.create(
                "openai_compatible",
                {"base_url": "https://api.openai.com/v1", "model": "gpt-5-mini"},
                secret_present={"api_key": True},
                secret_suffix={"api_key": "9xYz"},
                updated_at=NOW,
            )
        )

        assert stored == repository.get_provider("openai_compatible")
        assert repository.list_providers() == (stored,)
        with database.engine.connect() as connection:
            persisted = connection.execute(
                text(
                    "SELECT non_secret_json, secret_present_json, secret_suffix_json "
                    "FROM provider_configurations WHERE provider_id='openai_compatible'"
                )
            ).one()
        assert "9xYz" in persisted.secret_suffix_json
        assert "api.openai.com" in persisted.non_secret_json
        assert "gpt-5-mini" in persisted.non_secret_json
        assert "secret-value" not in "".join(persisted)
    finally:
        database.engine.dispose()


def test_repository_public_api_rejects_raw_secret_like_keys(tmp_path) -> None:  # type: ignore[no-untyped-def]
    database = Database.from_path(tmp_path / "desktop.sqlite3")
    database.initialize()
    repository = DesktopConfigurationRepository(database)
    try:
        with pytest.raises(ValueError, match="secret fields are not persistable"):
            repository.put_provider_values(
                "twelve_data",
                enabled=True,
                non_secret={"access_token": "must-not-land"},
                secret_present={},
                secret_suffix={},
                updated_at=NOW,
            )
    finally:
        database.engine.dispose()


def test_settings_and_onboarding_checkpoints_are_upserted_by_unique_key(tmp_path) -> None:  # type: ignore[no-untyped-def]
    database = Database.from_path(tmp_path / "desktop.sqlite3")
    database.initialize()
    repository = DesktopConfigurationRepository(database)
    try:
        repository.put_setting(DesktopSetting("currency", "USD", NOW))
        repository.put_setting(DesktopSetting("currency", "HKD", NOW))
        repository.put_checkpoint(OnboardingCheckpoint("provider_setup", "pending", NOW))
        repository.put_checkpoint(OnboardingCheckpoint("provider_setup", "verified", NOW))

        assert repository.get_setting("currency") == DesktopSetting("currency", "HKD", NOW)
        assert repository.get_checkpoint("provider_setup") == OnboardingCheckpoint(
            "provider_setup", "verified", NOW
        )
    finally:
        database.engine.dispose()

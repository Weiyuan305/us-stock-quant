from datetime import UTC, datetime

import pytest

from us_stock_quant.domain.provider_configuration import (
    EXPECTED_PROVIDER_IDS,
    ProviderConfiguration,
    provider_registry,
)

NOW = datetime(2026, 8, 31, 12, tzinfo=UTC)


def test_provider_registry_exposes_only_fixed_https_registration_urls() -> None:
    registry = provider_registry()

    assert tuple(registry) == EXPECTED_PROVIDER_IDS
    assert registry["twelve_data"].registration_url == "https://twelvedata.com/register"
    assert registry["sec"].credential_fields[0].name == "user_agent"
    assert all(item.registration_url.startswith("https://") for item in registry.values())
    assert all(item.help_url.startswith("https://") for item in registry.values())


def test_provider_configuration_rejects_secret_fields() -> None:
    with pytest.raises(ValueError, match="secret fields are not persistable"):
        ProviderConfiguration.create(
            "twelve_data",
            {"api_key": "secret"},
            updated_at=NOW,
        )

    with pytest.raises(ValueError, match="secret fields are not persistable"):
        ProviderConfiguration.create(
            "openai_compatible",
            {"customPassword": "secret"},
            updated_at=NOW,
        )


def test_provider_configuration_validates_secret_receipts_without_values() -> None:
    configured = ProviderConfiguration.create(
        "openai_compatible",
        {"base_url": "https://api.openai.com/v1", "model": "gpt-5-mini"},
        secret_present={"api_key": True},
        secret_suffix={"api_key": "9xYz"},
        updated_at=NOW,
    )

    assert configured.secret_present == {"api_key": True}
    assert configured.secret_suffix == {"api_key": "9xYz"}

    for suffix in ("abc", "abcde", "a b\t", "\nxyz"):
        with pytest.raises(ValueError, match="four printable"):
            ProviderConfiguration.create(
                "openai_compatible",
                {},
                secret_present={"api_key": True},
                secret_suffix={"api_key": suffix},
                updated_at=NOW,
            )


def test_provider_registry_is_immutable_and_unknown_providers_are_rejected() -> None:
    registry = provider_registry()
    with pytest.raises(TypeError):
        registry["fake"] = registry["alpaca"]  # type: ignore[index]

    with pytest.raises(ValueError, match="unknown provider"):
        ProviderConfiguration.create("fake", {}, updated_at=NOW)  # type: ignore[arg-type]

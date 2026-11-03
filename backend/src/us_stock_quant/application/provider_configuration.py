from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, Protocol
from urllib.parse import urlsplit

from us_stock_quant.domain.provider_configuration import (
    OnboardingCheckpoint,
    PersistedValue,
    ProviderConfiguration,
    ProviderId,
    provider_registry,
)
from us_stock_quant.infrastructure.ffiec_token_store import FfiecTokenStore
from us_stock_quant.infrastructure.provider_configuration_repositories import (
    DesktopConfigurationRepository,
)
from us_stock_quant.infrastructure.settings import ProviderSettings

CapabilityState = Literal["available", "unavailable", "unknown"]
ConnectionState = Literal["healthy", "degraded", "unavailable", "unconfigured"]
SafeProviderErrorCode = Literal[
    "credential_missing",
    "authentication_failed",
    "entitlement_missing",
    "rate_limited",
    "network_unavailable",
    "schema_changed",
    "internal_failure",
]


@dataclass(frozen=True, slots=True)
class SafeQuotaRead:
    credits_used: int
    credits_left: int | None = None
    resets_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class SafeProviderError:
    code: SafeProviderErrorCode
    retryable: bool
    retry_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ProviderConnectionResult:
    provider_id: ProviderId
    state: ConnectionState
    capabilities: Mapping[str, CapabilityState]
    quota: SafeQuotaRead | None
    checked_at: datetime
    error: SafeProviderError | None


class ProviderCapabilityTester(Protocol):
    def test(
        self,
        provider_id: ProviderId,
        non_secret: Mapping[str, PersistedValue],
    ) -> ProviderConnectionResult: ...


def _secret_presence(settings: ProviderSettings) -> dict[ProviderId, dict[str, bool]]:
    return {
        "alpaca": {
            "api_key_id": settings.alpaca_api_key is not None,
            "secret_key": settings.alpaca_secret_key is not None,
        },
        "twelve_data": {"api_key": settings.twelve_data_api_key is not None},
        "finnhub": {"api_key": settings.finnhub_api_key is not None},
        "massive": {"api_key": settings.massive_api_key is not None},
        "sec": {"user_agent": settings.sec_user_agent is not None},
        "marketaux": {"api_token": settings.marketaux_api_token is not None},
        "alpha_vantage": {"api_key": settings.alpha_vantage_api_key is not None},
        "openai_compatible": {"api_key": settings.news_ai_api_key is not None},
        "nasdaq_trader": {},
        "us_treasury": {},
        "wikimedia_sp500": {},
        "gdelt": {},
        "yahoo": {},
        "federal_reserve": {},
        "openfda": {},
        "ffiec_pws": {"token": settings.ffiec_pws_token is not None},
    }


def _safe_non_secret(provider_id: ProviderId, values: Mapping[str, PersistedValue]) -> None:
    if provider_id == "ffiec_pws":
        username = values.get("username")
        if (
            type(username) is not str
            or not username.strip()
            or len(username) > 100
            or any(ord(character) < 33 or ord(character) > 126 for character in username)
        ):
            raise ValueError("PWS username is invalid")
        return
    if provider_id != "openai_compatible" or "base_url" not in values:
        return
    value = values["base_url"]
    if type(value) is not str:
        raise ValueError("model base URL is invalid")
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("model base URL is invalid")


class ProviderConfigurationService:
    def __init__(
        self,
        repository: DesktopConfigurationRepository,
        settings: ProviderSettings,
        tester: ProviderCapabilityTester,
        *,
        ffiec_tokens: FfiecTokenStore | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.repository = repository
        self.settings = settings
        self.tester = tester
        self.ffiec_tokens = ffiec_tokens
        self.clock = clock

    def _read(self, provider_id: ProviderId) -> dict[str, object]:
        definition = provider_registry()[provider_id]
        stored = self.repository.get_provider(provider_id)
        present = self._presence(provider_id)

        suffixes = {
            field.name: (
                stored.secret_suffix.get(field.name)
                if stored is not None and present.get(field.name, False)
                else None
            )
            for field in definition.credential_fields
            if field.secret
        }
        return {
            "provider_id": provider_id,
            "display_name": definition.display_name,
            "registration_url": definition.registration_url,
            "help_url": definition.help_url,
            "capabilities": list(definition.capabilities),
            "credential_fields": [
                {
                    "field": field.name,
                    "label": field.label,
                    "secret": field.secret,
                    "required": field.required,
                }
                for field in definition.credential_fields
            ],
            "required": definition.required,
            "enabled": stored.enabled if stored is not None else True,
            "non_secret": dict(stored.non_secret) if stored is not None else {},
            "secret_present": present,
            "secret_suffix": suffixes,
            "updated_at": stored.updated_at if stored is not None else None,
        }

    def _presence(self, provider_id: ProviderId) -> dict[str, bool]:
        present = _secret_presence(self.settings)[provider_id]
        if provider_id == "ffiec_pws" and self.ffiec_tokens is not None:
            try:
                present["token"] = present["token"] or self.ffiec_tokens.get() is not None
            except Exception:
                pass
        return present

    def list(self) -> tuple[dict[str, object], ...]:
        return tuple(self._read(provider_id) for provider_id in provider_registry())

    def get(self, provider_id: str) -> dict[str, object]:
        if provider_id not in provider_registry():
            raise LookupError("provider is unknown")
        return self._read(provider_id)  # type: ignore[arg-type]

    def update(
        self,
        provider_id: str,
        *,
        enabled: bool,
        non_secret: Mapping[str, PersistedValue],
        secret_suffix: Mapping[str, str | None],
    ) -> dict[str, object]:
        if provider_id not in provider_registry():
            raise LookupError("provider is unknown")
        identifier: ProviderId = provider_id  # type: ignore[assignment]
        _safe_non_secret(identifier, non_secret)
        present = self._presence(identifier)
        if any(not present.get(field, False) for field in secret_suffix):
            raise ValueError("secret suffix has no configured credential")
        self.repository.put_provider(
            ProviderConfiguration.create(
                identifier,
                non_secret,
                enabled=enabled,
                secret_present=present,
                secret_suffix=secret_suffix,
                updated_at=self.clock(),
            )
        )
        return self._read(identifier)

    def test(self, provider_id: str) -> ProviderConnectionResult:
        item = self.get(provider_id)
        identifier: ProviderId = provider_id  # type: ignore[assignment]
        if item["enabled"] is not True:
            return ProviderConnectionResult(
                identifier,
                "unavailable",
                {capability: "unavailable" for capability in item["capabilities"]},  # type: ignore[union-attr]
                None,
                self.clock(),
                SafeProviderError("credential_missing", False),
            )
        result = self.tester.test(identifier, item["non_secret"])  # type: ignore[arg-type]
        definition = provider_registry()[identifier]
        verified = all(
            result.capabilities.get(capability) == "available"
            for capability in definition.capabilities
        )
        self.repository.put_checkpoint(
            OnboardingCheckpoint(
                f"provider_{identifier}",
                "verified" if verified else "blocked",
                result.checked_at,
            )
        )
        return result


__all__ = [
    "CapabilityState",
    "ProviderCapabilityTester",
    "ProviderConfigurationService",
    "ProviderConnectionResult",
    "SafeProviderError",
    "SafeProviderErrorCode",
    "SafeQuotaRead",
]

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Literal

ProviderId = Literal[
    "alpaca",
    "twelve_data",
    "finnhub",
    "massive",
    "sec",
    "marketaux",
    "alpha_vantage",
    "openai_compatible",
    "nasdaq_trader",
    "us_treasury",
    "wikimedia_sp500",
    "gdelt",
    "yahoo",
    "federal_reserve",
    "openfda",
    "ffiec_pws",
]
type PersistedValue = str | bool | int | float | None

EXPECTED_PROVIDER_IDS: tuple[ProviderId, ...] = (
    "alpaca",
    "twelve_data",
    "finnhub",
    "massive",
    "sec",
    "marketaux",
    "alpha_vantage",
    "openai_compatible",
    "nasdaq_trader",
    "us_treasury",
    "wikimedia_sp500",
    "gdelt",
    "yahoo",
    "federal_reserve",
    "openfda",
    "ffiec_pws",
)

_SAFE_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_SECRET_NAME = re.compile(r"(?:secret|token|password|credential|api[_-]?key)", re.I)


def _aware(value: datetime, field: str) -> datetime:
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware")
    return value.astimezone(UTC)


def _safe_identifier(value: str, field: str) -> str:
    if type(value) is not str or not _SAFE_NAME.fullmatch(value):
        raise ValueError(f"{field} is invalid")
    return value


@dataclass(frozen=True, slots=True)
class CredentialField:
    name: str
    label: str
    secret: bool
    required: bool = True


@dataclass(frozen=True, slots=True)
class ProviderDefinition:
    provider_id: ProviderId
    display_name: str
    registration_url: str
    help_url: str
    capabilities: tuple[str, ...]
    credential_fields: tuple[CredentialField, ...] = ()
    required: bool = False


def _definition(
    provider_id: ProviderId,
    display_name: str,
    registration_url: str,
    help_url: str,
    capabilities: tuple[str, ...],
    fields: tuple[CredentialField, ...] = (),
    *,
    required: bool = False,
) -> ProviderDefinition:
    if not registration_url.startswith("https://") or not help_url.startswith("https://"):
        raise RuntimeError("provider registry URLs must be HTTPS")
    return ProviderDefinition(
        provider_id,
        display_name,
        registration_url,
        help_url,
        capabilities,
        fields,
        required,
    )


_REGISTRY: Mapping[ProviderId, ProviderDefinition] = MappingProxyType(
    {
        "alpaca": _definition(
            "alpaca",
            "Alpaca",
            "https://app.alpaca.markets/signup",
            "https://docs.alpaca.markets/docs/getting-started",
            ("quotes", "bars", "corporate_actions", "company_news"),
            (
                CredentialField("api_key_id", "API Key ID", True),
                CredentialField("secret_key", "Secret Key", True),
            ),
            required=True,
        ),
        "twelve_data": _definition(
            "twelve_data",
            "Twelve Data",
            "https://twelvedata.com/register",
            "https://twelvedata.com/docs",
            ("quotes", "bars"),
            (CredentialField("api_key", "API Key", True),),
            required=True,
        ),
        "finnhub": _definition(
            "finnhub",
            "Finnhub",
            "https://finnhub.io/register",
            "https://finnhub.io/docs/api",
            ("quotes", "company_news"),
            (CredentialField("api_key", "API Key", True),),
        ),
        "massive": _definition(
            "massive",
            "Massive",
            "https://massive.com/dashboard/signup",
            "https://massive.com/docs",
            ("bars", "market_reference"),
            (CredentialField("api_key", "API Key", True),),
        ),
        "sec": _definition(
            "sec",
            "SEC EDGAR",
            "https://www.sec.gov/edgar/sec-api-documentation",
            "https://www.sec.gov/os/accessing-edgar-data",
            ("filings", "fundamentals"),
            (CredentialField("user_agent", "Contact User-Agent", True),),
            required=True,
        ),
        "marketaux": _definition(
            "marketaux",
            "Marketaux",
            "https://www.marketaux.com/register",
            "https://www.marketaux.com/documentation",
            ("company_news",),
            (CredentialField("api_token", "API Token", True),),
        ),
        "alpha_vantage": _definition(
            "alpha_vantage",
            "Alpha Vantage",
            "https://www.alphavantage.co/support/#api-key",
            "https://www.alphavantage.co/documentation/",
            ("company_news", "fundamentals"),
            (CredentialField("api_key", "API Key", True),),
        ),
        "openai_compatible": _definition(
            "openai_compatible",
            "OpenAI-compatible model",
            "https://platform.openai.com/signup",
            "https://platform.openai.com/docs/api-reference",
            ("news_analysis", "agent_research"),
            (
                CredentialField("base_url", "API Base URL", False),
                CredentialField("model", "Model", False),
                CredentialField("api_key", "API Key", True),
            ),
        ),
        "nasdaq_trader": _definition(
            "nasdaq_trader",
            "Nasdaq Trader",
            "https://www.nasdaqtrader.com/Trader.aspx?id=SymbolDirDefs",
            "https://www.nasdaqtrader.com/Trader.aspx?id=SymbolDirDefs",
            ("symbol_master",),
            required=True,
        ),
        "us_treasury": _definition(
            "us_treasury",
            "U.S. Treasury",
            "https://fiscaldata.treasury.gov/",
            "https://fiscaldata.treasury.gov/api-documentation/",
            ("risk_free_rate",),
            required=True,
        ),
        "wikimedia_sp500": _definition(
            "wikimedia_sp500",
            "Wikimedia S&P 500",
            "https://www.mediawiki.org/wiki/API:Main_page",
            "https://www.mediawiki.org/wiki/API:Etiquette",
            ("index_constituents",),
            required=True,
        ),
        "gdelt": _definition(
            "gdelt",
            "GDELT",
            "https://www.gdeltproject.org/",
            "https://blog.gdeltproject.org/gdelt-doc-2-0-api-debuts/",
            ("company_news",),
        ),
        "yahoo": _definition(
            "yahoo",
            "Yahoo Finance",
            "https://finance.yahoo.com/",
            "https://legal.yahoo.com/us/en/yahoo/terms/product-atos/apiforydn/index.html",
            ("company_news",),
        ),
        "federal_reserve": _definition(
            "federal_reserve",
            "Federal Reserve",
            "https://www.federalreserve.gov/",
            "https://www.federalreserve.gov/feeds/feeds.htm",
            ("macro_news",),
        ),
        "openfda": _definition(
            "openfda",
            "openFDA",
            "https://open.fda.gov/",
            "https://open.fda.gov/apis/",
            ("regulatory_events",),
        ),
        "ffiec_pws": _definition(
            "ffiec_pws",
            "FFIEC PWS",
            "https://cdr.ffiec.gov/public/PWS/PWSPage.aspx",
            "https://cdr.ffiec.gov/public/Files/SIS611_-_Retrieve_Public_Data_via_Web_Service.pdf",
            ("reporting_periods", "submission_times"),
            (
                CredentialField("username", "PWS 用户名", False),
                CredentialField("token", "REST 安全令牌", True),
            ),
        ),
    }
)


def provider_registry() -> Mapping[ProviderId, ProviderDefinition]:
    return _REGISTRY


def _provider(value: str) -> ProviderId:
    if value not in _REGISTRY:
        raise ValueError("unknown provider")
    return value  # type: ignore[return-value]


def _field_sets(provider_id: ProviderId) -> tuple[set[str], set[str]]:
    fields = _REGISTRY[provider_id].credential_fields
    return (
        {item.name for item in fields if not item.secret},
        {item.name for item in fields if item.secret},
    )


def _validate_non_secret(
    provider_id: ProviderId, values: Mapping[str, PersistedValue]
) -> dict[str, PersistedValue]:
    allowed, secret_fields = _field_sets(provider_id)
    output: dict[str, PersistedValue] = {}
    for key, value in values.items():
        if type(key) is not str or _SECRET_NAME.search(key) or key in secret_fields:
            raise ValueError("secret fields are not persistable")
        if key not in allowed:
            raise ValueError("unknown non-secret provider field")
        if not isinstance(value, (str, bool, int, float, type(None))):
            raise ValueError("provider value is not persistable")
        output[key] = value
    return output


@dataclass(frozen=True, slots=True)
class ProviderConfiguration:
    provider_id: ProviderId
    enabled: bool
    non_secret: Mapping[str, PersistedValue]
    secret_present: Mapping[str, bool]
    secret_suffix: Mapping[str, str | None]
    updated_at: datetime

    @classmethod
    def create(
        cls,
        provider_id: ProviderId | str,
        non_secret: Mapping[str, PersistedValue],
        *,
        enabled: bool = True,
        secret_present: Mapping[str, bool] | None = None,
        secret_suffix: Mapping[str, str | None] | None = None,
        updated_at: datetime,
    ) -> ProviderConfiguration:
        identifier = _provider(provider_id)
        if type(enabled) is not bool:
            raise ValueError("enabled must be boolean")
        clean_values = _validate_non_secret(identifier, non_secret)
        _, secret_fields = _field_sets(identifier)
        present = dict(secret_present or {})
        suffixes = dict(secret_suffix or {})
        if not set(present) <= secret_fields or not set(suffixes) <= secret_fields:
            raise ValueError("unknown provider secret field")
        if any(type(value) is not bool for value in present.values()):
            raise ValueError("secret presence must be boolean")
        for field, suffix in suffixes.items():
            if suffix is not None and (
                type(suffix) is not str
                or len(suffix) != 4
                or not suffix.isprintable()
                or any(character.isspace() for character in suffix)
            ):
                raise ValueError("secret suffix must be four printable non-whitespace characters")
            if suffix is not None and not present.get(field, False):
                raise ValueError("secret suffix requires a present secret")
        return cls(
            identifier,
            enabled,
            MappingProxyType(clean_values),
            MappingProxyType(present),
            MappingProxyType(suffixes),
            _aware(updated_at, "updated_at"),
        )


@dataclass(frozen=True, slots=True)
class DesktopSetting:
    setting_key: str
    value: PersistedValue
    updated_at: datetime

    def __post_init__(self) -> None:
        _safe_identifier(self.setting_key, "setting_key")
        if not isinstance(self.value, (str, bool, int, float, type(None))):
            raise ValueError("setting value is not persistable")
        object.__setattr__(self, "updated_at", _aware(self.updated_at, "updated_at"))


@dataclass(frozen=True, slots=True)
class OnboardingCheckpoint:
    checkpoint_key: str
    status: Literal["pending", "verified", "blocked"]
    updated_at: datetime

    def __post_init__(self) -> None:
        _safe_identifier(self.checkpoint_key, "checkpoint_key")
        if self.status not in {"pending", "verified", "blocked"}:
            raise ValueError("checkpoint status is invalid")
        object.__setattr__(self, "updated_at", _aware(self.updated_at, "updated_at"))


__all__ = [
    "CredentialField",
    "DesktopSetting",
    "EXPECTED_PROVIDER_IDS",
    "OnboardingCheckpoint",
    "PersistedValue",
    "ProviderConfiguration",
    "ProviderDefinition",
    "ProviderId",
    "provider_registry",
]

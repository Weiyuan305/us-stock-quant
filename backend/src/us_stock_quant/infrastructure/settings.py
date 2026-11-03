from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import AnyHttpUrl, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ProviderSettingsError(ValueError):
    pass


class ProviderSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=None,
        extra="ignore",
        repr=False,
        hide_input_in_errors=True,
    )

    usage_tier: Literal["personal_research"] = "personal_research"
    alpaca_api_key: SecretStr | None = None
    alpaca_secret_key: SecretStr | None = None
    twelve_data_api_key: SecretStr | None = None
    sec_user_agent: SecretStr | None = None
    finnhub_api_key: SecretStr | None = None
    massive_api_key: SecretStr | None = None
    marketaux_api_token: SecretStr | None = None
    alpha_vantage_api_key: SecretStr | None = None
    news_ai_base_url: str | None = None
    news_ai_api_key: SecretStr | None = None
    news_ai_model: str | None = None
    ffiec_pws_token: SecretStr | None = None
    news_background_enabled: bool = True

    def __init__(self, **values: object) -> None:
        validation_failed = False
        try:
            super().__init__(**values)
        except ValidationError:
            validation_failed = True
        if validation_failed:
            raise ProviderSettingsError("provider settings are invalid")

    def __repr__(self) -> str:
        return f"ProviderSettings(usage_tier={self.usage_tier!r})"

    @field_validator(
        "alpaca_api_key",
        "alpaca_secret_key",
        "twelve_data_api_key",
        "sec_user_agent",
        "finnhub_api_key",
        "massive_api_key",
        "marketaux_api_token",
        "alpha_vantage_api_key",
        "news_ai_base_url",
        "news_ai_api_key",
        "news_ai_model",
        "ffiec_pws_token",
        mode="before",
    )
    @classmethod
    def blank_optional_is_unconfigured(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("news_ai_base_url")
    @classmethod
    def validate_news_ai_base_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            normalized = AnyHttpUrl(value)
        except ValueError as error:
            raise ValueError("NEWS_AI_BASE_URL must be an absolute HTTP(S) URL") from error
        if normalized.username is not None or normalized.password is not None:
            raise ValueError("NEWS_AI_BASE_URL must not include user information")
        if normalized.query is not None:
            raise ValueError("NEWS_AI_BASE_URL must not include a query string")
        return str(normalized)

    @classmethod
    def load(cls, project_root: Path) -> ProviderSettings:
        env_file = project_root / ".env"
        return cls(_env_file=env_file if env_file.exists() else None)

    def configuration_status(self) -> dict[str, bool | str]:
        alpaca_configured = bool(self.alpaca_api_key and self.alpaca_secret_key)
        return {
            "usage_tier": self.usage_tier,
            "alpaca": alpaca_configured,
            "alpaca_sip": alpaca_configured,
            "twelve_data": self.twelve_data_api_key is not None,
            "finnhub_quotes": self.finnhub_api_key is not None,
            "massive": self.massive_api_key is not None,
            "sec": self.sec_user_agent is not None,
        }

    def news_configuration_status(self) -> dict[str, bool]:
        return {
            "alpaca": bool(self.alpaca_api_key and self.alpaca_secret_key),
            "sec": self.sec_user_agent is not None,
            "finnhub": self.finnhub_api_key is not None,
            "marketaux": self.marketaux_api_token is not None,
            "alpha_vantage": self.alpha_vantage_api_key is not None,
            "gdelt": True,
            "yahoo": True,
            "federal_reserve": True,
            "openfda": True,
            "ai": bool(self.news_ai_base_url and self.news_ai_api_key and self.news_ai_model),
        }

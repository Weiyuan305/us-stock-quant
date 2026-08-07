from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ProviderSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", repr=False)

    usage_tier: Literal["personal_research"] = "personal_research"
    alpaca_api_key: SecretStr | None = None
    alpaca_secret_key: SecretStr | None = None
    twelve_data_api_key: SecretStr | None = None
    sec_user_agent: SecretStr | None = None

    @field_validator(
        "alpaca_api_key",
        "alpaca_secret_key",
        "twelve_data_api_key",
        "sec_user_agent",
        mode="before",
    )
    @classmethod
    def blank_secret_is_unconfigured(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @classmethod
    def load(cls, project_root: Path) -> ProviderSettings:
        env_file = project_root / ".env"
        return cls(_env_file=env_file if env_file.exists() else None)

    def configuration_status(self) -> dict[str, bool | str]:
        return {
            "usage_tier": self.usage_tier,
            "alpaca": bool(self.alpaca_api_key and self.alpaca_secret_key),
            "twelve_data": self.twelve_data_api_key is not None,
            "sec": self.sec_user_agent is not None,
        }

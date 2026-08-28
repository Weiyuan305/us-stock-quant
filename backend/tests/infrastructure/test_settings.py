import json
from pathlib import Path
from traceback import format_exception

import pytest
from pydantic import SecretStr

from us_stock_quant.infrastructure.settings import ProviderSettings, ProviderSettingsError


def _assert_safe_settings_error(error: BaseException) -> None:
    rendered = "".join((str(error), repr(error), "".join(format_exception(error))))
    assert isinstance(error, ProviderSettingsError)
    assert str(error) == "provider settings are invalid"
    assert error.__cause__ is None
    assert error.__context__ is None
    assert not hasattr(error, "errors")
    assert not hasattr(error, "json")
    for forbidden in ("secret", "hidden", "api_key", "llm.example"):
        assert forbidden not in rendered


def test_settings_report_configuration_without_exposing_secret_values(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text(
        "ALPACA_API_KEY=key-value\n"
        "ALPACA_SECRET_KEY=secret-value\n"
        "SEC_USER_AGENT=Northstar test@example.com\n",
        encoding="utf-8",
    )

    settings = ProviderSettings.load(tmp_path)

    assert settings.configuration_status() == {
        "usage_tier": "personal_research",
        "alpaca": True,
        "alpaca_sip": True,
        "twelve_data": False,
        "finnhub_quotes": False,
        "massive_legacy_diagnostic": False,
        "sec": True,
    }
    assert "key-value" not in repr(settings)
    assert "secret-value" not in repr(settings)


def test_alpaca_requires_both_credentials(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("ALPACA_API_KEY=key-only\n", encoding="utf-8")

    assert ProviderSettings.load(tmp_path).configuration_status()["alpaca"] is False


def test_blank_optional_credentials_are_unconfigured(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text(
        "ALPACA_API_KEY=\nALPACA_SECRET_KEY=   \nTWELVE_DATA_API_KEY=\nSEC_USER_AGENT=   \n",
        encoding="utf-8",
    )

    assert ProviderSettings.load(tmp_path).configuration_status() == {
        "usage_tier": "personal_research",
        "alpaca": False,
        "alpaca_sip": False,
        "twelve_data": False,
        "finnhub_quotes": False,
        "massive_legacy_diagnostic": False,
        "sec": False,
    }


def test_quote_provider_settings_are_boolean_and_secret_safe() -> None:
    settings = ProviderSettings(
        finnhub_api_key=SecretStr("test-finnhub"),
        massive_api_key=SecretStr("test-massive"),
    )

    assert settings.configuration_status() == {
        "usage_tier": "personal_research",
        "alpaca": False,
        "alpaca_sip": False,
        "twelve_data": False,
        "finnhub_quotes": True,
        "massive_legacy_diagnostic": True,
        "sec": False,
    }
    assert "test-finnhub" not in repr(settings)
    assert "test-massive" not in repr(settings)


def test_news_settings_never_expose_tokens(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text(
        "ALPACA_API_KEY=alpaca-key\n"
        "ALPACA_SECRET_KEY=alpaca-secret\n"
        "SEC_USER_AGENT=Northstar test@example.com\n"
        "FINNHUB_API_KEY=finn-secret\n"
        "MARKETAUX_API_TOKEN=market-secret\n"
        "ALPHA_VANTAGE_API_KEY=alpha-secret\n"
        "NEWS_AI_BASE_URL=https://llm.example/v1\n"
        "NEWS_AI_API_KEY=model-secret\n"
        "NEWS_AI_MODEL=my-model\n",
        encoding="utf-8",
    )

    settings = ProviderSettings.load(tmp_path)

    assert settings.news_configuration_status() == {
        "alpaca": True,
        "sec": True,
        "finnhub": True,
        "marketaux": True,
        "alpha_vantage": True,
        "gdelt": True,
        "yahoo": True,
        "federal_reserve": True,
        "openfda": True,
        "ai": True,
    }
    assert "secret" not in repr(settings)
    assert "secret" not in json.dumps(settings.news_configuration_status())
    assert settings.news_ai_base_url == "https://llm.example/v1"
    assert settings.news_ai_model == "my-model"
    assert settings.news_background_enabled is True


def test_blank_news_credentials_and_strings_are_unconfigured(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text(
        "FINNHUB_API_KEY= \n"
        "MARKETAUX_API_TOKEN=\n"
        "ALPHA_VANTAGE_API_KEY=   \n"
        "NEWS_AI_BASE_URL= \n"
        "NEWS_AI_API_KEY=\n"
        "NEWS_AI_MODEL=   \n"
        "NEWS_BACKGROUND_ENABLED=false\n",
        encoding="utf-8",
    )

    settings = ProviderSettings.load(tmp_path)

    assert settings.news_configuration_status() == {
        "alpaca": False,
        "sec": False,
        "finnhub": False,
        "marketaux": False,
        "alpha_vantage": False,
        "gdelt": True,
        "yahoo": True,
        "federal_reserve": True,
        "openfda": True,
        "ai": False,
    }
    assert settings.news_ai_base_url is None
    assert settings.news_ai_model is None
    assert settings.news_background_enabled is False


@pytest.mark.parametrize(
    "value",
    [
        "relative/v1",
        "ftp://llm.example/v1",
        "https://user:password@llm.example/v1",
        "https://llm.example/v1?api_key=secret",
    ],
)
def test_news_ai_base_url_requires_safe_absolute_http_url(value: str) -> None:
    with pytest.raises(ProviderSettingsError):
        ProviderSettings(news_ai_base_url=value)


def test_invalid_news_ai_url_error_does_not_echo_credentials_from_direct_construction() -> None:
    unsafe_url = "".join(("https://user:", "secret", "@llm.example/v1?", "api_key=hidden"))

    with pytest.raises(ProviderSettingsError) as captured:
        ProviderSettings(news_ai_base_url=unsafe_url)

    _assert_safe_settings_error(captured.value)


def test_invalid_news_ai_url_error_does_not_echo_credentials_from_env_load(
    tmp_path: Path,
) -> None:
    unsafe_url = "".join(("https://user:", "secret", "@llm.example/v1?", "api_key=hidden"))
    (tmp_path / ".env").write_text(f"NEWS_AI_BASE_URL={unsafe_url}\n", encoding="utf-8")

    with pytest.raises(ProviderSettingsError) as captured:
        ProviderSettings.load(tmp_path)

    _assert_safe_settings_error(captured.value)


def test_news_ai_base_url_is_normalized() -> None:
    settings = ProviderSettings(news_ai_base_url=" HTTPS://LLM.EXAMPLE:443/v1 ")

    assert settings.news_ai_base_url == "https://llm.example/v1"

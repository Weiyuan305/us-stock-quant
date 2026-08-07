from pathlib import Path

from us_stock_quant.infrastructure.settings import ProviderSettings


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
        "twelve_data": False,
        "sec": True,
    }
    assert "key-value" not in repr(settings)
    assert "secret-value" not in repr(settings)


def test_alpaca_requires_both_credentials(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("ALPACA_API_KEY=key-only\n", encoding="utf-8")

    assert ProviderSettings.load(tmp_path).configuration_status()["alpaca"] is False


def test_blank_optional_credentials_are_unconfigured(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text(
        "ALPACA_API_KEY=\n"
        "ALPACA_SECRET_KEY=   \n"
        "TWELVE_DATA_API_KEY=\n"
        "SEC_USER_AGENT=   \n",
        encoding="utf-8",
    )

    assert ProviderSettings.load(tmp_path).configuration_status() == {
        "usage_tier": "personal_research",
        "alpaca": False,
        "twelve_data": False,
        "sec": False,
    }

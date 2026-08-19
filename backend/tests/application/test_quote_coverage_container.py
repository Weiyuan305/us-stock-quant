from pathlib import Path

from pydantic import SecretStr

from us_stock_quant.application.close_validation import CloseValidatorCascade
from us_stock_quant.application.container import Container
from us_stock_quant.infrastructure.finnhub_quote_provider import FinnhubQuoteProvider
from us_stock_quant.infrastructure.massive_eod_provider import MassiveEodProvider
from us_stock_quant.infrastructure.settings import ProviderSettings
from us_stock_quant.infrastructure.twelve_data_provider import TwelveDataProvider


def test_container_wires_free_quote_layers_without_alpaca(tmp_path: Path) -> None:
    settings = ProviderSettings(
        finnhub_api_key=SecretStr("finnhub-key"),
        twelve_data_api_key=SecretStr("twelve-key"),
        massive_api_key=SecretStr("massive-key"),
        news_background_enabled=False,
    )

    container = Container.for_demo(
        tmp_path / "runtime",
        provider_settings=settings,
        inline_runs=True,
    )
    try:
        assert container.quote_hub.primary is None
        assert isinstance(container.quote_hub.secondary, FinnhubQuoteProvider)
        assert isinstance(container.quote_hub.fallback, TwelveDataProvider)
        validator = container.live_publication.coordinator.close_validator
        assert isinstance(validator, CloseValidatorCascade)
        assert [name for name, _provider in validator.providers] == [
            "massive",
            "twelve-data",
        ]
        assert isinstance(validator.providers[0][1], MassiveEodProvider)
        assert isinstance(validator.providers[1][1], TwelveDataProvider)
        assert container.realtime_enabled is True
    finally:
        container.close()


def test_container_keeps_twelve_out_of_streaming_role(tmp_path: Path) -> None:
    settings = ProviderSettings(
        twelve_data_api_key=SecretStr("twelve-key"),
        news_background_enabled=False,
    )

    container = Container.for_demo(
        tmp_path / "runtime",
        provider_settings=settings,
        inline_runs=True,
    )
    try:
        assert container.quote_hub.primary is None
        assert container.quote_hub.secondary is None
        assert isinstance(container.quote_hub.fallback, TwelveDataProvider)
        assert container.realtime_enabled is False
    finally:
        container.close()

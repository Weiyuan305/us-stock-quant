from pathlib import Path

import pytest
from pydantic import SecretStr

from us_stock_quant.application.container import Container
from us_stock_quant.infrastructure.alpaca_news_provider import AlpacaNewsProvider
from us_stock_quant.infrastructure.finnhub_quote_provider import FinnhubQuoteProvider
from us_stock_quant.infrastructure.provider_errors import ProviderError
from us_stock_quant.infrastructure.settings import ProviderSettings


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
        assert container.quote_hub.fallback is None
        coordinator = container.live_publication.coordinator
        assert not hasattr(coordinator, "close_validator")
        with pytest.raises(ProviderError, match="requires Alpaca SIP and Massive"):
            coordinator.market_data.build()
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
        assert container.quote_hub.fallback is None
        assert container.quote_hub.provider_assignments()["twelve-data"] == ()
        assert container.realtime_enabled is False
    finally:
        container.close()


def test_alpaca_quote_stream_keeps_news_rest_but_disables_news_websocket(
    tmp_path: Path,
) -> None:
    settings = ProviderSettings(
        alpaca_api_key=SecretStr("alpaca-key"),
        alpaca_secret_key=SecretStr("alpaca-secret"),
        news_background_enabled=False,
    )

    container = Container.for_demo(
        tmp_path / "runtime",
        provider_settings=settings,
        inline_runs=True,
    )
    try:
        assert container.quote_hub.primary is not None
        assert container.news_scheduler.stream_provider is None
        assert any(isinstance(item, AlpacaNewsProvider) for item in container.news_resources)
    finally:
        container.close()

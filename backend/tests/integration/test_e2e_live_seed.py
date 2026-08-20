from pathlib import Path

import pytest

from us_stock_quant.application.container import Container
from us_stock_quant.domain.models import DataMode
from us_stock_quant.infrastructure.federal_reserve_news_provider import (
    FederalReserveNewsProvider,
)
from us_stock_quant.infrastructure.gdelt_news_provider import GdeltNewsProvider
from us_stock_quant.infrastructure.openfda_news_provider import OpenFdaNewsProvider
from us_stock_quant.infrastructure.yahoo_news_provider import YahooNewsProvider
from us_stock_quant.testing.e2e_seed import seed_e2e_live


def test_e2e_seed_creates_complete_live_product_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_root = Path(__file__).parents[3]
    runtime = tmp_path / "e2e-runtime"
    unexpected_live_fetches: list[str] = []

    def reject_live_fetch(provider: object, *_args: object, **_kwargs: object) -> None:
        unexpected_live_fetches.append(type(provider).__name__)
        raise AssertionError("the deterministic E2E seed must not fetch live news")

    for provider_type in (
        GdeltNewsProvider,
        YahooNewsProvider,
        FederalReserveNewsProvider,
        OpenFdaNewsProvider,
    ):
        monkeypatch.setattr(provider_type, "fetch", reject_live_fetch)

    seed_e2e_live(runtime, project_root)
    assert unexpected_live_fetches == []

    container = Container.for_demo(runtime, project_root=project_root, inline_runs=True)
    try:
        status = container.data.status(DataMode.LIVE)
        screening = container.screenings.latest(DataMode.LIVE)
        events = container.news.list_events(mode=DataMode.LIVE, limit=20)
        assert status["mode"] == "live"
        assert status["symbol_count"] == 60
        assert len(screening["rows"]) == 60
        assert len(events["items"]) == 6
        assert all("[演示]" not in item["title"] for item in events["items"])
    finally:
        container.close()

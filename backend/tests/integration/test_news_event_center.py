from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import inspect

from us_stock_quant.application.container import Container
from us_stock_quant.application.news_ingestion import NewsRunCoordinator
from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.news import (
    NewsFetchPage,
    NewsRunStatus,
    ProviderNewsItem,
)
from us_stock_quant.infrastructure.news_provider_base import (
    NEWS_PROVIDER_CAPABILITIES,
    NewsProviderRegistry,
)
from us_stock_quant.infrastructure.news_repositories import (
    NewsUniverseSnapshotRecord,
    UniverseSymbolRecord,
)
from us_stock_quant.infrastructure.provider_errors import ProviderError
from us_stock_quant.infrastructure.settings import ProviderSettings

NOW = datetime(2026, 8, 10, 15, tzinfo=UTC)


def _offline_settings() -> ProviderSettings:
    """Keep integration acceptance independent from developer machines and secrets."""

    return ProviderSettings(
        alpaca_api_key=None,
        alpaca_secret_key=None,
        twelve_data_api_key=None,
        sec_user_agent=None,
        finnhub_api_key=None,
        marketaux_api_token=None,
        alpha_vantage_api_key=None,
        news_ai_base_url=None,
        news_ai_api_key=None,
        news_ai_model=None,
        news_background_enabled=False,
    )


class _Provider:
    def __init__(self, name: str, pages: list[NewsFetchPage | ProviderError]) -> None:
        self.name = name
        self.capabilities = NEWS_PROVIDER_CAPABILITIES[name]
        self.pages = pages

    def probe(self):  # pragma: no cover - orchestration must not probe during a run
        raise AssertionError("news runs must not perform provider probes")

    def fetch(self, request):  # type: ignore[no-untyped-def]
        del request
        if not self.pages:
            raise AssertionError(f"unexpected fetch for {self.name}")
        page = self.pages.pop(0)
        if isinstance(page, ProviderError):
            raise page
        return page


def _page(
    *items: ProviderNewsItem,
    covered: tuple[str, ...] = (),
) -> NewsFetchPage:
    return NewsFetchPage(
        items=items,
        next_cursor=None,
        request_count=1,
        exhausted=True,
        covered_symbols=covered,
    )


def _item(provider: str, ticker: str = "AAPL") -> ProviderNewsItem:
    return ProviderNewsItem(
        provider=provider,
        provider_item_id=f"{provider}-acceptance-1",
        source_name=provider.upper(),
        url=f"https://news.example/{provider}/acceptance-1",
        title=f"{ticker} releases a product update",
        excerpt="A bounded source excerpt for offline integration acceptance.",
        published_at=NOW - timedelta(minutes=30),
        fetched_at=NOW,
        symbols=(ticker,),
        metadata={},
    )


def _persist_live_universe(container: Container, tickers: tuple[str, ...]) -> None:
    container.news_repository.add_universe_snapshot(
        NewsUniverseSnapshotRecord(
            id="news-universe-live-acceptance",
            screening_id=None,
            market_snapshot_id=None,
            mode=DataMode.LIVE,
            source_state="previous_success",
            identities=tuple(
                UniverseSymbolRecord(
                    ticker=ticker,
                    name=f"{ticker} Incorporated",
                    sector="Technology",
                    cik=None,
                    rank=index,
                    is_top30=True,
                    is_holding=index == 1,
                )
                for index, ticker in enumerate(tickers, start=1)
            ),
            created_at=NOW,
        )
    )


def _install_registry(
    container: Container,
    providers: tuple[_Provider, ...],
    *,
    now: datetime = NOW,
) -> None:
    registry = NewsProviderRegistry(providers)
    container.news.registry = registry
    container.news.clock = lambda: now
    container.news.coordinator = NewsRunCoordinator(
        container.news.universes,
        container.news_repository,
        registry,
        clock=lambda: now,
    )


def test_offline_demo_exposes_six_filterable_events_and_auditable_detail(
    tmp_path: Path,
) -> None:
    container = Container.for_demo(
        tmp_path,
        inline_runs=True,
        provider_settings=_offline_settings(),
    )
    try:
        result = container.news.refresh(mode=DataMode.DEMO, providers=("demo",))
        all_events = container.news.list_events(mode=DataMode.DEMO, limit=50)

        assert result.status is NewsRunStatus.SUCCEEDED
        assert len(all_events["items"]) == 6
        assert (
            container.news.list_events(
                mode=DataMode.DEMO,
                official_only=True,
                limit=50,
            )["items"]
            == []
        )

        aapl = next(
            event
            for event in all_events["items"]
            if any(symbol["ticker"] == "AAPL" for symbol in event["symbols"])
        )
        detail = container.news.event_detail(aapl["id"], mode=DataMode.DEMO)
        assert detail is not None
        assert detail["sources"]
        assert detail["versions"]
        assert any(symbol["ticker"] == "AAPL" for symbol in detail["symbols"])
    finally:
        container.close()


def test_three_source_failure_preserves_the_previous_live_event_cache(
    tmp_path: Path,
) -> None:
    container = Container.for_demo(
        tmp_path,
        inline_runs=True,
        provider_settings=_offline_settings(),
    )
    try:
        _persist_live_universe(container, ("AAPL",))
        _install_registry(container, (_Provider("gdelt", [_page(_item("gdelt"))]),))
        seeded = container.news.refresh(
            mode=DataMode.LIVE,
            providers=("gdelt",),
            slot="acceptance-seed",
        )
        before = container.news.list_events(mode=DataMode.LIVE, limit=50)["items"]
        assert seeded.status is NewsRunStatus.SUCCEEDED
        assert len(before) == 1
        detail_before = container.news.event_detail(before[0]["id"], mode=DataMode.LIVE)
        assert detail_before is not None
        assert detail_before["sources"]
        assert detail_before["versions"]
        assert detail_before["symbols"]

        failure = ProviderError("offline source unavailable", retryable=False)
        _install_registry(
            container,
            (
                _Provider("sec", [failure]),
                _Provider("gdelt", [failure]),
                _Provider("yahoo", [failure]),
            ),
            now=NOW + timedelta(hours=1),
        )
        failed_refresh = container.news.refresh(
            mode=DataMode.LIVE,
            providers=("sec", "gdelt", "yahoo"),
            slot="acceptance-three-source-failure",
        )
        after = container.news.list_events(mode=DataMode.LIVE, limit=50)["items"]
        detail_after = container.news.event_detail(after[0]["id"], mode=DataMode.LIVE)
        status = container.news.status(DataMode.LIVE)

        assert failed_refresh.status is NewsRunStatus.PARTIAL
        assert failed_refresh.provider_statuses == {
            "sec": "unavailable",
            "gdelt": "unavailable",
            "yahoo": "unavailable",
        }
        assert after == before
        assert detail_after == detail_before
        assert status["event_count"] == 1
        assert status["last_successful_snapshot"] is not None
    finally:
        container.close()


def test_checked_coverage_with_zero_news_is_a_successful_empty_result(
    tmp_path: Path,
) -> None:
    container = Container.for_demo(
        tmp_path,
        inline_runs=True,
        provider_settings=_offline_settings(),
    )
    try:
        tickers = ("AAPL", "MSFT")
        _persist_live_universe(container, tickers)
        _install_registry(container, (_Provider("yahoo", [_page(covered=tickers)]),))

        result = container.news.refresh(
            mode=DataMode.LIVE,
            providers=("yahoo",),
            slot="acceptance-checked-zero-news",
        )
        status = container.news.status(DataMode.LIVE)

        assert result.status is NewsRunStatus.SUCCEEDED
        assert container.news.list_events(mode=DataMode.LIVE, limit=50)["items"] == []
        assert status["event_count"] == 0
        assert status["coverage"] == {
            "universe_count": 2,
            "symbols_checked": 2,
            "symbols_pending": 0,
        }
    finally:
        container.close()


def test_news_refresh_cannot_mutate_quant_research_portfolio_signals_or_orders(
    tmp_path: Path,
) -> None:
    container = Container.for_demo(
        tmp_path,
        inline_runs=True,
        provider_settings=_offline_settings(),
    )
    try:
        container.data.ensure_demo()
        screening = container.screenings.create(DataMode.DEMO)
        portfolio = container.portfolios.import_portfolio(
            "Acceptance Portfolio",
            [{"ticker": "AAPL", "shares": 10.0, "cost_basis": 180.0}],
            mode=DataMode.DEMO,
        )
        container.research.create_factor_study("momentum", mode=DataMode.DEMO)
        container.research.create_signals(DataMode.DEMO)
        ticker = screening["rows"][0]["ticker"]
        before = {
            "screening": container.screenings.latest_existing(DataMode.DEMO),
            "factors": container.stocks.factors(ticker, DataMode.DEMO),
            "portfolio": container.portfolios.default(),
            "portfolio_analysis": container.portfolios.analysis(portfolio["id"]),
            "factor_studies": container.research.factor_studies(),
            "signals": container.research.signals(),
        }

        result = container.news.refresh(mode=DataMode.DEMO, providers=("demo",))

        after = {
            "screening": container.screenings.latest_existing(DataMode.DEMO),
            "factors": container.stocks.factors(ticker, DataMode.DEMO),
            "portfolio": container.portfolios.default(),
            "portfolio_analysis": container.portfolios.analysis(portfolio["id"]),
            "factor_studies": container.research.factor_studies(),
            "signals": container.research.signals(),
        }
        table_names = set(inspect(container.database.engine).get_table_names())

        assert result.event_count == 6
        assert after == before
        assert "orders" not in table_names
        assert not hasattr(container.news, "create_order")
        assert not hasattr(container.news, "submit_order")
    finally:
        container.close()

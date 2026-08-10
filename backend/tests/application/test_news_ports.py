import inspect
from datetime import UTC, datetime
from typing import get_type_hints

from us_stock_quant.application.news_ports import NewsAnalyzer, NewsProvider
from us_stock_quant.domain.news import (
    NewsAnalysis,
    NewsEventType,
    NewsEventVersion,
    NewsFetchPage,
    NewsFetchRequest,
    NewsImportance,
    NewsUniverseIdentity,
)

NOW = datetime(2026, 8, 7, 12, tzinfo=UTC)


def test_fetch_request_and_page_are_immutable_contract_values() -> None:
    request = NewsFetchRequest(
        since=NOW,
        until=NOW,
        universe=(NewsUniverseIdentity("brk.b", "Berkshire Hathaway"),),
        cursor=None,
        limit=50,
        scope="all",
    )
    page = NewsFetchPage(items=(), next_cursor=None, request_count=0, exhausted=True)

    assert request.universe[0].ticker == "BRK-B"
    assert request.scope == "all"
    assert page.rejected == ()


def test_news_fetch_page_normalizes_unique_covered_symbols() -> None:
    page = NewsFetchPage(
        items=(),
        next_cursor=None,
        request_count=0,
        exhausted=True,
        covered_symbols=("aapl", "BRK.B", "AAPL"),
    )

    assert page.covered_symbols == ("AAPL", "BRK-B")


def test_event_and_analysis_contracts_validate_scores_versions_and_timestamps() -> None:
    event = NewsEventVersion(
        id="event-1",
        cluster_id="cluster-1",
        version=1,
        title="Apple files report",
        summary=None,
        event_type=NewsEventType.SEC_FILING,
        importance=NewsImportance.CRITICAL,
        importance_score=100,
        importance_contributions=(),
        official=True,
        conflicting_sources=False,
        low_confidence=False,
        published_at=NOW,
        first_seen_at=NOW,
        last_seen_at=NOW,
        source_ids=("source-1",),
        symbols=(),
        event_at=NOW.replace(year=2027),
    )
    analysis = NewsAnalysis(
        summary_zh="苹果提交了报告。",
        confirmed_facts=("提交已经公开。",),
        impact_direction="uncertain",
        horizon="days",
        catalysts=(),
        risks=(),
        uncertainties=("等待市场解读。",),
        needs_human_review=(),
    )

    assert event.event_at == datetime(2027, 8, 7, 12, tzinfo=UTC)
    assert analysis.horizon == "days"


def test_provider_and_analyzer_protocols_expose_the_required_sync_methods() -> None:
    provider_fetch = inspect.signature(NewsProvider.fetch)
    analyzer_analyze = inspect.signature(NewsAnalyzer.analyze)

    assert list(provider_fetch.parameters) == ["self", "request"]
    assert list(inspect.signature(NewsProvider.probe).parameters) == ["self"]
    assert list(analyzer_analyze.parameters) == ["self", "event"]
    assert get_type_hints(NewsProvider.fetch)["return"] is NewsFetchPage
    assert get_type_hints(NewsAnalyzer.analyze)["return"] is NewsAnalysis

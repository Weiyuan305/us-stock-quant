from __future__ import annotations

import base64
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from us_stock_quant.domain.models import DataMode, DataState
from us_stock_quant.domain.news import (
    ImportanceContribution,
    NewsEventType,
    NewsImportance,
    NewsRunPhase,
    NewsRunStatus,
    NewsScope,
)
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.news_repositories import (
    AiAnalysisRecord,
    EventSymbolRecord,
    EventVersionRecord,
    NewsEventQuery,
    NewsRepository,
    NewsRunRecord,
    NewsRunResult,
    NewsUniverseSnapshotRecord,
    ProviderCursorRecord,
    ProviderRunRecord,
    SourceItemRecord,
    UniverseSymbolRecord,
)

NOW = datetime(2026, 8, 7, 16, tzinfo=UTC)


@pytest.fixture
def database(tmp_path: Path) -> Database:
    result = Database.from_path(tmp_path / "quant.sqlite3")
    result.initialize()
    return result


@pytest.fixture
def news_repository(database: Database) -> NewsRepository:
    return NewsRepository(database)


@pytest.fixture
def universe_record() -> NewsUniverseSnapshotRecord:
    return NewsUniverseSnapshotRecord(
        id="universe-1",
        screening_id=None,
        market_snapshot_id=None,
        mode=DataMode.LIVE,
        source_state=DataState.FRESH,
        identities=(
            UniverseSymbolRecord(
                ticker="aapl",
                name="Apple Inc.",
                sector="Technology",
                cik="0000320193",
                rank=1,
                is_top30=True,
                is_holding=True,
            ),
        ),
        created_at=NOW,
    )


@pytest.fixture
def source_record() -> SourceItemRecord:
    return SourceItemRecord(
        id="source-1",
        provider="sec",
        provider_item_id="0001",
        idempotency_key="sec:0001",
        source_name="SEC",
        canonical_url="https://www.sec.gov/example",
        title="Apple files an 8-K",
        excerpt="A normalized and bounded excerpt.",
        published_at=NOW,
        event_at=None,
        fetched_at=NOW + timedelta(minutes=1),
        content_hash="content-hash",
        is_official=True,
        metadata={"category": "filing", "entities": [{"name": "Apple Inc."}]},
    )


@pytest.fixture
def event_record() -> EventVersionRecord:
    return EventVersionRecord(
        id="event-1",
        cluster_id="cluster-1",
        version=1,
        title="Apple files an 8-K",
        summary="Audited event summary.",
        event_type=NewsEventType.SEC_FILING,
        importance=NewsImportance.HIGH,
        importance_score=75,
        importance_reasons=(ImportanceContribution("official", 30, "Official filing"),),
        official=True,
        conflicting_sources=False,
        low_confidence=False,
        published_at=NOW,
        event_at=None,
        first_seen_at=NOW,
        last_seen_at=NOW + timedelta(minutes=1),
        created_at=NOW,
        source_ids=("source-1",),
        symbols=(EventSymbolRecord("aapl", 1.0, "cik", True, True),),
    )


def test_universe_round_trip_normalizes_tickers(
    news_repository: NewsRepository,
    universe_record: NewsUniverseSnapshotRecord,
) -> None:
    assert news_repository.add_universe_snapshot(universe_record) == "universe-1"

    stored = news_repository.latest_universe(DataMode.LIVE)

    assert stored is not None
    assert stored.symbol_count == 1
    assert stored.identities[0].ticker == "AAPL"
    assert stored.created_at == NOW


def test_source_item_and_event_version_are_idempotent(
    news_repository: NewsRepository,
    source_record: SourceItemRecord,
    event_record: EventVersionRecord,
) -> None:
    first_id = news_repository.add_source_item(source_record)
    second_id = news_repository.add_source_item(source_record)
    assert first_id == second_id
    assert news_repository.add_event_version(event_record) is True
    assert news_repository.add_event_version(event_record) is False


def test_source_record_rejects_full_article_content(source_record: SourceItemRecord) -> None:
    with pytest.raises(ValueError, match="excerpt"):
        replace(source_record, excerpt="x" * 601)


def test_source_record_requires_already_normalized_metadata(
    source_record: SourceItemRecord,
) -> None:
    with pytest.raises(ValueError, match="metadata"):
        replace(source_record, metadata={"feed-category": "filing"})


def test_source_json_is_copied_on_write_and_read(
    news_repository: NewsRepository,
    source_record: SourceItemRecord,
    event_record: EventVersionRecord,
) -> None:
    metadata = source_record.metadata
    news_repository.add_source_item(source_record)
    news_repository.add_event_version(event_record)
    metadata["category"] = "mutated"

    first = news_repository.get_event(event_record.id)
    assert first is not None
    assert first.sources[0].metadata["category"] == "filing"
    first.sources[0].metadata["category"] = "also-mutated"

    second = news_repository.get_event(event_record.id)
    assert second is not None
    assert second.sources[0].metadata["category"] == "filing"


def test_event_query_uses_stable_keyset_cursor(
    news_repository: NewsRepository,
    source_record: SourceItemRecord,
) -> None:
    news_repository.add_source_item(source_record)
    for sequence in range(1, 4):
        news_repository.add_event_version(
            EventVersionRecord(
                id=f"event-{sequence}",
                cluster_id=f"cluster-{sequence}",
                version=1,
                title=f"Event {sequence}",
                summary=None,
                event_type=NewsEventType.OTHER,
                importance=NewsImportance.NORMAL,
                importance_score=10,
                importance_reasons=(),
                official=False,
                conflicting_sources=False,
                low_confidence=False,
                published_at=NOW,
                event_at=None,
                first_seen_at=NOW,
                last_seen_at=NOW,
                created_at=NOW + timedelta(minutes=sequence),
                source_ids=(source_record.id,),
                symbols=(EventSymbolRecord("aapl", 0.9, "provider_symbol", True, True),),
            )
        )

    first = news_repository.list_events(NewsEventQuery(), limit=2)
    second = news_repository.list_events(NewsEventQuery(), limit=2, cursor=first.next_cursor)

    assert [item.event.id for item in first.items] == ["event-3", "event-2"]
    assert [item.event.id for item in second.items] == ["event-1"]
    assert second.next_cursor is None


@pytest.mark.parametrize(
    "cursor",
    ["not-base64", "e30=", "eyJpZCI6ImUifQ==", "eyJjcmVhdGVkX2F0IjoxLCJpZCI6ImUifQ=="],
)
def test_event_query_rejects_invalid_cursors(news_repository: NewsRepository, cursor: str) -> None:
    with pytest.raises(ValueError, match="^invalid news cursor$"):
        news_repository.list_events(NewsEventQuery(), limit=10, cursor=cursor)


def test_event_query_rejects_duplicate_cursor_keys(news_repository: NewsRepository) -> None:
    cursor = base64.urlsafe_b64encode(
        b'{"created_at":"2026-08-07T16:00:00+00:00","id":"a","id":"b"}'
    ).decode()

    with pytest.raises(ValueError, match="^invalid news cursor$"):
        news_repository.list_events(NewsEventQuery(), limit=10, cursor=cursor)


def test_event_queries_return_newest_version_and_compose_filters(
    news_repository: NewsRepository,
    source_record: SourceItemRecord,
) -> None:
    news_repository.add_source_item(source_record)
    for version, importance in ((1, NewsImportance.NORMAL), (2, NewsImportance.CRITICAL)):
        news_repository.add_event_version(
            EventVersionRecord(
                id=f"cluster-v{version}",
                cluster_id="cluster",
                version=version,
                title=f"Version {version}",
                summary=None,
                event_type=NewsEventType.SEC_FILING,
                importance=importance,
                importance_score=100 if version == 2 else 40,
                importance_reasons=(),
                official=True,
                conflicting_sources=False,
                low_confidence=False,
                published_at=NOW,
                event_at=None,
                first_seen_at=NOW,
                last_seen_at=NOW,
                created_at=NOW + timedelta(minutes=version),
                source_ids=(source_record.id,),
                symbols=(EventSymbolRecord("AAPL", 1.0, "cik", True, True),),
            )
        )
    news_repository.add_ai_analysis(
        AiAnalysisRecord(
            id="analysis-1",
            event_id="cluster-v2",
            event_version=2,
            prompt_version="v1",
            model="test-model",
            state="succeeded",
            analysis={"summary_zh": "摘要"},
            safe_error=None,
            created_at=NOW + timedelta(minutes=3),
        )
    )

    query = NewsEventQuery(
        symbol="aapl",
        importance=NewsImportance.CRITICAL,
        event_type=NewsEventType.SEC_FILING,
        official_only=True,
        scope=NewsScope.HOLDINGS,
        ai_state="succeeded",
    )
    page = news_repository.list_events(query, limit=10)
    timeline = news_repository.ticker_timeline("aapl")

    assert [item.event.id for item in page.items] == ["cluster-v2"]
    assert [item.event.id for item in timeline.items] == ["cluster-v2"]
    assert page.items[0].sources == (source_record,)
    assert page.items[0].ai_analysis is not None
    assert news_repository.get_event("cluster-v1") is not None


def test_run_cursor_and_status_summary_round_trip(
    news_repository: NewsRepository,
    universe_record: NewsUniverseSnapshotRecord,
    source_record: SourceItemRecord,
    event_record: EventVersionRecord,
) -> None:
    news_repository.add_universe_snapshot(universe_record)
    run = NewsRunRecord(
        id="run-1",
        generic_run_id=None,
        phase=NewsRunPhase.INCREMENTAL,
        mode=DataMode.LIVE,
        slot="2026-08-07T16:00Z",
        scheduled_for=NOW,
        started_at=NOW,
        completed_at=None,
        status=NewsRunStatus.RUNNING,
        universe_id=universe_record.id,
        requested_providers=("sec",),
        source_count=0,
        event_count=0,
        symbol_count=1,
        unmatched_count=0,
        report_id=None,
        error_summary=None,
    )
    news_repository.create_run(run)
    news_repository.add_provider_run(
        ProviderRunRecord(
            run_id=run.id,
            provider="sec",
            status="succeeded",
            requests_used=1,
            items_received=1,
            items_added=1,
            symbols_polled=1,
            symbols_pending=0,
            cursor_before=None,
            cursor_after="cursor-1",
            last_success_at=NOW,
            retry_after=None,
            error=None,
        )
    )
    news_repository.finish_run(
        run.id,
        NewsRunResult(
            status=NewsRunStatus.SUCCEEDED,
            completed_at=NOW + timedelta(minutes=2),
            source_count=1,
            event_count=1,
            symbol_count=1,
            unmatched_count=0,
            report_id="report-1",
            error_summary=None,
        ),
    )
    cursor = ProviderCursorRecord(
        provider="sec",
        scope="market",
        cursor="cursor-1",
        last_success_at=NOW,
        budget_date=date(2026, 8, 7),
        requests_used=1,
        consecutive_failures=0,
        circuit_open_until=None,
        updated_at=NOW,
    )
    news_repository.upsert_cursor(cursor)
    news_repository.add_source_item(source_record)
    news_repository.add_event_version(event_record)

    assert news_repository.get_cursor("sec", "market") == cursor
    assert news_repository.list_runs(mode=DataMode.LIVE)[0].status is NewsRunStatus.SUCCEEDED
    summary = news_repository.status_summary(DataMode.LIVE)
    assert summary.latest_run is not None
    assert summary.latest_successful_run == summary.latest_run
    assert summary.latest_universe == universe_record
    assert summary.provider_results[0].provider == "sec"
    assert summary.visible_event_count == 1


def test_status_summary_is_empty_for_new_database(news_repository: NewsRepository) -> None:
    summary = news_repository.status_summary(DataMode.DEMO)

    assert summary.latest_run is None
    assert summary.latest_successful_run is None
    assert summary.latest_universe is None
    assert summary.provider_results == ()
    assert summary.visible_event_count == 0


def test_provider_run_preserves_empty_safe_error() -> None:
    record = ProviderRunRecord(
        run_id="run-1",
        provider="sec",
        status="failed",
        requests_used=1,
        items_received=0,
        items_added=0,
        symbols_polled=0,
        symbols_pending=0,
        cursor_before=None,
        cursor_after=None,
        last_success_at=None,
        retry_after=None,
        error={},
    )

    assert record.error == {}


def test_create_and_finish_run_enforce_state_transitions(
    news_repository: NewsRepository,
    universe_record: NewsUniverseSnapshotRecord,
) -> None:
    news_repository.add_universe_snapshot(universe_record)
    terminal = NewsRunRecord(
        id="terminal",
        generic_run_id=None,
        phase=NewsRunPhase.FIXED,
        mode=DataMode.LIVE,
        slot="fixed",
        scheduled_for=None,
        started_at=NOW,
        completed_at=NOW,
        status=NewsRunStatus.SUCCEEDED,
        universe_id=universe_record.id,
        requested_providers=(),
        source_count=0,
        event_count=0,
        symbol_count=0,
        unmatched_count=0,
        report_id=None,
        error_summary=None,
    )
    with pytest.raises(ValueError, match="running"):
        news_repository.create_run(terminal)

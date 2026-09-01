from __future__ import annotations

import base64
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.exc import IntegrityError

from us_stock_quant.domain.models import DataMode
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
    ProviderPageCommit,
    ProviderRunRecord,
    QuarantineRecord,
    SourceItemRecord,
    StreamRunCommit,
    UniverseSymbolRecord,
)
from us_stock_quant.infrastructure.orm import (
    NewsEventORM,
    NewsIngestionRunORM,
    NewsProviderCursorORM,
    NewsProviderRunItemORM,
    NewsQuarantineItemORM,
    NewsSourceItemORM,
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
        source_state="latest_screening",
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


def test_recent_ticker_evidence_returns_only_bounded_safe_fields(
    news_repository: NewsRepository,
    source_record: SourceItemRecord,
    event_record: EventVersionRecord,
) -> None:
    news_repository.add_source_item(source_record)
    news_repository.add_event_version(event_record)

    result = news_repository.recent_ticker_evidence("aapl", mode=DataMode.LIVE, limit=3)

    assert result == (
        {
            "id": "event-1",
            "title": "Apple files an 8-K",
            "event_type": "sec_filing",
            "importance": "high",
            "published_at": NOW,
            "match_basis": "cik",
            "sources": ["SEC"],
            "source_count": 1,
        },
    )
    assert "excerpt" not in result[0]
    assert "url" not in result[0]


def test_recent_ticker_evidence_batch_returns_requested_tickers(
    news_repository: NewsRepository,
    source_record: SourceItemRecord,
    event_record: EventVersionRecord,
) -> None:
    news_repository.add_source_item(source_record)
    news_repository.add_event_version(event_record)

    result = news_repository.recent_ticker_evidence_batch(
        ("msft", "aapl"),
        mode=DataMode.LIVE,
        limit=3,
    )

    assert set(result) == {"AAPL", "MSFT"}
    assert result["MSFT"] == ()
    assert result["AAPL"] == (
        {
            "id": "event-1",
            "title": "Apple files an 8-K",
            "event_type": "sec_filing",
            "importance": "high",
            "published_at": NOW,
            "match_basis": "cik",
            "sources": ["SEC"],
            "source_count": 1,
        },
    )


def test_mode_reads_exclude_a_cluster_mixed_across_versions(
    news_repository: NewsRepository,
    source_record: SourceItemRecord,
    event_record: EventVersionRecord,
) -> None:
    demo_source = replace(
        source_record,
        id="source-demo-mixed",
        provider="demo",
        provider_item_id="demo-mixed",
        idempotency_key="demo:mixed",
    )
    news_repository.add_source_item(source_record)
    news_repository.add_source_item(demo_source)
    news_repository.add_event_version(event_record)
    news_repository.add_event_version(
        replace(
            event_record,
            id="event-mixed-v2",
            version=2,
            source_ids=(demo_source.id,),
            created_at=NOW + timedelta(minutes=1),
        )
    )

    demo = news_repository.list_events(NewsEventQuery(mode=DataMode.DEMO), limit=50)
    live = news_repository.list_events(NewsEventQuery(mode=DataMode.LIVE), limit=50)

    assert demo.items == ()
    assert live.items == ()


def test_point_in_time_brief_chooses_highest_version_known_by_as_of(
    news_repository: NewsRepository,
    source_record: SourceItemRecord,
    event_record: EventVersionRecord,
) -> None:
    news_repository.add_source_item(source_record)
    news_repository.add_event_version(event_record)
    news_repository.add_event_version(
        replace(
            event_record,
            id="event-1-v2",
            version=2,
            title="Apple files an amended 8-K",
            created_at=NOW + timedelta(hours=1),
            last_seen_at=NOW + timedelta(hours=1),
        )
    )

    before = news_repository.brief_candidates(
        mode=DataMode.LIVE,
        as_of=NOW + timedelta(minutes=30),
        limit=20,
    )
    after = news_repository.brief_candidates(
        mode=DataMode.LIVE,
        as_of=NOW + timedelta(hours=2),
        limit=20,
    )

    assert [item.event.id for item in before] == ["event-1"]
    assert [item.event.id for item in after] == ["event-1-v2"]


def test_provider_page_commit_is_atomic_and_idempotent(
    news_repository: NewsRepository,
    universe_record: NewsUniverseSnapshotRecord,
    source_record: SourceItemRecord,
    event_record: EventVersionRecord,
) -> None:
    news_repository.add_universe_snapshot(universe_record)
    news_repository.create_run(
        NewsRunRecord(
            id="run-page",
            generic_run_id=None,
            phase=NewsRunPhase.INCREMENTAL,
            mode=DataMode.LIVE,
            slot="page",
            scheduled_for=NOW,
            started_at=NOW,
            completed_at=None,
            status=NewsRunStatus.RUNNING,
            universe_id=universe_record.id,
            requested_providers=("sec",),
            source_count=0,
            event_count=0,
            symbol_count=0,
            unmatched_count=0,
            report_id=None,
            error_summary=None,
        )
    )
    quarantine = QuarantineRecord(
        id="quarantine-page-1",
        run_id="run-page",
        provider="sec",
        reason="invalid_provider_item",
        safe_payload={"provider_item_id": "bad-1", "validation_fields": ["title"]},
        created_at=NOW,
    )
    cursor = ProviderCursorRecord(
        provider="sec",
        scope="market",
        cursor="page-1",
        last_success_at=NOW,
        budget_date=NOW.date(),
        requests_used=1,
        consecutive_failures=0,
        circuit_open_until=None,
        updated_at=NOW,
    )
    commit = ProviderPageCommit(
        sources=(source_record,),
        quarantines=(quarantine,),
        events=(event_record,),
        cursor=cursor,
    )

    first = news_repository.commit_provider_page(commit)
    second = news_repository.commit_provider_page(commit)

    assert (first.source_count, first.event_count) == (1, 1)
    assert (second.source_count, second.event_count) == (0, 0)
    assert news_repository.get_cursor("sec", "market") == cursor
    with news_repository.database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(NewsSourceItemORM)) == 1
        assert session.scalar(select(func.count()).select_from(NewsEventORM)) == 1
        assert session.scalar(select(func.count()).select_from(NewsQuarantineItemORM)) == 1


def test_provider_page_duplicate_allows_a_later_observation_time(
    news_repository: NewsRepository,
    source_record: SourceItemRecord,
) -> None:
    first_cursor = ProviderCursorRecord(
        provider="yahoo",
        scope="market",
        cursor="page-1",
        last_success_at=NOW,
        budget_date=NOW.date(),
        requests_used=1,
        consecutive_failures=0,
        circuit_open_until=None,
        updated_at=NOW,
    )
    first = news_repository.commit_provider_page(
        ProviderPageCommit((source_record,), (), (), first_cursor)
    )
    observed_again = replace(
        source_record, fetched_at=source_record.fetched_at + timedelta(hours=1)
    )
    second_cursor = replace(
        first_cursor,
        cursor="page-2",
        last_success_at=NOW + timedelta(hours=1),
        requests_used=2,
        updated_at=NOW + timedelta(hours=1),
    )

    second = news_repository.commit_provider_page(
        ProviderPageCommit((observed_again,), (), (), second_cursor)
    )

    assert (first.source_count, second.source_count) == (1, 0)
    assert news_repository.get_cursor("yahoo", "market") == second_cursor
    with news_repository.database.session_factory() as session:
        stored = session.scalar(select(NewsSourceItemORM))
        assert stored is not None
        assert stored.fetched_at == source_record.fetched_at.replace(tzinfo=None)


def test_provider_page_idempotency_collision_rolls_back_cursor(
    news_repository: NewsRepository,
    universe_record: NewsUniverseSnapshotRecord,
    source_record: SourceItemRecord,
    event_record: EventVersionRecord,
) -> None:
    news_repository.add_universe_snapshot(universe_record)
    news_repository.create_run(
        NewsRunRecord(
            id="run-collision",
            generic_run_id=None,
            phase=NewsRunPhase.INCREMENTAL,
            mode=DataMode.LIVE,
            slot="collision",
            scheduled_for=NOW,
            started_at=NOW,
            completed_at=None,
            status=NewsRunStatus.RUNNING,
            universe_id=universe_record.id,
            requested_providers=("sec",),
            source_count=0,
            event_count=0,
            symbol_count=0,
            unmatched_count=0,
            report_id=None,
            error_summary=None,
        )
    )
    first_cursor = ProviderCursorRecord(
        provider="sec",
        scope="market",
        cursor="page-1",
        last_success_at=NOW,
        budget_date=NOW.date(),
        requests_used=1,
        consecutive_failures=0,
        circuit_open_until=None,
        updated_at=NOW,
    )
    news_repository.commit_provider_page(
        ProviderPageCommit((source_record,), (), (event_record,), first_cursor)
    )
    collision = replace(source_record, title="Different payload with the same idempotency key")

    with pytest.raises(ValueError, match="idempotency"):
        news_repository.commit_provider_page(
            ProviderPageCommit(
                (collision,),
                (),
                (),
                replace(first_cursor, cursor="must-not-advance", requests_used=2),
            )
        )

    assert news_repository.get_cursor("sec", "market") == first_cursor
    stored = news_repository.get_event(event_record.id)
    assert stored is not None
    assert stored.sources[0].title == source_record.title


def test_provider_page_failure_rolls_back_sources_quarantine_events_and_cursor(
    news_repository: NewsRepository,
    universe_record: NewsUniverseSnapshotRecord,
    source_record: SourceItemRecord,
    event_record: EventVersionRecord,
) -> None:
    news_repository.add_universe_snapshot(universe_record)
    news_repository.create_run(
        NewsRunRecord(
            id="run-rollback",
            generic_run_id=None,
            phase=NewsRunPhase.INCREMENTAL,
            mode=DataMode.LIVE,
            slot="rollback",
            scheduled_for=NOW,
            started_at=NOW,
            completed_at=None,
            status=NewsRunStatus.RUNNING,
            universe_id=universe_record.id,
            requested_providers=("sec",),
            source_count=0,
            event_count=0,
            symbol_count=0,
            unmatched_count=0,
            report_id=None,
            error_summary=None,
        )
    )
    bad_event = replace(
        event_record,
        id="bad-event",
        cluster_id="bad-cluster",
        source_ids=("missing-source",),
    )
    commit = ProviderPageCommit(
        sources=(source_record,),
        quarantines=(
            QuarantineRecord(
                id="quarantine-rollback",
                run_id="run-rollback",
                provider="sec",
                reason="invalid_provider_item",
                safe_payload={"validation_fields": ["title"]},
                created_at=NOW,
            ),
        ),
        events=(bad_event,),
        cursor=ProviderCursorRecord(
            provider="sec",
            scope="market",
            cursor="must-not-commit",
            last_success_at=NOW,
            budget_date=NOW.date(),
            requests_used=1,
            consecutive_failures=0,
            circuit_open_until=None,
            updated_at=NOW,
        ),
    )

    with pytest.raises(IntegrityError):
        news_repository.commit_provider_page(commit)

    assert news_repository.get_cursor("sec", "market") is None
    with news_repository.database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(NewsSourceItemORM)) == 0
        assert session.scalar(select(func.count()).select_from(NewsEventORM)) == 0
        assert session.scalar(select(func.count()).select_from(NewsQuarantineItemORM)) == 0


def _stream_run_commit(
    universe: NewsUniverseSnapshotRecord,
    source: SourceItemRecord,
    event_record: EventVersionRecord,
    *,
    run_id: str = "stream-run",
    include_quarantine: bool = False,
) -> StreamRunCommit:
    stream_source = replace(
        source,
        id="stream-source",
        provider="alpaca",
        provider_item_id="stream-item",
        idempotency_key="alpaca:stream-item",
        source_name="Alpaca",
    )
    stream_event = replace(
        event_record,
        id="stream-event",
        cluster_id="stream-cluster",
        source_ids=(stream_source.id,),
    )
    run = NewsRunRecord(
        id=run_id,
        generic_run_id=None,
        phase=NewsRunPhase.INCREMENTAL,
        mode=DataMode.LIVE,
        slot="alpaca-stream",
        scheduled_for=NOW,
        started_at=NOW,
        completed_at=None,
        status=NewsRunStatus.RUNNING,
        universe_id=universe.id,
        requested_providers=("alpaca",),
        source_count=99,
        event_count=99,
        symbol_count=1,
        unmatched_count=0,
        report_id=None,
        error_summary=None,
    )
    cursor = ProviderCursorRecord(
        provider="alpaca",
        scope="stream",
        cursor=NOW.isoformat(),
        last_success_at=NOW,
        budget_date=None,
        requests_used=0,
        consecutive_failures=0,
        circuit_open_until=None,
        updated_at=NOW,
    )
    provider_run = ProviderRunRecord(
        run_id=run_id,
        provider="alpaca",
        status="succeeded",
        requests_used=0,
        items_received=1,
        items_added=99,
        symbols_polled=1,
        symbols_pending=0,
        cursor_before=None,
        cursor_after=cursor.cursor,
        last_success_at=NOW,
        retry_after=None,
        error=None,
    )
    terminal = NewsRunResult(
        status=NewsRunStatus.SUCCEEDED,
        completed_at=NOW + timedelta(seconds=1),
        source_count=99,
        event_count=99,
        symbol_count=1,
        unmatched_count=0,
        report_id=None,
        error_summary=None,
    )
    quarantines = (
        (
            QuarantineRecord(
                id=f"{run_id}-quarantine",
                run_id=run_id,
                provider="alpaca",
                reason="invalid_provider_item",
                safe_payload={"validation_fields": ["title"]},
                created_at=NOW,
            ),
        )
        if include_quarantine
        else ()
    )
    return StreamRunCommit(
        run=run,
        page=ProviderPageCommit((stream_source,), quarantines, (stream_event,), cursor),
        provider_run=provider_run,
        result=terminal,
    )


def _assert_no_stream_transaction_rows(news_repository: NewsRepository) -> None:
    assert news_repository.get_cursor("alpaca", "stream") is None
    with news_repository.database.session_factory() as session:
        for model in (
            NewsIngestionRunORM,
            NewsProviderRunItemORM,
            NewsSourceItemORM,
            NewsEventORM,
            NewsQuarantineItemORM,
            NewsProviderCursorORM,
        ):
            assert session.scalar(select(func.count()).select_from(model)) == 0


def test_stream_run_commit_is_atomic_and_uses_actual_insert_counts(
    news_repository: NewsRepository,
    universe_record: NewsUniverseSnapshotRecord,
    source_record: SourceItemRecord,
    event_record: EventVersionRecord,
) -> None:
    news_repository.add_universe_snapshot(universe_record)
    command = _stream_run_commit(universe_record, source_record, event_record)

    inserted = news_repository.commit_stream_run(command)

    assert (inserted.source_count, inserted.event_count) == (1, 1)
    summary = news_repository.status_summary(DataMode.LIVE)
    assert summary.latest_run is not None
    assert summary.latest_run.status is NewsRunStatus.SUCCEEDED
    assert (summary.latest_run.source_count, summary.latest_run.event_count) == (1, 1)
    assert len(summary.provider_results) == 1
    assert summary.provider_results[0].items_added == 1

    duplicate = replace(
        command,
        run=replace(command.run, id="stream-run-duplicate"),
        provider_run=replace(command.provider_run, run_id="stream-run-duplicate"),
    )
    duplicate_result = news_repository.commit_stream_run(duplicate)
    assert (duplicate_result.source_count, duplicate_result.event_count) == (0, 0)
    duplicate_summary = news_repository.status_summary(DataMode.LIVE)
    assert duplicate_summary.latest_run is not None
    assert duplicate_summary.latest_run.source_count == 0
    assert duplicate_summary.provider_results[0].items_added == 0


@pytest.mark.parametrize("failure_point", ["provider_audit", "terminal_update"])
def test_stream_run_late_audit_failure_rolls_back_everything(
    news_repository: NewsRepository,
    universe_record: NewsUniverseSnapshotRecord,
    source_record: SourceItemRecord,
    event_record: EventVersionRecord,
    failure_point: str,
) -> None:
    news_repository.add_universe_snapshot(universe_record)
    command = _stream_run_commit(
        universe_record,
        source_record,
        event_record,
        include_quarantine=True,
    )

    def fail_late_write(
        _connection, _cursor, statement, _parameters, _context, _executemany
    ) -> None:  # type: ignore[no-untyped-def]
        normalized = statement.strip().upper()
        if failure_point == "provider_audit" and normalized.startswith(
            "INSERT INTO NEWS_PROVIDER_RUN_ITEMS"
        ):
            raise RuntimeError("provider audit insert failed")
        if failure_point == "terminal_update" and normalized.startswith(
            "UPDATE NEWS_INGESTION_RUNS"
        ):
            raise RuntimeError("terminal update failed")

    event.listen(news_repository.database.engine, "before_cursor_execute", fail_late_write)
    try:
        with pytest.raises(RuntimeError, match="failed"):
            news_repository.commit_stream_run(command)
    finally:
        event.remove(news_repository.database.engine, "before_cursor_execute", fail_late_write)

    _assert_no_stream_transaction_rows(news_repository)


def test_latest_event_candidates_returns_only_latest_bounded_window(
    news_repository: NewsRepository,
    source_record: SourceItemRecord,
) -> None:
    news_repository.add_source_item(source_record)
    for version in (1, 2):
        news_repository.add_event_version(
            EventVersionRecord(
                id=f"cluster-v{version}",
                cluster_id="cluster",
                version=version,
                title=f"Version {version}",
                summary=None,
                event_type=NewsEventType.OTHER,
                importance=NewsImportance.NORMAL,
                importance_score=10,
                importance_reasons=(),
                official=False,
                conflicting_sources=False,
                low_confidence=False,
                published_at=NOW - timedelta(hours=version),
                event_at=None,
                first_seen_at=NOW - timedelta(hours=2),
                last_seen_at=NOW,
                created_at=NOW + timedelta(minutes=version),
                source_ids=(source_record.id,),
                symbols=(EventSymbolRecord("AAPL", 1.0, "provider_symbol", True, True),),
            )
        )

    candidates = news_repository.latest_event_candidates(
        since=NOW - timedelta(hours=3), until=NOW, limit=5000
    )

    assert [item.event.id for item in candidates] == ["cluster-v2"]
    with pytest.raises(ValueError, match="limit"):
        news_repository.latest_event_candidates(since=NOW, until=NOW, limit=5001)


def test_latest_event_candidates_use_recent_associated_source_evidence_at_36h_boundary(
    news_repository: NewsRepository,
    source_record: SourceItemRecord,
) -> None:
    since = NOW - timedelta(hours=36)
    old_source = replace(
        source_record,
        id="old-source",
        provider_item_id="old",
        idempotency_key="sec:old",
        published_at=since - timedelta(hours=12),
        fetched_at=since - timedelta(hours=11),
    )
    boundary_source = replace(
        source_record,
        id="boundary-source",
        provider="gdelt",
        provider_item_id="boundary",
        idempotency_key="gdelt:boundary",
        canonical_url="https://example.test/boundary",
        published_at=since,
        fetched_at=since,
    )
    stale_source = replace(
        source_record,
        id="stale-source",
        provider="yahoo",
        provider_item_id="stale",
        idempotency_key="yahoo:stale",
        canonical_url="https://example.test/stale",
        published_at=since - timedelta(microseconds=1),
        fetched_at=since - timedelta(microseconds=1),
    )
    for source in (old_source, boundary_source, stale_source):
        news_repository.add_source_item(source)
    recent_event = EventVersionRecord(
        id="recent-association-v2",
        cluster_id="recent-association",
        version=1,
        title="Recent associated source",
        summary=None,
        event_type=NewsEventType.OTHER,
        importance=NewsImportance.NORMAL,
        importance_score=10,
        importance_reasons=(),
        official=False,
        conflicting_sources=False,
        low_confidence=False,
        published_at=old_source.published_at,
        event_at=None,
        first_seen_at=old_source.published_at,
        last_seen_at=old_source.fetched_at,
        created_at=NOW,
        source_ids=(old_source.id, boundary_source.id),
        symbols=(EventSymbolRecord("AAPL", 1.0, "provider_symbol", True, True),),
    )
    stale_event = replace(
        recent_event,
        id="stale-association-v1",
        cluster_id="stale-association",
        source_ids=(stale_source.id,),
    )
    news_repository.add_event_version(recent_event)
    news_repository.add_event_version(stale_event)

    candidates = news_repository.latest_event_candidates(since=since, until=NOW)

    assert [candidate.event.id for candidate in candidates] == [recent_event.id]


def test_event_record_requires_a_source(event_record: EventVersionRecord) -> None:
    with pytest.raises(ValueError, match="^news event requires at least one source$"):
        replace(event_record, source_ids=())


def test_event_fk_failure_does_not_create_a_visible_event(
    news_repository: NewsRepository,
    event_record: EventVersionRecord,
) -> None:
    missing_source_event = replace(
        event_record,
        id="event-missing-source",
        cluster_id="cluster-missing-source",
        source_ids=("missing-source",),
    )

    with pytest.raises(IntegrityError):
        news_repository.add_event_version(missing_source_event)

    assert news_repository.get_event(missing_source_event.id) is None
    assert news_repository.list_events(NewsEventQuery(), limit=10).items == ()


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


def test_live_holding_scope_and_payload_follow_the_latest_universe(
    news_repository: NewsRepository,
    universe_record: NewsUniverseSnapshotRecord,
    source_record: SourceItemRecord,
    event_record: EventVersionRecord,
) -> None:
    news_repository.add_universe_snapshot(
        replace(
            universe_record,
            id="universe-before-holding",
            identities=(replace(universe_record.identities[0], is_holding=False),),
        )
    )
    news_repository.add_source_item(source_record)
    news_repository.add_event_version(
        replace(
            event_record,
            symbols=(replace(event_record.symbols[0], is_holding=False),),
        )
    )
    news_repository.add_universe_snapshot(
        replace(
            universe_record,
            id="universe-after-holding",
            created_at=NOW + timedelta(minutes=5),
        )
    )

    page = news_repository.list_events(
        NewsEventQuery(mode=DataMode.LIVE, scope=NewsScope.HOLDINGS),
        limit=10,
    )
    detail = news_repository.get_event_detail(event_record.id, mode=DataMode.LIVE)

    assert [item.event.id for item in page.items] == [event_record.id]
    assert page.items[0].event.symbols[0].is_holding is True
    assert detail is not None
    assert detail.current.event.symbols[0].is_holding is True


def test_ai_analysis_requires_matching_event_version(
    news_repository: NewsRepository,
    source_record: SourceItemRecord,
    event_record: EventVersionRecord,
) -> None:
    news_repository.add_source_item(source_record)
    news_repository.add_event_version(event_record)
    mismatch = AiAnalysisRecord(
        id="analysis-mismatch",
        event_id=event_record.id,
        event_version=2,
        prompt_version="v1",
        model="test-model",
        state="failed",
        analysis={},
        safe_error={"code": "version_mismatch"},
        created_at=NOW,
    )

    with pytest.raises(IntegrityError):
        news_repository.add_ai_analysis(mismatch)

    matching = replace(mismatch, id="analysis-match", event_version=1)
    assert news_repository.add_ai_analysis(matching) is True
    stored = news_repository.get_event(event_record.id)
    assert stored is not None
    assert stored.ai_analysis == matching


def test_ai_analysis_tuple_lookup_returns_exact_version_prompt_and_model(
    news_repository: NewsRepository,
    source_record: SourceItemRecord,
    event_record: EventVersionRecord,
) -> None:
    news_repository.add_source_item(source_record)
    news_repository.add_event_version(event_record)
    expected = AiAnalysisRecord(
        id="analysis-tuple",
        event_id=event_record.id,
        event_version=event_record.version,
        prompt_version="news-v1",
        model="model-a",
        state="succeeded",
        analysis={"summary_zh": "摘要"},
        safe_error=None,
        created_at=NOW,
    )
    assert news_repository.add_ai_analysis(expected) is True

    assert (
        news_repository.get_ai_analysis(
            event_record.id,
            event_record.version,
            expected.prompt_version,
            expected.model,
        )
        == expected
    )
    assert news_repository.get_ai_analysis(event_record.id, 2, "news-v1", "model-a") is None
    assert news_repository.get_ai_analysis(event_record.id, 1, "news-v2", "model-a") is None
    assert news_repository.get_ai_analysis(event_record.id, 1, "news-v1", "model-b") is None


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
    assert summary.latest_fixed_run is None
    assert summary.latest_universe is None
    assert summary.provider_results == ()
    assert summary.visible_event_count == 0


def test_status_summary_keeps_last_meaningful_provider_result_after_circuit_skip(
    news_repository: NewsRepository,
    universe_record: NewsUniverseSnapshotRecord,
) -> None:
    news_repository.add_universe_snapshot(universe_record)
    for run_id, started_at, run_status, provider_status, error in (
        (
            "run-failed",
            NOW,
            NewsRunStatus.FAILED,
            "failed",
            {"category": "validation", "retryable": False},
        ),
        (
            "run-circuit-skip",
            NOW + timedelta(minutes=1),
            NewsRunStatus.PARTIAL,
            "skipped",
            {"reason_code": "circuit_open"},
        ),
    ):
        news_repository.create_run(
            NewsRunRecord(
                id=run_id,
                generic_run_id=None,
                phase=NewsRunPhase.INCREMENTAL,
                mode=DataMode.LIVE,
                slot=run_id,
                scheduled_for=started_at,
                started_at=started_at,
                completed_at=None,
                status=NewsRunStatus.RUNNING,
                universe_id=universe_record.id,
                requested_providers=("yahoo",),
                source_count=0,
                event_count=0,
                symbol_count=1,
                unmatched_count=0,
                report_id=None,
                error_summary=None,
            )
        )
        news_repository.add_provider_run(
            ProviderRunRecord(
                run_id=run_id,
                provider="yahoo",
                status=provider_status,
                requests_used=0,
                items_received=0,
                items_added=0,
                symbols_polled=0,
                symbols_pending=1,
                cursor_before=None,
                cursor_after=None,
                last_success_at=None,
                retry_after=NOW + timedelta(minutes=15),
                error=error,
            )
        )
        news_repository.finish_run(
            run_id,
            NewsRunResult(
                status=run_status,
                completed_at=started_at + timedelta(seconds=1),
                source_count=0,
                event_count=0,
                symbol_count=1,
                unmatched_count=0,
                report_id=None,
                error_summary=None,
            ),
        )

    summary = news_repository.status_summary(DataMode.LIVE)

    assert len(summary.provider_results) == 1
    assert summary.provider_results[0].status == "failed"
    assert summary.provider_results[0].error == {
        "category": "validation",
        "retryable": False,
    }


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


def _provider_record_with_error(error: dict[str, object]) -> ProviderRunRecord:
    return ProviderRunRecord(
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
        error=error,
    )


@pytest.mark.parametrize(
    "unsafe_error",
    [
        {"details": {"token": "hidden"}},
        {"details": {"body": "raw response"}},
        {"details": {"raw_payload": "raw response"}},
        {"message": "Bearer credential"},
        {"message": "Authorization: credential"},
        {"message": "api_key=credential"},
        {"message": "apikey=credential"},
        {"message": "token=credential"},
        {"message": "secret=credential"},
        {"message": "password=hidden"},
        {"message": "password: hidden"},
        {"message": "passwd=hidden"},
        {"message": "key=hidden"},
        {"message": "key: hidden"},
        {"message": "api-key=hidden"},
        {"message": "api-key: hidden"},
        {"message": "x-api-key=hidden"},
        {"message": "X-API-Key: hidden"},
        {"message": "password = hidden"},
        {"message": "Secret: hidden"},
        {"message": "FINNHUB_API_KEY=hidden"},
        {"message": "MARKETAUX_API_TOKEN=hidden"},
        {"message": "NEWS_AI_API_KEY=hidden"},
        {"message": "DB_PASSWORD=hidden"},
        {"message": "API_KEY_VALUE: hidden"},
        {"message": "clientSecret=hidden"},
        {"message": "dbPassword=hidden"},
        {"message": "refreshToken=hidden"},
        {"message": "secretKey=hidden"},
        {"message": "DBPassword: hidden"},
        {"message": "XApiKey=hidden"},
        {"message": "oauthAccessToken: hidden"},
        {"message": "apiKEY=hidden"},
        {"message": "request failed at https://api.test/path?request=1"},
        {"message": "request failed at https://api.test/path?"},
        {"message": "request failed at https://alice:hunter2@example.test/path"},
        {"message": "request failed at https://alice%40desk:hidden@example.test/path"},
        {"message": "x" * 501},
        {"details": [{"message": "x" * 500}] * 5},
        {"symbols": ("AAPL",)},
    ],
)
def test_safe_errors_reject_secrets_bodies_queries_and_oversize_values(
    unsafe_error: dict[str, object],
) -> None:
    with pytest.raises(ValueError, match="safe error"):
        _provider_record_with_error(unsafe_error)


def test_safe_error_allows_ordinary_key_and_password_prose() -> None:
    message = "The key idea is to reset your password after support confirms access."

    record = _provider_record_with_error({"message": message})

    assert record.error == {"message": message}


@pytest.mark.parametrize("message", ["monkey=value", "hockey_score=2"])
def test_safe_error_allows_unrelated_assignment_identifiers(message: str) -> None:
    record = _provider_record_with_error({"message": message})

    assert record.error == {"message": message}


@pytest.mark.parametrize(
    "factory",
    [
        lambda error: AiAnalysisRecord(
            id="analysis-1",
            event_id="event-1",
            event_version=1,
            prompt_version="v1",
            model="test-model",
            state="failed",
            analysis={},
            safe_error=error,
            created_at=NOW,
        ),
        lambda error: NewsRunRecord(
            id="run-1",
            generic_run_id=None,
            phase=NewsRunPhase.FIXED,
            mode=DataMode.LIVE,
            slot="fixed",
            scheduled_for=None,
            started_at=NOW,
            completed_at=None,
            status=NewsRunStatus.RUNNING,
            universe_id="universe-1",
            requested_providers=(),
            source_count=0,
            event_count=0,
            symbol_count=0,
            unmatched_count=0,
            report_id=None,
            error_summary=error,
        ),
        lambda error: NewsRunResult(
            status=NewsRunStatus.FAILED,
            completed_at=NOW,
            source_count=0,
            event_count=0,
            symbol_count=0,
            unmatched_count=0,
            report_id=None,
            error_summary=error,
        ),
        _provider_record_with_error,
    ],
)
def test_every_safe_error_record_uses_the_same_validation(factory) -> None:
    with pytest.raises(ValueError, match="safe error"):
        factory({"message": "token=credential"})


def test_safe_errors_round_trip_without_aliasing(
    news_repository: NewsRepository,
    universe_record: NewsUniverseSnapshotRecord,
    source_record: SourceItemRecord,
    event_record: EventVersionRecord,
) -> None:
    safe_error = {
        "category": "upstream",
        "details": {"provider": "sec", "retryable": True},
        "message": "request failed at https://api.test/path",
    }
    news_repository.add_universe_snapshot(universe_record)
    news_repository.add_source_item(source_record)
    news_repository.add_event_version(event_record)
    analysis = AiAnalysisRecord(
        id="analysis-safe-error",
        event_id=event_record.id,
        event_version=event_record.version,
        prompt_version="v1",
        model="test-model",
        state="failed",
        analysis={},
        safe_error=safe_error,
        created_at=NOW,
    )
    news_repository.add_ai_analysis(analysis)
    run = NewsRunRecord(
        id="run-safe-error",
        generic_run_id=None,
        phase=NewsRunPhase.FIXED,
        mode=DataMode.LIVE,
        slot="fixed",
        scheduled_for=None,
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
        error_summary={},
    )
    news_repository.create_run(run)
    provider_result = _provider_record_with_error(safe_error)
    provider_result = replace(provider_result, run_id=run.id)
    news_repository.add_provider_run(provider_result)
    news_repository.finish_run(
        run.id,
        NewsRunResult(
            status=NewsRunStatus.FAILED,
            completed_at=NOW + timedelta(minutes=1),
            source_count=0,
            event_count=0,
            symbol_count=1,
            unmatched_count=0,
            report_id=None,
            error_summary=safe_error,
        ),
    )
    safe_error["message"] = "mutated"

    stored_event = news_repository.get_event(event_record.id)
    assert stored_event is not None
    assert stored_event.ai_analysis is not None
    assert stored_event.ai_analysis.safe_error["message"] == (
        "request failed at https://api.test/path"
    )
    summary = news_repository.status_summary(DataMode.LIVE)
    assert summary.latest_run is not None
    assert summary.latest_run.error_summary["message"] == (
        "request failed at https://api.test/path"
    )
    assert summary.provider_results[0].error["message"] == (
        "request failed at https://api.test/path"
    )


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

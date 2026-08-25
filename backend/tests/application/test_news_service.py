from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from us_stock_quant.application.container import Container
from us_stock_quant.application.news_ingestion import NewsRunResult
from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.news import NewsRunPhase, NewsRunStatus
from us_stock_quant.infrastructure.news_repositories import (
    NewsRunRecord,
    NewsUniverseSnapshotRecord,
    ProviderCursorRecord,
    ProviderRunRecord,
    UniverseSymbolRecord,
)
from us_stock_quant.infrastructure.news_repositories import (
    NewsRunResult as RepositoryNewsRunResult,
)


def test_brief_candidates_are_point_in_time_and_read_only(tmp_path: Path) -> None:
    container = Container.for_demo(tmp_path, inline_runs=True)
    try:
        seen_at = datetime(2026, 8, 10, 12, tzinfo=UTC)
        before_seen_at = seen_at - timedelta(microseconds=1)
        container.news.clock = lambda: seen_at
        container.news.coordinator.clock = lambda: seen_at
        container.data.ensure_demo()
        container.screenings.create(DataMode.DEMO)
        container.news.refresh(mode=DataMode.DEMO, providers=("demo",))

        before = container.news.brief_candidates(
            DataMode.DEMO,
            as_of=before_seen_at,
            limit=20,
        )
        after = container.news.brief_candidates(
            DataMode.DEMO,
            as_of=seen_at,
            limit=20,
        )

        assert before == ()
        assert all(item.first_seen_at <= seen_at for item in after)
        assert after
    finally:
        container.close()


def test_news_status_does_not_probe_providers(tmp_path: Path) -> None:
    container = Container.for_demo(tmp_path, inline_runs=True)
    try:
        provider = container.news.registry.get("gdelt")
        assert provider is not None

        def forbidden_probe() -> object:
            raise AssertionError("status must not probe")

        provider.probe = forbidden_probe  # type: ignore[method-assign]
        status = container.news.status(DataMode.DEMO)
        assert len(status["sources"]) == 9
    finally:
        container.close()


def test_news_status_does_not_fabricate_upcoming_earnings_without_evidence(
    tmp_path: Path,
) -> None:
    container = Container.for_demo(tmp_path, inline_runs=True)
    try:
        status = container.news.status(DataMode.DEMO)

        assert status["upcoming_earnings"] == {
            "state": "unavailable",
            "count": 0,
            "items": [],
        }
        assert status["event_count"] == 0
    finally:
        container.close()


def test_news_status_keeps_fixed_batch_coverage_after_empty_stream_heartbeat(
    tmp_path: Path,
) -> None:
    container = Container.for_demo(tmp_path, inline_runs=True)
    fixed_at = datetime(2026, 8, 10, 12, tzinfo=UTC)
    universe_id = "live-status-fixed-coverage"
    try:
        container.news.clock = lambda: fixed_at + timedelta(minutes=10)
        container.news_repository.add_universe_snapshot(
            NewsUniverseSnapshotRecord(
                id=universe_id,
                screening_id=None,
                market_snapshot_id=None,
                mode=DataMode.LIVE,
                source_state="latest_screening",
                identities=(
                    UniverseSymbolRecord("AAPL", "Apple Inc.", None, None, 1, True, True),
                    UniverseSymbolRecord("MSFT", "Microsoft Corp.", None, None, 2, True, False),
                ),
                created_at=fixed_at - timedelta(minutes=1),
            )
        )
        heartbeat_universe_id = "live-status-heartbeat-coverage"
        container.news_repository.add_universe_snapshot(
            NewsUniverseSnapshotRecord(
                id=heartbeat_universe_id,
                screening_id=None,
                market_snapshot_id=None,
                mode=DataMode.LIVE,
                source_state="latest_screening",
                identities=(
                    UniverseSymbolRecord("AAPL", "Apple Inc.", None, None, 1, True, True),
                    UniverseSymbolRecord("MSFT", "Microsoft Corp.", None, None, 2, True, False),
                ),
                created_at=fixed_at + timedelta(minutes=4),
            )
        )
        for run_id, phase, slot, started_at, symbol_count, run_universe_id in (
            ("fixed-coverage", NewsRunPhase.FIXED, "20:00", fixed_at, 2, universe_id),
            (
                "empty-stream-heartbeat",
                NewsRunPhase.INCREMENTAL,
                "alpaca-stream",
                fixed_at + timedelta(minutes=5),
                0,
                heartbeat_universe_id,
            ),
        ):
            container.news_repository.create_run(
                NewsRunRecord(
                    id=run_id,
                    generic_run_id=None,
                    phase=phase,
                    mode=DataMode.LIVE,
                    slot=slot,
                    scheduled_for=started_at,
                    started_at=started_at,
                    completed_at=None,
                    status=NewsRunStatus.RUNNING,
                    universe_id=run_universe_id,
                    requested_providers=("alpaca",),
                    source_count=0,
                    event_count=0,
                    symbol_count=0,
                    unmatched_count=0,
                    report_id=None,
                    error_summary=None,
                )
            )
            container.news_repository.finish_run(
                run_id,
                RepositoryNewsRunResult(
                    status=NewsRunStatus.SUCCEEDED,
                    completed_at=started_at + timedelta(seconds=1),
                    source_count=0,
                    event_count=0,
                    symbol_count=symbol_count,
                    unmatched_count=0,
                    report_id=None,
                    error_summary=None,
                ),
            )

        status = container.news.status(DataMode.LIVE)

        assert status["coverage"] == {
            "universe_count": 2,
            "symbols_checked": 2,
            "symbols_pending": 0,
        }
        assert status["last_successful_snapshot"]["universe_id"] == universe_id
        assert status["stale_age_seconds"] == 599.0
    finally:
        container.close()


def test_news_status_explains_real_failure_categories_and_circuit_retry(
    tmp_path: Path,
) -> None:
    container = Container.for_demo(tmp_path, inline_runs=True)
    now = datetime(2026, 8, 11, 7, 30, tzinfo=UTC)
    retry_at = now + timedelta(minutes=15)
    providers = (
        (
            "yahoo",
            "failed",
            {"category": "validation", "retryable": False},
            "unavailable",
            "数据已获取，但内部校验或入库失败。",
        ),
        (
            "gdelt",
            "rate_limited",
            {"category": "rate_limited", "retryable": True, "status_code": 200},
            "degraded",
            "来源触发限流，系统将自动重试。",
        ),
        (
            "federal_reserve",
            "failed",
            {"category": "invalid_response", "retryable": False, "status_code": 404},
            "unavailable",
            "来源接口返回 HTTP 404。",
        ),
    )
    try:
        container.news.clock = lambda: now + timedelta(minutes=2)
        container.news_repository.add_universe_snapshot(
            NewsUniverseSnapshotRecord(
                id="live-status-universe",
                screening_id=None,
                market_snapshot_id=None,
                mode=DataMode.LIVE,
                source_state="latest_screening",
                identities=(UniverseSymbolRecord("AAPL", "Apple Inc.", None, None, 1, True, True),),
                created_at=now - timedelta(minutes=1),
            )
        )
        failed_run = NewsRunRecord(
            id="live-provider-failures",
            generic_run_id=None,
            phase=NewsRunPhase.INCREMENTAL,
            mode=DataMode.LIVE,
            slot="provider-failures",
            scheduled_for=now,
            started_at=now,
            completed_at=None,
            status=NewsRunStatus.RUNNING,
            universe_id="live-status-universe",
            requested_providers=tuple(item[0] for item in providers),
            source_count=0,
            event_count=0,
            symbol_count=1,
            unmatched_count=0,
            report_id=None,
            error_summary=None,
        )
        container.news_repository.create_run(failed_run)
        for provider, provider_status, error, _state, _message in providers:
            container.news_repository.add_provider_run(
                ProviderRunRecord(
                    run_id=failed_run.id,
                    provider=provider,
                    status=provider_status,
                    requests_used=1,
                    items_received=0,
                    items_added=0,
                    symbols_polled=0,
                    symbols_pending=1,
                    cursor_before=None,
                    cursor_after=None,
                    last_success_at=None,
                    retry_after=retry_at,
                    error=error,
                )
            )
            container.news_repository.upsert_cursor(
                ProviderCursorRecord(
                    provider=provider,
                    scope="market",
                    cursor=None,
                    last_success_at=None,
                    budget_date=now.date(),
                    requests_used=1,
                    consecutive_failures=3,
                    circuit_open_until=retry_at,
                    updated_at=now,
                )
            )
        container.news_repository.finish_run(
            failed_run.id,
            RepositoryNewsRunResult(
                status=NewsRunStatus.PARTIAL,
                completed_at=now + timedelta(seconds=1),
                source_count=0,
                event_count=0,
                symbol_count=1,
                unmatched_count=0,
                report_id=None,
                error_summary=None,
            ),
        )

        skipped_at = now + timedelta(minutes=1)
        skipped_run = NewsRunRecord(
            id="live-provider-circuit-skip",
            generic_run_id=None,
            phase=NewsRunPhase.INCREMENTAL,
            mode=DataMode.LIVE,
            slot="provider-circuit-skip",
            scheduled_for=skipped_at,
            started_at=skipped_at,
            completed_at=None,
            status=NewsRunStatus.RUNNING,
            universe_id="live-status-universe",
            requested_providers=tuple(item[0] for item in providers),
            source_count=0,
            event_count=0,
            symbol_count=1,
            unmatched_count=0,
            report_id=None,
            error_summary=None,
        )
        container.news_repository.create_run(skipped_run)
        for provider, *_rest in providers:
            container.news_repository.add_provider_run(
                ProviderRunRecord(
                    run_id=skipped_run.id,
                    provider=provider,
                    status="skipped",
                    requests_used=0,
                    items_received=0,
                    items_added=0,
                    symbols_polled=0,
                    symbols_pending=1,
                    cursor_before=None,
                    cursor_after=None,
                    last_success_at=None,
                    retry_after=retry_at,
                    error={"reason_code": "circuit_open"},
                )
            )
        container.news_repository.finish_run(
            skipped_run.id,
            RepositoryNewsRunResult(
                status=NewsRunStatus.PARTIAL,
                completed_at=skipped_at + timedelta(seconds=1),
                source_count=0,
                event_count=0,
                symbol_count=1,
                unmatched_count=0,
                report_id=None,
                error_summary=None,
            ),
        )

        sources = {
            item["provider"]: item for item in container.news.status(DataMode.LIVE)["sources"]
        }

        for provider, _provider_status, _error, state, message in providers:
            assert sources[provider]["state"] == state
            assert sources[provider]["message"] == message
            assert sources[provider]["retry_after"] == retry_at
    finally:
        container.close()


def test_news_snapshot_reports_current_holding_count(tmp_path: Path) -> None:
    container = Container.for_demo(tmp_path, inline_runs=True)
    try:
        container.news_repository.add_universe_snapshot(
            NewsUniverseSnapshotRecord(
                id="live-universe-with-holdings",
                screening_id=None,
                market_snapshot_id=None,
                mode=DataMode.LIVE,
                source_state="latest_screening",
                identities=(
                    UniverseSymbolRecord("AAPL", "Apple Inc.", None, None, 1, True, True),
                    UniverseSymbolRecord("MSFT", "Microsoft Corp.", None, None, 2, True, False),
                ),
                created_at=datetime(2026, 8, 10, 12, tzinfo=UTC),
            )
        )
        container.news.universes.holding_tickers = lambda _mode: ("AAPL", "INTC")  # type: ignore[method-assign]

        snapshot = container.news.list_events(mode=DataMode.LIVE)["snapshot"]

        assert snapshot["universe_count"] == 2
        assert snapshot["holding_count"] == 2
    finally:
        container.close()


def test_holding_refresh_uses_only_holding_scope(tmp_path: Path) -> None:
    container = Container.for_demo(tmp_path, inline_runs=True)
    captured = []

    def run(request):  # type: ignore[no-untyped-def]
        captured.append(request)
        return NewsRunResult(
            run_id="news-run-holdings",
            status=NewsRunStatus.SUCCEEDED,
            universe_id="live-universe",
            source_count=0,
            event_count=0,
            symbol_count=0,
            symbols_pending=0,
            unmatched_count=0,
            affected_symbol_count=0,
            provider_statuses={},
            analysis_event_ids=(),
        )

    try:
        container.news.coordinator.run = run  # type: ignore[method-assign]

        result = container.news.refresh_holdings(
            "portfolio-intc",
            generic_run_id="run-holding-intc",
        )

        assert result.run_id == "news-run-holdings"
        assert len(captured) == 1
        assert captured[0].scope.value == "holdings"
        assert captured[0].slot == "portfolio-portfolio-intc"
        assert captured[0].generic_run_id == "run-holding-intc"
    finally:
        container.close()


def test_closed_fixed_slot_persists_atomic_skip_without_cursor_change(tmp_path: Path) -> None:
    container = Container.for_demo(tmp_path, inline_runs=True)
    try:
        container.news.clock = lambda: datetime(2026, 8, 8, 12, tzinfo=UTC)
        result = container.news.refresh_fixed_slot(
            mode=DataMode.DEMO,
            slot="06:00",
            providers=("demo",),
        )

        assert result.status.value == "skipped"
        assert container.news_repository.get_cursor("demo", "market") is None
        runs = container.news.runs(mode=DataMode.DEMO)["items"]
        assert runs[0]["id"] == result.run_id
        assert runs[0]["status"] == "skipped"
    finally:
        container.close()


def test_incremental_refresh_preserves_each_provider_cursor_evidence(tmp_path: Path) -> None:
    container = Container.for_demo(tmp_path, inline_runs=True)
    sec_since = datetime(2026, 8, 10, 8, tzinfo=UTC)
    gdelt_since = datetime(2026, 8, 10, 9, 30, tzinfo=UTC)
    now = datetime(2026, 8, 10, 10, tzinfo=UTC)
    captured = []

    def run(request):  # type: ignore[no-untyped-def]
        captured.append(request)
        return NewsRunResult(
            run_id="news-run-per-provider-since",
            status=NewsRunStatus.SUCCEEDED,
            universe_id="live-universe",
            source_count=0,
            event_count=0,
            symbol_count=0,
            symbols_pending=0,
            unmatched_count=0,
            affected_symbol_count=0,
            provider_statuses={"sec": "succeeded", "gdelt": "succeeded"},
            analysis_event_ids=(),
        )

    try:
        for provider, since in (("sec", sec_since), ("gdelt", gdelt_since)):
            container.news_repository.upsert_cursor(
                ProviderCursorRecord(
                    provider=provider,
                    scope="market",
                    cursor=f"{provider}-cursor",
                    last_success_at=since,
                    budget_date=None,
                    requests_used=0,
                    consecutive_failures=0,
                    circuit_open_until=None,
                    updated_at=since,
                )
            )
        container.news.clock = lambda: now
        container.news.coordinator.run = run  # type: ignore[method-assign]

        container.news.refresh(
            mode=DataMode.LIVE,
            providers=("sec", "gdelt"),
            phase=NewsRunPhase.INCREMENTAL,
        )

        assert len(captured) == 1
        assert captured[0].since_for("sec") == sec_since
        assert captured[0].since_for("gdelt") == gdelt_since
    finally:
        container.close()

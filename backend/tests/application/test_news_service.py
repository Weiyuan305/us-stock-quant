from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from us_stock_quant.application.container import Container
from us_stock_quant.application.news_ingestion import NewsRunResult
from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.news import NewsRunPhase, NewsRunStatus
from us_stock_quant.infrastructure.news_repositories import (
    NewsUniverseSnapshotRecord,
    ProviderCursorRecord,
    UniverseSymbolRecord,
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

        snapshot = container.news.list_events(mode=DataMode.LIVE)["snapshot"]

        assert snapshot["universe_count"] == 2
        assert snapshot["holding_count"] == 1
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

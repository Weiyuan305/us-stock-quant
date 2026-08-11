from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select

from us_stock_quant.application.news_ingestion import (
    NewsRunCoordinator,
    NewsRunRequest,
    should_analyze,
)
from us_stock_quant.application.news_universe import EffectiveNewsUniverse
from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.news import (
    NewsEventType,
    NewsFetchPage,
    NewsImportance,
    NewsRunPhase,
    NewsRunStatus,
    NewsScope,
    NewsUniverseIdentity,
    ProviderNewsItem,
    RejectedProviderItem,
)
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.demo_news_provider import DemoNewsProvider
from us_stock_quant.infrastructure.news_provider_base import (
    NEWS_PROVIDER_CAPABILITIES,
    NewsProviderRegistry,
    ProviderBudgetPolicy,
)
from us_stock_quant.infrastructure.news_repositories import (
    EventSymbolRecord,
    EventVersionRecord,
    NewsRepository,
    NewsUniverseSnapshotRecord,
    ProviderCursorRecord,
    UniverseSymbolRecord,
)
from us_stock_quant.infrastructure.orm import NewsQuarantineItemORM
from us_stock_quant.infrastructure.provider_errors import ProviderError

NOW = datetime(2026, 8, 10, 15, tzinfo=UTC)


class _UniverseService:
    def __init__(self, universe: EffectiveNewsUniverse) -> None:
        self.universe = universe

    def resolve(self, mode: DataMode) -> EffectiveNewsUniverse:
        assert mode is self.universe.mode
        return self.universe


class _Provider:
    def __init__(
        self,
        name: str,
        pages: list[NewsFetchPage | BaseException | Callable[[], NewsFetchPage]],
    ) -> None:
        self.name = name
        self.capabilities = NEWS_PROVIDER_CAPABILITIES[name]
        self.pages = pages
        self.calls = []

    def probe(self):  # pragma: no cover - coordinator must not probe
        raise AssertionError("run orchestration must not probe providers")

    def fetch(self, request):  # type: ignore[no-untyped-def]
        self.calls.append(request)
        if not self.pages:
            raise AssertionError(f"unexpected fetch call for {self.name}")
        result = self.pages.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result() if callable(result) else result


class _BudgetAwareProvider(_Provider):
    def __init__(self, name: str, pages: list[NewsFetchPage | BaseException]) -> None:
        super().__init__(name, pages)
        self.remaining: list[int] = []

    def fetch_with_budget(self, request, *, requests_remaining: int):  # type: ignore[no-untyped-def]
        self.remaining.append(requests_remaining)
        return super().fetch(request)


def _identity(
    ticker: str,
    *,
    rank: int | None = None,
    holding: bool = False,
) -> NewsUniverseIdentity:
    return NewsUniverseIdentity(
        ticker=ticker,
        name=f"{ticker} Incorporated",
        aliases=(),
        cik=None,
        sector="Technology",
        rank=rank,
        is_top30=rank is not None and rank <= 30,
        is_holding=holding,
    )


def _universe(mode: DataMode = DataMode.LIVE) -> EffectiveNewsUniverse:
    identities = (
        _identity("AAPL", rank=1, holding=True),
        _identity("MSFT", rank=2),
        _identity("NVDA", rank=31),
    )
    return EffectiveNewsUniverse(
        snapshot_id=f"news-universe-{mode.value}-test",
        screening_id="screen-1",
        market_snapshot_id="market-1",
        mode=mode,
        source_state="latest_screening",
        identities=identities,
        created_at=NOW,
    )


def _seed_universe(repository: NewsRepository, universe: EffectiveNewsUniverse) -> None:
    repository.add_universe_snapshot(
        NewsUniverseSnapshotRecord(
            id=universe.snapshot_id,
            screening_id=None,
            market_snapshot_id=None,
            mode=universe.mode,
            source_state="latest_screening",
            identities=tuple(
                UniverseSymbolRecord(
                    item.ticker,
                    item.name,
                    item.sector,
                    item.cik,
                    item.rank,
                    item.is_top30,
                    item.is_holding,
                )
                for item in universe.identities
            ),
            created_at=universe.created_at,
        )
    )


def _item(
    provider: str,
    vendor_id: str,
    ticker: str | None = "AAPL",
    *,
    title: str = "Apple reports material results",
    url: str | None = None,
    official: bool = False,
) -> ProviderNewsItem:
    symbols = () if ticker is None else (ticker,)
    return ProviderNewsItem(
        provider=provider,
        provider_item_id=vendor_id,
        source_name=provider.upper(),
        url=url or f"https://news.example/{provider}/{vendor_id}",
        title=title,
        excerpt="A bounded excerpt.",
        published_at=NOW - timedelta(minutes=30),
        fetched_at=NOW,
        symbols=symbols,
        is_official=official,
        metadata={},
    )


def _page(
    *items: ProviderNewsItem,
    cursor: str | None = None,
    exhausted: bool = True,
    requests: int = 1,
    covered: tuple[str, ...] = (),
    rejected: tuple[RejectedProviderItem, ...] = (),
) -> NewsFetchPage:
    return NewsFetchPage(
        items=items,
        next_cursor=cursor,
        request_count=requests,
        exhausted=exhausted,
        rejected=rejected,
        covered_symbols=covered,
    )


def _request(
    *providers: str,
    mode: DataMode = DataMode.LIVE,
    phase: NewsRunPhase = NewsRunPhase.INCREMENTAL,
    slot: str = "market-2026-08-10-1500",
) -> NewsRunRequest:
    return NewsRunRequest(
        mode=mode,
        phase=phase,
        since=NOW - timedelta(hours=2),
        until=NOW,
        providers=providers,
        scope=NewsScope.ALL,
        slot=slot,
        scheduled_for=NOW,
    )


@pytest.fixture
def repository(tmp_path: Path) -> NewsRepository:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    result = NewsRepository(database)
    _seed_universe(result, _universe())
    return result


def _coordinator(
    repository: NewsRepository,
    *providers: _Provider,
    policies: dict[str, ProviderBudgetPolicy] | None = None,
    universe: EffectiveNewsUniverse | None = None,
    demo: DemoNewsProvider | None = None,
    calendar: object | None = None,
) -> NewsRunCoordinator:
    effective = universe or _universe()
    options = {"calendar": calendar} if calendar is not None else {}
    return NewsRunCoordinator(
        _UniverseService(effective),
        repository,
        NewsProviderRegistry(providers),
        demo_provider=demo,
        policies=policies,
        clock=lambda: NOW,
        **options,
    )


def test_coordinator_uses_provider_specific_since_for_each_fetch(
    repository: NewsRepository,
) -> None:
    sec = _Provider("sec", [_page()])
    gdelt = _Provider("gdelt", [_page()])
    sec_since = NOW - timedelta(hours=6)
    gdelt_since = NOW - timedelta(minutes=45)

    _coordinator(repository, sec, gdelt).run(
        NewsRunRequest(
            mode=DataMode.LIVE,
            phase=NewsRunPhase.INCREMENTAL,
            since=sec_since,
            until=NOW,
            providers=("sec", "gdelt"),
            scope=NewsScope.ALL,
            slot="incremental-per-provider",
            scheduled_for=NOW,
            provider_since={"sec": sec_since, "gdelt": gdelt_since},
        )
    )

    assert sec.calls[0].since == sec_since
    assert gdelt.calls[0].since == gdelt_since


def test_one_provider_failure_marks_partial_and_advances_only_successful_cursor(
    repository: NewsRepository,
) -> None:
    repository.upsert_cursor(
        ProviderCursorRecord(
            provider="sec",
            scope="market",
            cursor="old-sec",
            last_success_at=NOW - timedelta(days=1),
            budget_date=NOW.date(),
            requests_used=0,
            consecutive_failures=0,
            circuit_open_until=None,
            updated_at=NOW - timedelta(days=1),
        )
    )
    alpaca = _Provider("alpaca", [_page(_item("alpaca", "1"), cursor="new-alpaca")])
    sec = _Provider(
        "sec",
        [ProviderError("safe provider failure", category="invalid_response", retryable=False)],
    )
    gdelt = _Provider("gdelt", [_page(_item("gdelt", "2", ticker=None))])
    coordinator = _coordinator(repository, alpaca, sec, gdelt)

    result = coordinator.run(_request("alpaca", "sec", "gdelt"))

    assert result.status is NewsRunStatus.PARTIAL
    assert result.provider_statuses == {
        "alpaca": "succeeded",
        "sec": "failed",
        "gdelt": "succeeded",
    }
    assert repository.get_cursor("sec", "market").cursor == "old-sec"
    assert repository.get_cursor("alpaca", "market").cursor == "new-alpaca"
    assert repository.get_cursor("sec", "market").consecutive_failures == 1


def test_repeated_window_is_idempotent(repository: NewsRepository) -> None:
    first_provider = _Provider(
        "alpaca",
        [_page(_item("alpaca", "same"), cursor="done", covered=("AAPL",))],
    )
    first = _coordinator(repository, first_provider).run(_request("alpaca", slot="first"))
    second_provider = _Provider(
        "alpaca",
        [_page(_item("alpaca", "same"), cursor="done", covered=("AAPL",))],
    )
    second = _coordinator(repository, second_provider).run(_request("alpaca", slot="second"))

    assert first.source_count == 1
    assert first.event_count == 1
    assert second.source_count == 0
    assert second.event_count == 0
    assert repository.status_summary(DataMode.LIVE).visible_event_count == first.event_count


def test_provider_metadata_lists_survive_normalization_and_internal_replacement(
    repository: NewsRepository,
) -> None:
    item = replace(
        _item("marketaux", "marketaux-list-metadata"),
        metadata={"entities": ["AAPL"]},
    )

    result = _coordinator(repository, _Provider("marketaux", [_page(item)])).run(
        _request("marketaux")
    )

    assert result.status is NewsRunStatus.SUCCEEDED
    assert result.source_count == 1
    assert result.event_count == 1


def test_zero_article_check_counts_coverage_and_pending(repository: NewsRepository) -> None:
    provider = _Provider("yahoo", [_page(covered=("AAPL", "MSFT"), requests=2)])

    result = _coordinator(repository, provider).run(_request("yahoo"))

    assert result.status is NewsRunStatus.SUCCEEDED
    assert result.symbol_count == 2
    assert result.symbols_pending == 1
    summary = repository.status_summary(DataMode.LIVE)
    assert summary.provider_results[0].symbols_polled == 2
    assert summary.provider_results[0].symbols_pending == 1


def test_hybrid_market_provider_still_reports_symbol_coverage_pending(
    repository: NewsRepository,
) -> None:
    provider = _Provider("alpaca", [_page(covered=("AAPL",))])

    _coordinator(repository, provider).run(_request("alpaca"))

    provider_result = repository.status_summary(DataMode.LIVE).provider_results[0]
    assert provider_result.symbols_polled == 1
    assert provider_result.symbols_pending == 2


def test_market_wide_unmatched_news_stays_visible(repository: NewsRepository) -> None:
    provider = _Provider("gdelt", [_page(_item("gdelt", "macro", ticker=None))])

    result = _coordinator(repository, provider).run(_request("gdelt"))

    assert result.unmatched_count == 1
    assert result.affected_symbol_count == 0
    assert repository.status_summary(DataMode.LIVE).visible_event_count == 1


def test_explicit_outside_universe_symbol_is_quarantined_without_raw_payload(
    repository: NewsRepository,
) -> None:
    outside = _item(
        "alpaca",
        "outside",
        ticker="TSLA",
        title="private raw title",
        url="https://news.example/path?secret=must-not-persist",
    )

    result = _coordinator(repository, _Provider("alpaca", [_page(outside)])).run(_request("alpaca"))

    assert result.source_count == 0
    assert result.event_count == 0
    with repository.database.session_factory() as session:
        row = session.scalar(select(NewsQuarantineItemORM))
        assert row is not None
        rendered = repr(row.safe_payload_json)
        assert set(row.safe_payload_json) <= {
            "provider_item_id",
            "title_hash",
            "url_host",
            "validation_fields",
        }
        assert "private raw title" not in rendered
        assert "secret" not in rendered


def test_provider_rejections_are_quarantined(repository: NewsRepository) -> None:
    rejected = RejectedProviderItem(
        provider="alpaca",
        provider_item_id="bad-1",
        reason="invalid_provider_item",
        safe_fields={"validation_fields": ["published_at"]},
    )
    provider = _Provider("alpaca", [_page(rejected=(rejected,))])

    result = _coordinator(repository, provider).run(_request("alpaca"))

    assert result.status is NewsRunStatus.SUCCEEDED
    summary = repository.status_summary(DataMode.LIVE)
    assert summary.provider_results[0].items_received == 1
    with repository.database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(NewsQuarantineItemORM)) == 1


def test_provider_rejection_preserves_only_pre_sanitized_audit_fields(
    repository: NewsRepository,
) -> None:
    title_hash = "a" * 64
    rejected = RejectedProviderItem(
        provider="alpaca",
        provider_item_id="safe-id",
        reason="raw reason must not persist",
        safe_fields={
            "title_hash": title_hash,
            "url_host": "NEWS.EXAMPLE",
            "validation_fields": ["url", "published_at"],
        },
    )

    _coordinator(repository, _Provider("alpaca", [_page(rejected=(rejected,))])).run(
        _request("alpaca")
    )

    with repository.database.session_factory() as session:
        row = session.scalar(select(NewsQuarantineItemORM))
        assert row is not None
        assert row.reason == "provider_rejected"
    assert row.safe_payload_json == {
        "provider_item_id": "safe-id",
        "title_hash": title_hash,
        "url_host": "news.example",
        "validation_fields": ["url", "published_at"],
    }


def test_unsafe_vendor_id_is_not_persisted(repository: NewsRepository) -> None:
    unsafe = replace(_item("alpaca", "safe"), provider_item_id="Bearer private-value")

    result = _coordinator(repository, _Provider("alpaca", [_page(unsafe)])).run(_request("alpaca"))

    assert result.source_count == 1
    candidates = repository.latest_event_candidates(
        since=NOW - timedelta(hours=3), until=NOW, limit=5000
    )
    assert candidates[0].sources[0].provider_item_id is None
    assert "private-value" not in repr(candidates[0].sources[0])


def test_hostile_provider_error_is_reduced_to_fixed_safe_scalars(
    repository: NewsRepository,
) -> None:
    provider = _Provider(
        "alpaca",
        [
            ProviderError(
                "Authorization: Bearer private-value",
                category="api_key=private-value",
                retryable=False,
            )
        ],
    )

    result = _coordinator(repository, provider).run(_request("alpaca"))

    assert result.status is NewsRunStatus.FAILED
    summary = repository.status_summary(DataMode.LIVE)
    assert summary.provider_results[0].error == {
        "category": "provider_error",
        "retryable": False,
    }
    assert "private-value" not in repr(summary.provider_results[0])


def test_material_source_id_collision_quarantines_only_the_conflicting_item(
    repository: NewsRepository,
) -> None:
    original = _item("yahoo", "reused-id", title="Original Yahoo story")
    first = _coordinator(repository, _Provider("yahoo", [_page(original)])).run(
        _request("yahoo", slot="original")
    )
    assert first.status is NewsRunStatus.SUCCEEDED

    conflicting = replace(
        original,
        title="Different Yahoo story using the same vendor ID",
        published_at=original.published_at + timedelta(minutes=5),
        fetched_at=original.fetched_at + timedelta(minutes=10),
    )
    good = _item("yahoo", "new-id", title="Independent Yahoo story")

    second = _coordinator(
        repository,
        _Provider("yahoo", [_page(conflicting, good)]),
    ).run(_request("yahoo", slot="collision"))

    assert second.status is NewsRunStatus.SUCCEEDED
    assert second.source_count == 1
    assert second.event_count == 1
    assert repository.status_summary(DataMode.LIVE).visible_event_count == 2
    with repository.database.session_factory() as session:
        rows = session.scalars(select(NewsQuarantineItemORM)).all()
        assert len(rows) == 1
        assert rows[0].reason == "source_idempotency_collision"
        assert rows[0].safe_payload_json == {
            "provider_item_id": "reused-id",
            "reason_code": "material_payload_changed",
        }


def test_unconfigured_provider_is_recorded_and_success_can_coexist(
    repository: NewsRepository,
) -> None:
    alpaca = _Provider("alpaca", [_page()])

    result = _coordinator(repository, alpaca).run(_request("alpaca", "sec"))

    assert result.status is NewsRunStatus.SUCCEEDED
    assert result.provider_statuses == {"alpaca": "succeeded", "sec": "unconfigured"}


def test_all_unconfigured_without_cached_events_fails(repository: NewsRepository) -> None:
    result = _coordinator(repository).run(_request("sec"))

    assert result.status is NewsRunStatus.FAILED
    assert result.provider_statuses == {"sec": "unconfigured"}


def test_all_circuit_open_without_same_mode_cache_fails(repository: NewsRepository) -> None:
    provider = _Provider("alpaca", [_page()])
    policies = {"alpaca": ProviderBudgetPolicy.per_run("alpaca", cap=1)}
    repository.upsert_cursor(
        ProviderCursorRecord(
            provider="alpaca",
            scope="market",
            cursor="old",
            last_success_at=NOW,
            budget_date=NOW.date(),
            requests_used=0,
            consecutive_failures=0,
            circuit_open_until=NOW + timedelta(minutes=5),
            updated_at=NOW,
        )
    )

    result = _coordinator(repository, provider, policies=policies).run(_request("alpaca"))

    assert result.status is NewsRunStatus.FAILED
    assert provider.calls == []
    assert result.provider_statuses == {"alpaca": "skipped"}
    provider_result = repository.status_summary(DataMode.LIVE).provider_results[0]
    assert provider_result.error == {"reason_code": "circuit_open"}
    assert provider_result.retry_after == NOW + timedelta(minutes=5)


def test_all_circuit_open_with_same_mode_cache_is_partial(repository: NewsRepository) -> None:
    first = _Provider("alpaca", [_page(_item("alpaca", "cached"))])
    assert _coordinator(repository, first).run(_request("alpaca", slot="cached")).status is (
        NewsRunStatus.SUCCEEDED
    )
    repository.upsert_cursor(
        ProviderCursorRecord(
            provider="alpaca",
            scope="market",
            cursor="old",
            last_success_at=NOW,
            budget_date=NOW.date(),
            requests_used=1,
            consecutive_failures=3,
            circuit_open_until=NOW + timedelta(minutes=5),
            updated_at=NOW,
        )
    )
    blocked = _Provider("alpaca", [_page()])

    result = _coordinator(repository, blocked).run(_request("alpaca", slot="blocked"))

    assert result.status is NewsRunStatus.PARTIAL
    assert blocked.calls == []


def test_incremental_run_collects_when_exchange_calendar_is_closed(
    repository: NewsRepository,
) -> None:
    class _ClosedCalendar:
        def is_session(self, session_date):  # type: ignore[no-untyped-def]
            raise AssertionError("generic incremental ingestion must be calendar-independent")

    provider = _Provider("alpaca", [_page()])

    result = _coordinator(repository, provider, calendar=_ClosedCalendar()).run(_request("alpaca"))

    assert result.status is NewsRunStatus.SUCCEEDED
    assert len(provider.calls) == 1
    provider_result = repository.status_summary(DataMode.LIVE).provider_results[0]
    assert provider_result.status == "succeeded"
    assert provider_result.error is None


def test_closed_calendar_still_collects_configured_and_records_unconfigured_provider(
    repository: NewsRepository,
) -> None:
    class _ClosedCalendar:
        def is_session(self, session_date):  # type: ignore[no-untyped-def]
            raise AssertionError("generic incremental ingestion must be calendar-independent")

    configured = _Provider("alpaca", [_page()])

    result = _coordinator(repository, configured, calendar=_ClosedCalendar()).run(
        _request("alpaca", "sec")
    )

    assert result.status is NewsRunStatus.SUCCEEDED
    assert result.provider_statuses == {"alpaca": "succeeded", "sec": "unconfigured"}
    assert len(configured.calls) == 1
    provider_results = {
        item.provider: item for item in repository.status_summary(DataMode.LIVE).provider_results
    }
    assert provider_results["alpaca"].error is None
    assert provider_results["sec"].error is None


def test_exhausted_daily_budget_records_a_safe_skip_reason(
    repository: NewsRepository,
) -> None:
    provider = _Provider("marketaux", [_page()])
    repository.upsert_cursor(
        ProviderCursorRecord(
            provider="marketaux",
            scope="market",
            cursor="old",
            last_success_at=NOW,
            budget_date=NOW.date(),
            requests_used=3,
            consecutive_failures=0,
            circuit_open_until=None,
            updated_at=NOW,
        )
    )

    result = _coordinator(
        repository,
        provider,
        policies={"marketaux": ProviderBudgetPolicy.daily("marketaux", cap=3)},
    ).run(_request("marketaux"))

    assert result.status is NewsRunStatus.SKIPPED
    assert provider.calls == []
    provider_result = repository.status_summary(DataMode.LIVE).provider_results[0]
    assert provider_result.error == {"reason_code": "daily_budget_exhausted"}


def test_daily_budget_resets_and_budget_aware_provider_receives_exact_remaining(
    repository: NewsRepository,
) -> None:
    provider = _BudgetAwareProvider("marketaux", [_page(requests=2)])
    policy = ProviderBudgetPolicy.daily("marketaux", cap=3)
    repository.upsert_cursor(
        ProviderCursorRecord(
            provider="marketaux",
            scope="market",
            cursor="old",
            last_success_at=NOW - timedelta(days=1),
            budget_date=NOW.date() - timedelta(days=1),
            requests_used=3,
            consecutive_failures=0,
            circuit_open_until=None,
            updated_at=NOW - timedelta(days=1),
        )
    )

    result = _coordinator(repository, provider, policies={"marketaux": policy}).run(
        _request("marketaux")
    )

    assert result.status is NewsRunStatus.SUCCEEDED
    assert provider.remaining == [3]
    assert repository.get_cursor("marketaux", "market").requests_used == 2


def test_page_over_budget_rolls_back_and_preserves_cursor(repository: NewsRepository) -> None:
    provider = _Provider(
        "alpaca",
        [_page(_item("alpaca", "over"), cursor="new", requests=2)],
    )
    policy = ProviderBudgetPolicy.per_run("alpaca", cap=1)

    result = _coordinator(repository, provider, policies={"alpaca": policy}).run(_request("alpaca"))

    assert result.status is NewsRunStatus.FAILED
    assert repository.get_cursor("alpaca", "market").cursor is None
    assert repository.status_summary(DataMode.LIVE).visible_event_count == 0


def test_later_page_failure_preserves_last_committed_page(repository: NewsRepository) -> None:
    provider = _Provider(
        "alpaca",
        [
            _page(_item("alpaca", "first"), cursor="page-1", exhausted=False),
            ProviderError("safe failure", category="unavailable", retryable=True),
        ],
    )

    result = _coordinator(repository, provider).run(_request("alpaca"))

    assert result.status is NewsRunStatus.PARTIAL
    assert result.provider_statuses == {"alpaca": "degraded"}
    assert repository.get_cursor("alpaca", "market").cursor == "page-1"
    assert repository.status_summary(DataMode.LIVE).visible_event_count == 1


def test_provider_failure_debits_exact_consumed_daily_requests(
    repository: NewsRepository,
) -> None:
    provider = _BudgetAwareProvider(
        "marketaux",
        [
            ProviderError(
                "safe failure",
                category="unavailable",
                retryable=True,
                consumed_requests=2,
            )
        ],
    )
    repository.upsert_cursor(
        ProviderCursorRecord(
            provider="marketaux",
            scope="market",
            cursor="old",
            last_success_at=NOW - timedelta(hours=1),
            budget_date=NOW.date(),
            requests_used=1,
            consecutive_failures=0,
            circuit_open_until=None,
            updated_at=NOW - timedelta(hours=1),
        )
    )

    result = _coordinator(
        repository,
        provider,
        policies={"marketaux": ProviderBudgetPolicy.daily("marketaux", cap=3)},
    ).run(_request("marketaux"))

    assert result.status is NewsRunStatus.FAILED
    assert repository.get_cursor("marketaux", "market").requests_used == 3
    provider_result = repository.status_summary(DataMode.LIVE).provider_results[0]
    assert provider_result.requests_used == 2


def test_later_page_failure_debits_successful_and_failed_requests(
    repository: NewsRepository,
) -> None:
    provider = _BudgetAwareProvider(
        "marketaux",
        [
            _page(cursor="page-1", exhausted=False, requests=1),
            ProviderError(
                "safe failure",
                category="unavailable",
                retryable=True,
                consumed_requests=1,
            ),
        ],
    )

    result = _coordinator(
        repository,
        provider,
        policies={"marketaux": ProviderBudgetPolicy.daily("marketaux", cap=3)},
    ).run(_request("marketaux"))

    assert result.status is NewsRunStatus.FAILED
    assert repository.get_cursor("marketaux", "market").requests_used == 2
    provider_result = repository.status_summary(DataMode.LIVE).provider_results[0]
    assert provider_result.requests_used == 2


def test_non_exhausted_page_requires_forward_progress(repository: NewsRepository) -> None:
    provider = _Provider("alpaca", [_page(cursor=None, exhausted=False, requests=1)])

    result = _coordinator(repository, provider).run(_request("alpaca"))

    assert result.status is NewsRunStatus.FAILED
    assert result.provider_statuses == {"alpaca": "failed"}
    assert repository.get_cursor("alpaca", "market").cursor is None


def test_three_failures_open_circuit_and_success_resets_it(repository: NewsRepository) -> None:
    for sequence in range(3):
        provider = _Provider(
            "alpaca",
            [ProviderError("safe failure", category="unavailable", retryable=True)],
        )
        _coordinator(repository, provider).run(_request("alpaca", slot=f"failure-{sequence}"))

    failed_cursor = repository.get_cursor("alpaca", "market")
    assert failed_cursor.consecutive_failures == 3
    assert failed_cursor.circuit_open_until == NOW + timedelta(minutes=15)

    opened = _Provider("alpaca", [_page()])
    skipped = _coordinator(repository, opened).run(_request("alpaca", slot="open"))
    assert skipped.status is NewsRunStatus.FAILED
    assert opened.calls == []

    repository.upsert_cursor(replace(failed_cursor, circuit_open_until=NOW - timedelta(seconds=1)))
    healthy = _Provider("alpaca", [_page(cursor="healthy")])
    _coordinator(repository, healthy).run(_request("alpaca", slot="healthy"))
    reset = repository.get_cursor("alpaca", "market")
    assert reset.consecutive_failures == 0
    assert reset.circuit_open_until is None


def test_cross_provider_and_cross_run_articles_share_one_cluster(
    repository: NewsRepository,
) -> None:
    first = _Provider(
        "alpaca",
        [_page(_item("alpaca", "one", url="https://news.example/same"))],
    )
    _coordinator(repository, first).run(_request("alpaca", slot="one"))
    second = _Provider(
        "sec",
        [
            _page(
                _item(
                    "sec",
                    "two",
                    url="https://news.example/same",
                    official=True,
                    title="Apple reports material results",
                )
            )
        ],
    )

    result = _coordinator(repository, second).run(_request("sec", slot="two"))

    assert result.event_count == 1
    summary = repository.status_summary(DataMode.LIVE)
    assert summary.visible_event_count == 1
    visible = repository.latest_event_candidates(
        since=NOW - timedelta(hours=40), until=NOW, limit=5000
    )
    assert visible[0].event.version == 2
    assert {source.provider for source in visible[0].sources} == {"alpaca", "sec"}
    assert visible[0].event.official is True


def test_hostile_shared_vendor_id_does_not_merge_distinct_articles(
    repository: NewsRepository,
) -> None:
    provider = _Provider(
        "alpaca",
        [
            _page(
                _item(
                    "alpaca",
                    "token=hostile-vendor-id",
                    title="Apple opens a new retail store in Shanghai",
                    url="https://one.example/apple-store",
                ),
                _item(
                    "alpaca",
                    "token=hostile-vendor-id",
                    title="Apple settles a patent dispute in Europe",
                    url="https://two.example/patent-settlement",
                ),
            )
        ],
    )

    result = _coordinator(repository, provider).run(_request("alpaca"))

    assert result.event_count == 2
    assert repository.status_summary(DataMode.LIVE).visible_event_count == 2


@pytest.mark.parametrize(
    ("cached_mode", "failing_mode"),
    [(DataMode.DEMO, DataMode.LIVE), (DataMode.LIVE, DataMode.DEMO)],
)
def test_cached_events_from_other_mode_do_not_make_failed_run_partial(
    repository: NewsRepository,
    cached_mode: DataMode,
    failing_mode: DataMode,
) -> None:
    cached_universe = _universe(cached_mode)
    failing_universe = _universe(failing_mode)
    _seed_universe(repository, cached_universe)
    _seed_universe(repository, failing_universe)
    cached_provider = _Provider("alpaca", [_page(_item("alpaca", f"cached-{cached_mode}"))])
    cached = _coordinator(repository, cached_provider, universe=cached_universe).run(
        _request("alpaca", mode=cached_mode, slot=f"cached-{cached_mode}")
    )
    assert cached.status is NewsRunStatus.SUCCEEDED
    failing_provider = _Provider(
        "alpaca",
        [ProviderError("safe failure", category="unavailable", retryable=False)],
    )

    result = _coordinator(repository, failing_provider, universe=failing_universe).run(
        _request("alpaca", mode=failing_mode, slot=f"failed-{failing_mode}")
    )

    assert result.status is NewsRunStatus.FAILED


def test_cached_visible_events_make_total_provider_failure_partial(
    repository: NewsRepository,
) -> None:
    _coordinator(repository, _Provider("alpaca", [_page(_item("alpaca", "seed"))])).run(
        _request("alpaca", slot="seed")
    )
    failure = _Provider(
        "sec",
        [ProviderError("safe failure", category="invalid_response", retryable=False)],
    )

    result = _coordinator(repository, failure).run(_request("sec", slot="failed"))

    assert result.status is NewsRunStatus.PARTIAL


def test_should_analyze_is_pure_and_uses_importance_or_priority_associations() -> None:
    base = EventVersionRecord(
        id="event-1",
        cluster_id="cluster-1",
        version=1,
        title="Title",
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
        created_at=NOW,
        source_ids=("source-1",),
        symbols=(EventSymbolRecord("AAPL", 1.0, "provider_symbol", False, False),),
    )

    assert should_analyze(base) is False
    assert should_analyze(replace(base, importance=NewsImportance.HIGH)) is True
    assert (
        should_analyze(replace(base, symbols=(replace(base.symbols[0], is_holding=True),))) is True
    )
    assert should_analyze(replace(base, symbols=(replace(base.symbols[0], is_top30=True),))) is True


def test_request_validation_and_demo_boundary(repository: NewsRepository) -> None:
    with pytest.raises(ValueError, match="unique"):
        _request("alpaca", "alpaca")
    with pytest.raises(ValueError, match="unknown"):
        _request("not-real")
    with pytest.raises(ValueError, match="demo provider requires demo mode"):
        _coordinator(repository).run(_request("demo"))


def test_stream_item_is_atomically_ingested_with_cursor_and_audit_rows(
    repository: NewsRepository,
) -> None:
    coordinator = _coordinator(repository)
    item = _item("alpaca", "stream-1")

    result = coordinator.ingest_stream_item(item)

    assert result.status is NewsRunStatus.SUCCEEDED
    assert result.source_count == 1
    assert result.event_count == 1
    assert result.symbol_count == 1
    assert result.provider_statuses == {"alpaca": "succeeded"}
    cursor = repository.get_cursor("alpaca", "stream")
    assert cursor is not None
    assert cursor.cursor == item.published_at.isoformat()
    assert cursor.last_success_at == NOW
    assert cursor.requests_used == 0
    assert cursor.consecutive_failures == 0
    summary = repository.status_summary(DataMode.LIVE)
    assert summary.latest_run is not None
    assert summary.latest_run.phase is NewsRunPhase.INCREMENTAL
    assert summary.latest_run.slot == "alpaca-stream"
    assert summary.latest_run.requested_providers == ("alpaca",)
    assert summary.latest_run.status is NewsRunStatus.SUCCEEDED
    assert len(summary.provider_results) == 1
    provider_run = summary.provider_results[0]
    assert provider_run.status == "succeeded"
    assert provider_run.requests_used == 0
    assert provider_run.items_received == 1
    assert provider_run.cursor_after == item.published_at.isoformat()


def test_stream_duplicate_is_successful_and_does_not_create_new_event(
    repository: NewsRepository,
) -> None:
    coordinator = _coordinator(repository)
    item = _item("alpaca", "stream-duplicate")

    first = coordinator.ingest_stream_item(item)
    second = coordinator.ingest_stream_item(item)

    assert first.source_count == first.event_count == 1
    assert second.status is NewsRunStatus.SUCCEEDED
    assert second.source_count == 0
    assert second.event_count == 0
    assert repository.status_summary(DataMode.LIVE).visible_event_count == 1


def test_stream_cursor_never_regresses_and_invalid_prior_cursor_is_ignored(
    repository: NewsRepository,
) -> None:
    item = _item("alpaca", "stream-old")
    future = NOW + timedelta(minutes=10)
    repository.upsert_cursor(
        ProviderCursorRecord(
            provider="alpaca",
            scope="stream",
            cursor=future.isoformat(),
            last_success_at=NOW - timedelta(hours=1),
            budget_date=NOW.date(),
            requests_used=19,
            consecutive_failures=2,
            circuit_open_until=NOW + timedelta(minutes=1),
            updated_at=NOW - timedelta(hours=1),
        )
    )

    _coordinator(repository).ingest_stream_item(item)

    cursor = repository.get_cursor("alpaca", "stream")
    assert cursor is not None
    assert cursor.cursor == future.isoformat()
    assert cursor.requests_used == 0
    assert cursor.consecutive_failures == 0
    assert cursor.circuit_open_until is None

    repository.upsert_cursor(replace(cursor, cursor="not-an-iso-cursor"))
    newer_item = replace(
        item,
        provider_item_id="stream-new",
        published_at=NOW - timedelta(minutes=5),
        url="https://news.example/alpaca/stream-new",
    )
    _coordinator(repository).ingest_stream_item(newer_item)
    assert repository.get_cursor("alpaca", "stream").cursor == newer_item.published_at.isoformat()


def test_stream_rejects_non_alpaca_without_creating_a_run(repository: NewsRepository) -> None:
    item = _item("gdelt", "wrong-provider")

    with pytest.raises(ValueError, match="^stream item provider must be alpaca$"):
        _coordinator(repository).ingest_stream_item(item)

    assert repository.status_summary(DataMode.LIVE).latest_run is None
    assert repository.get_cursor("alpaca", "stream") is None


def test_stream_commit_failure_propagates_without_advancing_cursor(
    repository: NewsRepository,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prior = NOW - timedelta(hours=2)
    repository.upsert_cursor(
        ProviderCursorRecord(
            provider="alpaca",
            scope="stream",
            cursor=prior.isoformat(),
            last_success_at=prior,
            budget_date=None,
            requests_used=0,
            consecutive_failures=0,
            circuit_open_until=None,
            updated_at=prior,
        )
    )

    def fail_commit(_commit: object) -> object:
        raise RuntimeError("persistence failed")

    monkeypatch.setattr(repository, "commit_stream_run", fail_commit)

    with pytest.raises(RuntimeError, match="persistence failed"):
        _coordinator(repository).ingest_stream_item(_item("alpaca", "stream-fail"))

    cursor = repository.get_cursor("alpaca", "stream")
    assert cursor is not None
    assert cursor.cursor == prior.isoformat()
    assert cursor.last_success_at == prior


def test_stream_ingestion_uses_only_atomic_repository_command(
    repository: NewsRepository,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = repository.commit_stream_run
    atomic_calls: list[object] = []

    def atomic(command: object) -> object:
        atomic_calls.append(command)
        return original(command)  # type: ignore[arg-type]

    def forbidden(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("stream ingestion must not use split repository transactions")

    monkeypatch.setattr(repository, "commit_stream_run", atomic)
    monkeypatch.setattr(repository, "create_run", forbidden)
    monkeypatch.setattr(repository, "commit_provider_page", forbidden)
    monkeypatch.setattr(repository, "add_provider_run", forbidden)
    monkeypatch.setattr(repository, "finish_run", forbidden)

    result = _coordinator(repository).ingest_stream_item(_item("alpaca", "stream-atomic"))

    assert result.status is NewsRunStatus.SUCCEEDED
    assert len(atomic_calls) == 1

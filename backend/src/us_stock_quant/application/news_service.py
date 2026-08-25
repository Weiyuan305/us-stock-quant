from __future__ import annotations

import re
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from us_stock_quant.application.news_ai import AIEnrichmentService
from us_stock_quant.application.news_ingestion import (
    NewsRunCoordinator,
    NewsRunRequest,
    NewsRunResult,
)
from us_stock_quant.application.news_scheduler import NewsSchedulePolicy
from us_stock_quant.application.news_universe import NewsUniverseService
from us_stock_quant.domain.errors import DomainError
from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.news import (
    NewsEventType,
    NewsImportance,
    NewsProviderState,
    NewsRunPhase,
    NewsRunStatus,
    NewsScope,
)
from us_stock_quant.infrastructure.news_provider_base import (
    NEWS_PROVIDER_CAPABILITIES,
    PROVIDER_DISPLAY_ORDER,
    NewsProviderRegistry,
)
from us_stock_quant.infrastructure.news_repositories import (
    CalendarSkippedRun,
    EventVersionRecord,
    NewsEventQuery,
    NewsEventRecord,
    NewsRepository,
    NewsRunRecord,
    ProviderRunRecord,
)
from us_stock_quant.infrastructure.news_repositories import (
    NewsRunResult as RepositoryNewsRunResult,
)
from us_stock_quant.infrastructure.news_state_exchange import NewsStateExchange

_NEW_YORK = ZoneInfo("America/New_York")
_TICKER = re.compile(r"^[A-Z0-9][A-Z0-9-]{0,15}$")
_SAFE_CODE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_INCREMENTAL_DEFAULTS = (
    "sec",
    "gdelt",
    "yahoo",
    "finnhub",
    "marketaux",
    "federal_reserve",
    "openfda",
)
_ALL_FIXED = PROVIDER_DISPLAY_ORDER
_VALID_FIXED_NAMES = frozenset(
    {"06:00", "07:30", "08:45", "09:45", "11:30", "14:00", "16:15", "20:00", "non-trading-12:00"}
)


class InvalidNewsProviderError(DomainError):
    code = "invalid_news_provider"

    def __init__(self) -> None:
        super().__init__("The news provider selection is invalid.")


class InvalidNewsCursorError(DomainError):
    code = "invalid_news_cursor"

    def __init__(self) -> None:
        super().__init__("The news cursor is invalid.")


class InvalidTickerError(DomainError):
    code = "invalid_ticker"

    def __init__(self) -> None:
        super().__init__("The ticker is invalid.")


class InvalidNewsSlotError(DomainError):
    code = "invalid_news_slot"

    def __init__(self) -> None:
        super().__init__("The fixed news slot is invalid.")


class NewsService:
    def __init__(
        self,
        repository: NewsRepository,
        coordinator: NewsRunCoordinator,
        universes: NewsUniverseService,
        registry: NewsProviderRegistry,
        schedule: NewsSchedulePolicy,
        ai: AIEnrichmentService,
        state_exchange: NewsStateExchange,
        *,
        data: Any,
        screenings: Any,
        clock=lambda: datetime.now(UTC),  # type: ignore[no-untyped-def]
    ) -> None:
        self.repository = repository
        self.coordinator = coordinator
        self.universes = universes
        self.registry = registry
        self.schedule = schedule
        self.ai = ai
        self.state_exchange = state_exchange
        self.data = data
        self.screenings = screenings
        self.clock = clock

    def _now(self) -> datetime:
        value = self.clock()
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("news clock must be timezone-aware")
        return value.astimezone(UTC)

    @staticmethod
    def _providers(
        mode: DataMode,
        phase: NewsRunPhase,
        providers: tuple[str, ...] | list[str] | None,
    ) -> tuple[str, ...]:
        normalized_mode = DataMode(mode)
        normalized_phase = NewsRunPhase(phase)
        if providers is None:
            selected = (
                ("demo",)
                if normalized_mode is DataMode.DEMO
                else (
                    _ALL_FIXED if normalized_phase is NewsRunPhase.FIXED else _INCREMENTAL_DEFAULTS
                )
            )
        else:
            selected = tuple(providers)
        if not selected or len(selected) != len(set(selected)):
            raise InvalidNewsProviderError()
        if normalized_mode is DataMode.DEMO:
            if selected != ("demo",):
                raise InvalidNewsProviderError()
            return selected
        if "demo" in selected or any(item not in _ALL_FIXED for item in selected):
            raise InvalidNewsProviderError()
        if normalized_phase is NewsRunPhase.INCREMENTAL and "alpha_vantage" in selected:
            raise InvalidNewsProviderError()
        return selected

    def validate_providers(
        self,
        mode: DataMode,
        phase: NewsRunPhase,
        providers: tuple[str, ...] | list[str] | None,
    ) -> tuple[str, ...]:
        return self._providers(DataMode(mode), NewsRunPhase(phase), providers)

    def refresh(
        self,
        *,
        mode: DataMode,
        providers: tuple[str, ...] | list[str] | None = None,
        phase: NewsRunPhase = NewsRunPhase.FIXED,
        slot: str = "manual",
        scheduled_for: datetime | None = None,
        since: datetime | None = None,
        generic_run_id: str | None = None,
        scope: NewsScope = NewsScope.ALL,
    ) -> NewsRunResult:
        normalized_mode = DataMode(mode)
        normalized_phase = NewsRunPhase(phase)
        normalized_scope = NewsScope(scope)
        selected = self._providers(normalized_mode, normalized_phase, providers)
        now = self._now()
        provider_since: dict[str, datetime] = {}
        if normalized_mode is DataMode.DEMO:
            self._ensure_demo_universe()
        if since is None:
            if normalized_phase is NewsRunPhase.FIXED:
                since = now - timedelta(hours=72)
            else:
                scope_request = NewsRunRequest(
                    mode=normalized_mode,
                    phase=normalized_phase,
                    since=now,
                    until=now,
                    providers=selected,
                    scope=normalized_scope,
                    slot="incremental-evidence",
                )
                for provider in selected:
                    cursor = self.repository.get_cursor(provider, scope_request.scope_for(provider))
                    if cursor is not None and cursor.last_success_at is not None:
                        evidence = cursor.last_success_at
                    else:
                        cadence = (
                            self.schedule.cadence(provider)
                            if provider in _INCREMENTAL_DEFAULTS
                            else timedelta(minutes=15)
                        )
                        evidence = now - cadence
                    provider_since[provider] = max(now - timedelta(hours=72), evidence)
                since = min(provider_since.values(), default=now)
        if since.tzinfo is None or since.utcoffset() is None:
            raise ValueError("news since must be timezone-aware")
        result = self.coordinator.run(
            NewsRunRequest(
                mode=normalized_mode,
                phase=normalized_phase,
                since=since.astimezone(UTC),
                until=now,
                providers=selected,
                scope=normalized_scope,
                slot=slot,
                scheduled_for=(scheduled_for or now),
                generic_run_id=generic_run_id,
                provider_since=provider_since,
            )
        )
        for event_id in result.analysis_event_ids:
            event = self.repository.get_event(event_id)
            if event is None:
                raise RuntimeError("persisted analysis candidate is missing")
            self.ai.enrich(event.event)
        return result

    def refresh_holdings(
        self,
        portfolio_id: str,
        generic_run_id: str | None = None,
    ) -> NewsRunResult:
        if (
            not isinstance(portfolio_id, str)
            or not portfolio_id
            or len(portfolio_id) > 64
            or re.fullmatch(r"[A-Za-z0-9-]+", portfolio_id) is None
        ):
            raise ValueError("portfolio_id is invalid")
        return self.refresh(
            mode=DataMode.LIVE,
            phase=NewsRunPhase.FIXED,
            scope=NewsScope.HOLDINGS,
            slot=f"portfolio-{portfolio_id}",
            generic_run_id=generic_run_id,
        )

    def refresh_fixed_slot(
        self,
        *,
        mode: DataMode,
        slot: str,
        providers: tuple[str, ...] | list[str] | None = None,
    ) -> NewsRunResult:
        normalized_mode = DataMode(mode)
        selected = self._providers(normalized_mode, NewsRunPhase.FIXED, providers)
        if normalized_mode is DataMode.DEMO:
            self._ensure_demo_universe()
        if slot not in _VALID_FIXED_NAMES:
            raise InvalidNewsSlotError()
        now = self._now()
        local_date = now.astimezone(_NEW_YORK).date()
        try:
            scheduled = self.schedule.fixed_slot(local_date, slot)
        except ValueError:
            hour, minute = slot.removeprefix("non-trading-").split(":", 1)
            scheduled_for = datetime.combine(
                local_date, time(int(hour), int(minute)), tzinfo=_NEW_YORK
            ).astimezone(UTC)
            return self._calendar_skip(
                mode=normalized_mode,
                providers=selected,
                slot=slot,
                scheduled_for=scheduled_for,
            )
        return self.refresh(
            mode=normalized_mode,
            providers=selected,
            phase=NewsRunPhase.FIXED,
            slot=slot,
            scheduled_for=scheduled.scheduled_for_utc,
            since=now - timedelta(hours=72),
        )

    def _ensure_demo_universe(self) -> None:
        self.data.ensure_demo()
        if self.screenings.latest_existing(DataMode.DEMO) is None:
            self.screenings.create(DataMode.DEMO)

    def _calendar_skip(
        self,
        *,
        mode: DataMode,
        providers: tuple[str, ...],
        slot: str,
        scheduled_for: datetime,
    ) -> NewsRunResult:
        universe = self.universes.resolve(mode)
        now = self._now()
        run_id = f"news-run-{uuid4().hex[:20]}"
        provider_rows: list[ProviderRunRecord] = []
        for provider in providers:
            scope = (
                "market"
                if provider == "demo" or NEWS_PROVIDER_CAPABILITIES[provider].market_wide
                else NewsScope.ALL.value
            )
            cursor = self.repository.get_cursor(provider, scope)
            configured = provider == "demo" or self.registry.get(provider) is not None
            provider_rows.append(
                ProviderRunRecord(
                    run_id=run_id,
                    provider=provider,
                    status="skipped" if configured else "unconfigured",
                    requests_used=0,
                    items_received=0,
                    items_added=0,
                    symbols_polled=0,
                    symbols_pending=len(universe.identities) if configured else 0,
                    cursor_before=cursor.cursor if cursor else None,
                    cursor_after=cursor.cursor if cursor else None,
                    last_success_at=cursor.last_success_at if cursor else None,
                    retry_after=None,
                    error={"reason_code": "calendar_closed"} if configured else None,
                )
            )
        start = NewsRunRecord(
            id=run_id,
            generic_run_id=None,
            phase=NewsRunPhase.FIXED,
            mode=mode,
            slot=slot,
            scheduled_for=scheduled_for,
            started_at=now,
            completed_at=None,
            status=NewsRunStatus.RUNNING,
            universe_id=universe.snapshot_id,
            requested_providers=providers,
            source_count=0,
            event_count=0,
            symbol_count=0,
            unmatched_count=0,
            report_id=None,
            error_summary=None,
        )
        terminal = RepositoryNewsRunResult(
            status=NewsRunStatus.SKIPPED,
            completed_at=self._now(),
            source_count=0,
            event_count=0,
            symbol_count=0,
            unmatched_count=0,
            report_id=None,
            error_summary=None,
        )
        self.repository.commit_calendar_skipped_run(
            CalendarSkippedRun(start, tuple(provider_rows), terminal)
        )
        return NewsRunResult(
            run_id=run_id,
            status=NewsRunStatus.SKIPPED,
            universe_id=universe.snapshot_id,
            source_count=0,
            event_count=0,
            symbol_count=0,
            symbols_pending=len(universe.identities),
            unmatched_count=0,
            affected_symbol_count=0,
            provider_statuses={item.provider: item.status for item in provider_rows},
            analysis_event_ids=(),
        )

    def _snapshot(self, mode: DataMode, *, universe_id: str | None = None) -> dict[str, Any]:
        universe = (
            self.repository.get_universe(universe_id)
            if universe_id is not None
            else self.repository.latest_universe(mode)
        )
        if universe is not None and universe.mode is not mode:
            universe = None
        if universe is None:
            return {
                "mode": mode,
                "universe_id": None,
                "universe_source": "unavailable",
                "screening_id": None,
                "market_snapshot_id": None,
                "created_at": None,
                "universe_count": 0,
                "holding_count": 0,
            }
        return {
            "mode": mode,
            "universe_id": universe.id,
            "universe_source": universe.source_state,
            "screening_id": universe.screening_id,
            "market_snapshot_id": universe.market_snapshot_id,
            "created_at": universe.created_at,
            "universe_count": universe.symbol_count,
            "holding_count": (
                sum(item.is_holding for item in universe.identities)
                if universe_id is not None
                else len(self.universes.holding_tickers(mode))
            ),
        }

    @staticmethod
    def _summary(item: NewsEventRecord) -> dict[str, Any]:
        event = item.event
        analysis = item.ai_analysis
        ai: dict[str, Any] | None = None
        if analysis is not None:
            payload = analysis.analysis if analysis.state == "succeeded" else {}
            ai = {
                "state": analysis.state,
                "summary_zh": payload.get("summary_zh"),
                "impact_direction": payload.get("impact_direction"),
                "horizon": payload.get("horizon"),
                "created_at": analysis.created_at,
            }
        return {
            "id": event.id,
            "cluster_id": event.cluster_id,
            "version": event.version,
            "title": event.title,
            "summary": event.summary,
            "event_type": event.event_type.value,
            "importance": event.importance.value,
            "importance_score": event.importance_score,
            "importance_reasons": [
                {"rule": reason.rule, "points": reason.points, "reason": reason.reason}
                for reason in event.importance_reasons
            ],
            "official": event.official,
            "conflicting_sources": event.conflicting_sources,
            "low_confidence": event.low_confidence,
            "published_at": event.published_at,
            "event_at": event.event_at,
            "first_seen_at": event.first_seen_at,
            "last_seen_at": event.last_seen_at,
            "symbols": [
                {
                    "ticker": symbol.ticker,
                    "confidence": symbol.confidence,
                    "match_basis": symbol.match_basis,
                    "is_holding": symbol.is_holding,
                    "is_top30": symbol.is_top30,
                }
                for symbol in event.symbols
            ],
            "source_count": len(item.sources),
            "ai": ai,
        }

    @staticmethod
    def _ai_safe_error(value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is None:
            return None
        code = value.get("code")
        if not isinstance(code, str) or _SAFE_CODE.fullmatch(code) is None:
            code = "ai_analysis_failed"
        return {"code": code, "retryable": value.get("retryable") is True}

    def list_events(
        self,
        *,
        mode: DataMode,
        symbol: str | None = None,
        importances: tuple[NewsImportance, ...] = (),
        event_types: tuple[NewsEventType, ...] = (),
        official_only: bool | None = None,
        scope: NewsScope = NewsScope.ALL,
        ai_state: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        normalized_symbol = self.normalize_ticker(symbol) if symbol is not None else None
        try:
            page = self.repository.list_events(
                NewsEventQuery(
                    symbol=normalized_symbol,
                    importances=importances,
                    event_types=event_types,
                    mode=mode,
                    official_only=official_only,
                    scope=scope,
                    ai_state=ai_state,
                ),
                limit=limit,
                cursor=cursor,
            )
        except ValueError as error:
            if "cursor" in str(error).lower():
                raise InvalidNewsCursorError() from None
            raise
        return {
            "items": [self._summary(item) for item in page.items],
            "next_cursor": page.next_cursor,
            "snapshot": self._snapshot(DataMode(mode)),
        }

    def event_detail(self, event_id: str, *, mode: DataMode) -> dict[str, Any] | None:
        detail = self.repository.get_event_detail(event_id, mode=mode)
        if detail is None:
            return None
        body = self._summary(detail.current)
        body.update(
            sources=[
                {
                    "id": source.id,
                    "provider": source.provider,
                    "source_name": source.source_name,
                    "url": source.canonical_url,
                    "title": source.title,
                    "excerpt": source.excerpt,
                    "published_at": source.published_at,
                    "event_at": source.event_at,
                    "is_official": source.is_official,
                }
                for source in detail.current.sources
            ],
            versions=[
                {
                    "id": version.id,
                    "version": version.version,
                    "title": version.title,
                    "event_type": version.event_type.value,
                    "importance": version.importance.value,
                    "importance_score": version.importance_score,
                    "published_at": version.published_at,
                    "created_at": version.created_at,
                }
                for version in detail.versions
            ],
            ai_analysis=(
                {
                    "id": detail.current.ai_analysis.id,
                    "event_id": detail.current.ai_analysis.event_id,
                    "event_version": detail.current.ai_analysis.event_version,
                    "prompt_version": detail.current.ai_analysis.prompt_version,
                    "model": detail.current.ai_analysis.model,
                    "state": detail.current.ai_analysis.state,
                    "analysis": (
                        detail.current.ai_analysis.analysis
                        if detail.current.ai_analysis.state == "succeeded"
                        else None
                    ),
                    "safe_error": self._ai_safe_error(detail.current.ai_analysis.safe_error),
                    "created_at": detail.current.ai_analysis.created_at,
                }
                if detail.current.ai_analysis is not None
                else None
            ),
        )
        return body

    def ticker_timeline(
        self, *, mode: DataMode, symbol: str, limit: int = 50, cursor: str | None = None
    ) -> dict[str, Any]:
        return self.list_events(
            mode=mode,
            symbol=self.normalize_ticker(symbol),
            limit=limit,
            cursor=cursor,
        )

    def brief_candidates(
        self, mode: DataMode, *, as_of: datetime, limit: int
    ) -> tuple[EventVersionRecord, ...]:
        return tuple(
            item.event
            for item in self.repository.brief_candidates(mode=mode, as_of=as_of, limit=limit)
        )

    @staticmethod
    def normalize_ticker(value: str) -> str:
        normalized = value.strip().upper().replace(".", "-") if isinstance(value, str) else ""
        if _TICKER.fullmatch(normalized) is None:
            raise InvalidTickerError()
        return normalized

    @staticmethod
    def _provider_status_message(state: str, result: ProviderRunRecord | None) -> str:
        if result is not None:
            error = result.error or {}
            category = error.get("category")
            status_code = error.get("status_code")
            if result.status == "rate_limited" or category == "rate_limited":
                return "来源触发限流，系统将自动重试。"
            if category == "validation":
                return "数据已获取，但内部校验或入库失败。"
            if category == "authentication":
                return "来源认证失败，请检查 API 凭据。"
            if category == "schema_changed":
                return "来源响应格式发生变化，等待适配修复。"
            if category == "invalid_response":
                if isinstance(status_code, int) and not isinstance(status_code, bool):
                    return f"来源接口返回 HTTP {status_code}。"
                return "来源返回了无法识别的响应。"
            if category == "unavailable":
                return "来源暂时不可访问，系统将自动重试。"
        return {
            "healthy": "最近一次采集成功。",
            "degraded": "最近一次采集部分可用，系统将自动重试。",
            "unavailable": "最近一次采集不可用。",
            "pending": "尚无已完成的采集记录。",
            "unconfigured": "未配置 API 凭据。",
        }[state]

    def status(self, mode: DataMode) -> dict[str, Any]:
        normalized_mode = DataMode(mode)
        now = self._now()
        status = self.repository.status_summary(normalized_mode)
        snapshot = self._snapshot(normalized_mode)
        successful_snapshot = (
            self._snapshot(
                normalized_mode,
                universe_id=status.latest_fixed_run.universe_id,
            )
            if status.latest_fixed_run is not None
            else None
        )
        provider_results = {item.provider: item for item in status.provider_results}
        cursors: dict[str, list[Any]] = {}
        for cursor in self.repository.list_provider_cursors():
            cursors.setdefault(cursor.provider, []).append(cursor)
        source_rows: list[dict[str, Any]] = []
        state_map = {
            "succeeded": NewsProviderState.HEALTHY.value,
            "rate_limited": NewsProviderState.DEGRADED.value,
            "degraded": NewsProviderState.DEGRADED.value,
            "failed": NewsProviderState.UNAVAILABLE.value,
            "unavailable": NewsProviderState.UNAVAILABLE.value,
            "skipped": NewsProviderState.PENDING.value,
            "unconfigured": NewsProviderState.UNCONFIGURED.value,
        }
        for provider in self.registry.names():
            configured = self.registry.get(provider) is not None
            result = provider_results.get(provider)
            if not configured:
                state = NewsProviderState.UNCONFIGURED.value
            elif result is None:
                state = NewsProviderState.PENDING.value
            else:
                state = state_map[result.status]
            cursor_rows = cursors.get(provider, [])
            last_success = result.last_success_at if result is not None else None
            if last_success is None:
                candidates = [item.last_success_at for item in cursor_rows if item.last_success_at]
                last_success = max(candidates, default=None)
            retry_after = result.retry_after if result is not None else None
            if retry_after is None:
                retry_candidates = [
                    item.circuit_open_until for item in cursor_rows if item.circuit_open_until
                ]
                retry_after = max(retry_candidates, default=None)
            source_rows.append(
                {
                    "provider": provider,
                    "configured": configured,
                    "state": state,
                    "last_success_at": last_success,
                    "retry_after": retry_after,
                    "message": self._provider_status_message(state, result),
                }
            )
        upcoming = self.repository.reliable_future_events(mode=normalized_mode, now=now)
        upcoming_payload = {
            "state": "available" if upcoming else "unavailable",
            "count": len(upcoming),
            "items": [
                {
                    "id": item.event.id,
                    "title": item.event.title,
                    "event_type": item.event.event_type.value,
                    "event_at": item.event.event_at,
                    "symbols": [symbol.ticker for symbol in item.event.symbols],
                }
                for item in upcoming[:10]
            ],
        }
        coverage_run = status.latest_fixed_run
        coverage_snapshot = successful_snapshot or snapshot
        checked = min(
            coverage_snapshot["universe_count"],
            coverage_run.symbol_count
            if coverage_run is not None
            and coverage_run.universe_id == coverage_snapshot["universe_id"]
            else 0,
        )
        completed = status.latest_fixed_run.completed_at if status.latest_fixed_run else None
        next_slot = self.schedule.next_slot(now)
        return {
            "mode": normalized_mode,
            "market_phase": self._market_phase(now),
            "generated_at": now,
            "last_successful_snapshot": successful_snapshot,
            "next_fixed_slot": {
                "name": next_slot.name,
                "scheduled_for": next_slot.scheduled_for_utc,
            },
            "stale_age_seconds": max(0.0, (now - completed).total_seconds()) if completed else None,
            "coverage": {
                "universe_count": coverage_snapshot["universe_count"],
                "symbols_checked": checked,
                "symbols_pending": max(0, coverage_snapshot["universe_count"] - checked),
            },
            "sources": source_rows,
            "upcoming_earnings": upcoming_payload,
            "event_count": status.visible_event_count,
        }

    def _market_phase(self, now: datetime) -> str:
        local = now.astimezone(_NEW_YORK)
        if not self.schedule.calendar.is_session(local.date()):
            return "closed"
        open_at = (
            self.schedule.calendar.session_open(local.date()).to_pydatetime().astimezone(_NEW_YORK)
        )
        close_at = (
            self.schedule.calendar.session_close(local.date()).to_pydatetime().astimezone(_NEW_YORK)
        )
        if time(4) <= local.time() < open_at.time():
            return "pre_market"
        if open_at <= local < close_at:
            return "regular"
        if close_at <= local and local.time() < time(20):
            return "after_hours"
        return "closed"

    def runs(self, *, mode: DataMode | None = None, limit: int = 50) -> dict[str, Any]:
        return {
            "items": [
                {
                    "id": item.id,
                    "phase": item.phase.value,
                    "mode": item.mode,
                    "slot": item.slot,
                    "scheduled_for": item.scheduled_for,
                    "started_at": item.started_at,
                    "completed_at": item.completed_at,
                    "status": item.status.value,
                    "universe_id": item.universe_id,
                    "requested_providers": list(item.requested_providers),
                    "source_count": item.source_count,
                    "event_count": item.event_count,
                    "symbol_count": item.symbol_count,
                    "unmatched_count": item.unmatched_count,
                    "report_id": item.report_id,
                    "error_summary": item.error_summary,
                }
                for item in self.repository.list_runs(mode=mode, limit=limit)
            ]
        }

    def export_state(self, output: Path, *, public: bool = False) -> dict[str, Any]:
        return self.state_exchange.export(output, public=public)

    def import_state(self, source: Path) -> dict[str, Any]:
        return self.state_exchange.import_archive(source)

"""Offline orchestration for idempotent, partially successful news ingestion."""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from difflib import SequenceMatcher
from hashlib import sha256
from types import MappingProxyType
from typing import Protocol, runtime_checkable
from urllib.parse import unquote, urlsplit
from uuid import uuid4

from us_stock_quant.application.news_processing import (
    MATERIAL_TYPES,
    ClusterCandidate,
    EventClusterer,
    ImportanceContext,
    ImportanceEngine,
    TickerResolver,
    classify_event_type,
    normalize_source_item,
    replace_normalized_source_item,
)
from us_stock_quant.application.news_universe import (
    EffectiveNewsUniverse,
    NewsUniverseService,
)
from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.news import (
    NewsEventType,
    NewsEventVersion,
    NewsFetchPage,
    NewsFetchRequest,
    NewsImportance,
    NewsProviderCapabilities,
    NewsRunPhase,
    NewsRunStatus,
    NewsScope,
    NormalizedSourceItem,
    ProviderNewsItem,
    RejectedProviderItem,
    ResolvedSymbol,
)
from us_stock_quant.infrastructure.demo_news_provider import DemoNewsProvider
from us_stock_quant.infrastructure.news_provider_base import (
    DEFAULT_POLICIES,
    NEWS_PROVIDER_CAPABILITIES,
    NewsProviderRegistry,
    ProviderBudgetPolicy,
)
from us_stock_quant.infrastructure.news_repositories import (
    EventSymbolRecord,
    EventVersionRecord,
    NewsEventRecord,
    NewsRepository,
    NewsRunRecord,
    ProviderCursorRecord,
    ProviderPageCommit,
    ProviderRunRecord,
    QuarantineRecord,
    SourceItemRecord,
    StreamRunCommit,
    source_payload_equivalent,
)
from us_stock_quant.infrastructure.news_repositories import (
    NewsRunResult as RepositoryNewsRunResult,
)
from us_stock_quant.infrastructure.provider_errors import ProviderError

_PROVIDER_NAMES = frozenset((*NEWS_PROVIDER_CAPABILITIES, "demo"))
_FAILURE_STATES = frozenset({"failed", "unavailable", "rate_limited", "degraded"})
_TERMINAL_SKIP_REASONS = frozenset(
    {
        "calendar_closed",
        "daily_budget_exhausted",
        "per_run_budget_exhausted",
        "per_second_budget_exhausted",
    }
)
_SAFE_IDENTIFIER = re.compile(r"^[A-Za-z0-9._:/=-]{1,256}$")
_SENSITIVE_TEXT = re.compile(r"key|secret|token|authorization|password|bearer", re.IGNORECASE)
_VALIDATION_FIELDS = frozenset(
    {
        "content_type",
        "excerpt",
        "json",
        "provider",
        "published_at",
        "schema",
        "symbols",
        "title",
        "url",
    }
)
_SAFE_PROVIDER_CATEGORIES = frozenset(
    {
        "authentication",
        "invalid_response",
        "provider_error",
        "rate_limited",
        "schema_changed",
        "unavailable",
    }
)
_SHA256 = re.compile(r"^[0-9a-fA-F]{64}$")
_HOSTNAME = re.compile(r"^[A-Za-z0-9.-]{1,253}$")


class SessionCalendar(Protocol):
    def is_session(self, session: date) -> bool: ...


def _aware(value: datetime, field_name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")
    return value.astimezone(UTC)


def _bounded(value: str, field_name: str, maximum: int) -> str:
    if not isinstance(value, str) or not (normalized := value.strip()):
        raise ValueError(f"{field_name} must be nonblank")
    if len(normalized) > maximum or any(ord(character) < 32 for character in normalized):
        raise ValueError(f"{field_name} is invalid")
    return normalized


@dataclass(frozen=True, slots=True)
class NewsRunRequest:
    mode: DataMode
    phase: NewsRunPhase
    since: datetime
    until: datetime
    providers: tuple[str, ...]
    scope: NewsScope
    slot: str
    scheduled_for: datetime | None = None
    generic_run_id: str | None = None
    provider_since: Mapping[str, datetime] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "mode", DataMode(self.mode))
        object.__setattr__(self, "phase", NewsRunPhase(self.phase))
        since = _aware(self.since, "since")
        until = _aware(self.until, "until")
        if since > until:
            raise ValueError("since must not be after until")
        object.__setattr__(self, "since", since)
        object.__setattr__(self, "until", until)
        providers = tuple(self.providers)
        if not providers:
            raise ValueError("providers must not be empty")
        if len(set(providers)) != len(providers):
            raise ValueError("providers must be unique")
        if any(provider not in _PROVIDER_NAMES for provider in providers):
            raise ValueError("unknown news provider")
        object.__setattr__(self, "providers", providers)
        object.__setattr__(self, "scope", NewsScope(self.scope))
        object.__setattr__(self, "slot", _bounded(self.slot, "slot", 80))
        if self.scheduled_for is not None:
            object.__setattr__(self, "scheduled_for", _aware(self.scheduled_for, "scheduled_for"))
        if self.generic_run_id is not None:
            object.__setattr__(
                self,
                "generic_run_id",
                _bounded(self.generic_run_id, "generic_run_id", 128),
            )
        provider_since = dict(self.provider_since or {})
        if any(provider not in providers for provider in provider_since):
            raise ValueError("provider since contains an unselected provider")
        normalized_since: dict[str, datetime] = {}
        for provider, value in provider_since.items():
            normalized = _aware(value, f"provider since for {provider}")
            if normalized > until:
                raise ValueError("provider since must not be after until")
            normalized_since[provider] = normalized
        object.__setattr__(self, "provider_since", MappingProxyType(normalized_since))

    def scope_for(self, provider: str) -> str:
        if provider == "demo":
            return "market"
        capabilities = NEWS_PROVIDER_CAPABILITIES[provider]
        return "market" if capabilities.market_wide else self.scope.value

    def since_for(self, provider: str) -> datetime:
        return self.provider_since.get(provider, self.since)  # type: ignore[union-attr]


@dataclass(frozen=True, slots=True)
class NewsRunResult:
    run_id: str
    status: NewsRunStatus
    universe_id: str
    source_count: int
    event_count: int
    symbol_count: int
    symbols_pending: int
    unmatched_count: int
    affected_symbol_count: int
    provider_statuses: Mapping[str, str]
    analysis_event_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "status", NewsRunStatus(self.status))
        for field_name in (
            "source_count",
            "event_count",
            "symbol_count",
            "symbols_pending",
            "unmatched_count",
            "affected_symbol_count",
        ):
            value = getattr(self, field_name)
            if isinstance(value, bool) or value < 0:
                raise ValueError(f"{field_name} must not be negative")
        object.__setattr__(
            self,
            "provider_statuses",
            MappingProxyType(dict(self.provider_statuses)),
        )
        object.__setattr__(self, "analysis_event_ids", tuple(self.analysis_event_ids))


@runtime_checkable
class BudgetAwareNewsProvider(Protocol):
    def fetch_with_budget(
        self, request: NewsFetchRequest, *, requests_remaining: int
    ) -> NewsFetchPage: ...


@dataclass(frozen=True, slots=True)
class _PreparedPage:
    sources: tuple[SourceItemRecord, ...]
    quarantines: tuple[QuarantineRecord, ...]
    events: tuple[EventVersionRecord, ...]
    unmatched_count: int
    affected_symbols: frozenset[str]
    analysis_event_ids: tuple[str, ...]


def should_analyze(event: EventVersionRecord | NewsEventVersion) -> bool:
    return event.importance in {NewsImportance.CRITICAL, NewsImportance.HIGH} or any(
        symbol.is_holding or symbol.is_top30 for symbol in event.symbols
    )


def _source_id(item: NormalizedSourceItem) -> tuple[str, str]:
    vendor_id = item.provider_item_id
    if (
        vendor_id is not None
        and _SAFE_IDENTIFIER.fullmatch(vendor_id)
        and not _SENSITIVE_TEXT.search(vendor_id)
        and "?" not in vendor_id
    ):
        key = f"{item.provider}\n{vendor_id}"
    else:
        key = "\n".join(
            (
                item.provider,
                item.canonical_url,
                item.content_hash,
                item.published_at.isoformat(),
            )
        )
    digest = sha256(key.encode()).hexdigest()
    return f"news-src-{digest[:24]}", digest


def _normalized_from_record(item: SourceItemRecord) -> NormalizedSourceItem:
    return NormalizedSourceItem(
        provider=item.provider,
        provider_item_id=item.provider_item_id,
        source_name=item.source_name,
        canonical_url=item.canonical_url,
        title=item.title,
        excerpt=item.excerpt,
        published_at=item.published_at,
        fetched_at=item.fetched_at,
        content_hash=item.content_hash,
        symbols=(),
        is_official=item.is_official,
        metadata=item.metadata,
        event_at=item.event_at,
    )


def _source_record(item: NormalizedSourceItem) -> SourceItemRecord:
    identifier, idempotency_key = _source_id(item)
    return SourceItemRecord(
        id=identifier,
        provider=item.provider,
        provider_item_id=_safe_provider_item_id(item.provider_item_id),
        idempotency_key=idempotency_key,
        source_name=item.source_name,
        canonical_url=item.canonical_url,
        title=item.title,
        excerpt=item.excerpt,
        published_at=item.published_at,
        event_at=item.event_at,
        fetched_at=item.fetched_at,
        content_hash=item.content_hash,
        is_official=item.is_official,
        metadata=dict(item.metadata),
    )


def _domain_event(record: NewsEventRecord) -> NewsEventVersion:
    synthetic_source_ids = tuple(
        sorted(
            f"{source.provider}:{source.provider_item_id or source.content_hash}"
            for source in record.sources
        )
    )
    event = record.event
    return NewsEventVersion(
        id=event.id,
        cluster_id=event.cluster_id,
        version=event.version,
        title=event.title,
        summary=event.summary,
        event_type=event.event_type,
        importance=event.importance,
        importance_score=event.importance_score,
        importance_contributions=event.importance_reasons,
        official=event.official,
        conflicting_sources=event.conflicting_sources,
        low_confidence=event.low_confidence,
        published_at=event.published_at,
        first_seen_at=event.first_seen_at,
        last_seen_at=event.last_seen_at,
        source_ids=synthetic_source_ids,
        symbols=tuple(
            ResolvedSymbol(symbol.ticker, symbol.confidence, symbol.match_basis)
            for symbol in event.symbols
        ),
        event_at=event.event_at,
    )


def _explicit_symbols(item: ProviderNewsItem) -> frozenset[str]:
    result = set(item.symbols)
    metadata_symbol = item.metadata.get("symbol")
    if isinstance(metadata_symbol, str) and metadata_symbol.strip():
        result.add(metadata_symbol.strip().upper().replace(".", "-"))
    entities = item.metadata.get("entities")
    if isinstance(entities, tuple):
        for entity in entities:
            if isinstance(entity, Mapping):
                symbol = entity.get("symbol")
                if isinstance(symbol, str) and symbol.strip():
                    result.add(symbol.strip().upper().replace(".", "-"))
    return frozenset(result)


def _safe_provider_item_id(value: str | None) -> str | None:
    if (
        value is not None
        and _SAFE_IDENTIFIER.fullmatch(value)
        and not _SENSITIVE_TEXT.search(value)
        and "?" not in value
    ):
        return value
    return None


def _safe_host(url: str | None) -> str | None:
    if not isinstance(url, str):
        return None
    try:
        parsed = urlsplit(url)
        if (
            parsed.scheme.lower() not in {"http", "https"}
            or parsed.hostname is None
            or parsed.username is not None
            or parsed.password is not None
            or "@" in unquote(parsed.netloc)
        ):
            return None
        host = parsed.hostname.lower()
        return host if len(host) <= 253 else None
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _quarantine(
    *,
    run_id: str,
    provider: str,
    page_number: int,
    index: int,
    provider_item_id: str | None,
    title: str | None,
    url: str | None,
    title_hash: str | None = None,
    url_host: str | None = None,
    fields: tuple[str, ...],
    now: datetime,
    reason: str = "invalid_provider_item",
) -> QuarantineRecord:
    payload: dict[str, object] = {}
    safe_id = _safe_provider_item_id(provider_item_id)
    if safe_id is not None:
        payload["provider_item_id"] = safe_id
    if isinstance(title, str):
        payload["title_hash"] = sha256(title.encode()).hexdigest()
    elif isinstance(title_hash, str) and _SHA256.fullmatch(title_hash):
        payload["title_hash"] = title_hash.lower()
    host = _safe_host(url)
    if (
        host is None
        and isinstance(url_host, str)
        and _HOSTNAME.fullmatch(url_host)
        and ".." not in url_host
    ):
        host = url_host.lower()
    if host is not None:
        payload["url_host"] = host
    normalized_fields = tuple(
        dict.fromkeys(field for field in fields if field in _VALIDATION_FIELDS)
    ) or ("schema",)
    payload["validation_fields"] = list(normalized_fields)
    digest = sha256(f"{run_id}\n{provider}\n{page_number}\n{index}".encode()).hexdigest()
    return QuarantineRecord(
        id=f"news-quarantine-{digest[:24]}",
        run_id=run_id,
        provider=provider,
        reason=reason,
        safe_payload=payload,
        created_at=now,
    )


def _rejected_quarantine(
    rejected: RejectedProviderItem,
    *,
    run_id: str,
    provider: str,
    page_number: int,
    index: int,
    now: datetime,
) -> QuarantineRecord:
    safe = rejected.safe_fields
    fields_value = safe.get("validation_fields") or safe.get("field_names")
    fields = (
        tuple(field for field in fields_value if isinstance(field, str))
        if isinstance(fields_value, tuple)
        else ("schema",)
    )
    return _quarantine(
        run_id=run_id,
        provider=provider,
        page_number=page_number,
        index=index,
        provider_item_id=rejected.provider_item_id,
        title=None,
        url=None,
        title_hash=(safe.get("title_hash") if isinstance(safe.get("title_hash"), str) else None),
        url_host=(safe.get("url_host") if isinstance(safe.get("url_host"), str) else None),
        fields=fields,
        now=now,
        reason="provider_rejected",
    )


def _event_type(sources: tuple[NormalizedSourceItem, ...]) -> NewsEventType:
    classified = [(source, classify_event_type(source)) for source in sources]
    return min(
        classified,
        key=lambda entry: (
            0
            if entry[0].is_official and entry[1] in MATERIAL_TYPES
            else 1
            if entry[1] in MATERIAL_TYPES
            else 2
            if entry[0].is_official
            else 3,
            entry[1].value,
            entry[0].provider,
            entry[0].published_at,
        ),
    )[1]


class NewsRunCoordinator:
    def __init__(
        self,
        universes: NewsUniverseService,
        repository: NewsRepository,
        registry: NewsProviderRegistry,
        *,
        demo_provider: DemoNewsProvider | None = None,
        policies: Mapping[str, ProviderBudgetPolicy] | None = None,
        clock: Callable[[], datetime] | None = None,
        calendar: SessionCalendar | None = None,
    ) -> None:
        self.universes = universes
        self.repository = repository
        self.registry = registry
        self.demo_provider = demo_provider
        self.policies = {**DEFAULT_POLICIES, **dict(policies or {})}
        self.clock = clock or (lambda: datetime.now(UTC))
        self.calendar = calendar or TradingCalendar()
        self.resolver = TickerResolver()
        self.clusterer = EventClusterer()
        self.importance = ImportanceEngine()

    def ingest_stream_item(self, item: ProviderNewsItem) -> NewsRunResult:
        if item.provider != "alpaca":
            raise ValueError("stream item provider must be alpaca")
        universe = self.universes.resolve(DataMode.LIVE)
        now = _aware(self.clock(), "clock")
        run_id = f"news-run-{uuid4().hex[:20]}"
        run = NewsRunRecord(
            id=run_id,
            generic_run_id=None,
            phase=NewsRunPhase.INCREMENTAL,
            mode=DataMode.LIVE,
            slot="alpaca-stream",
            scheduled_for=now,
            started_at=now,
            completed_at=None,
            status=NewsRunStatus.RUNNING,
            universe_id=universe.snapshot_id,
            requested_providers=("alpaca",),
            source_count=0,
            event_count=0,
            symbol_count=0,
            unmatched_count=0,
            report_id=None,
            error_summary=None,
        )
        previous = self.repository.get_cursor("alpaca", "stream")
        previous_timestamp: datetime | None = None
        if previous is not None and previous.cursor is not None and len(previous.cursor) <= 64:
            try:
                candidate = datetime.fromisoformat(previous.cursor.replace("Z", "+00:00"))
                if candidate.tzinfo is not None and candidate.utcoffset() is not None:
                    previous_timestamp = candidate.astimezone(UTC)
            except (TypeError, ValueError, OverflowError, OSError):
                pass
        cursor_timestamp = max(
            value for value in (previous_timestamp, item.published_at) if value is not None
        )
        page = NewsFetchPage(
            items=(item,),
            next_cursor=None,
            request_count=0,
            exhausted=True,
            covered_symbols=(),
        )
        prepared = self._prepare_page(
            page=page,
            universe=universe,
            run_id=run_id,
            provider_name="alpaca",
            page_number=0,
            now=now,
            since=item.published_at,
            until=now,
        )
        next_cursor = ProviderCursorRecord(
            provider="alpaca",
            scope="stream",
            cursor=cursor_timestamp.isoformat(),
            last_success_at=now,
            budget_date=None,
            requests_used=0,
            consecutive_failures=0,
            circuit_open_until=None,
            updated_at=now,
        )
        affected = len(prepared.affected_symbols)
        provider_run = ProviderRunRecord(
            run_id=run_id,
            provider="alpaca",
            status="succeeded",
            requests_used=0,
            items_received=1,
            items_added=len(prepared.sources),
            symbols_polled=affected,
            symbols_pending=max(0, len(universe.identities) - affected),
            cursor_before=previous.cursor if previous is not None else None,
            cursor_after=next_cursor.cursor,
            last_success_at=now,
            retry_after=None,
            error=None,
        )
        terminal = RepositoryNewsRunResult(
            status=NewsRunStatus.SUCCEEDED,
            completed_at=_aware(self.clock(), "clock"),
            source_count=len(prepared.sources),
            event_count=len(prepared.events),
            symbol_count=affected,
            unmatched_count=prepared.unmatched_count,
            report_id=None,
            error_summary=None,
        )
        committed = self.repository.commit_stream_run(
            StreamRunCommit(
                run=run,
                page=ProviderPageCommit(
                    sources=prepared.sources,
                    quarantines=prepared.quarantines,
                    events=prepared.events,
                    cursor=next_cursor,
                ),
                provider_run=provider_run,
                result=terminal,
            )
        )
        analysis_ids = tuple(sorted(prepared.analysis_event_ids)) if committed.event_count else ()
        return NewsRunResult(
            run_id=run_id,
            status=NewsRunStatus.SUCCEEDED,
            universe_id=universe.snapshot_id,
            source_count=committed.source_count,
            event_count=committed.event_count,
            symbol_count=affected,
            symbols_pending=max(0, len(universe.identities) - affected),
            unmatched_count=prepared.unmatched_count,
            affected_symbol_count=affected,
            provider_statuses={"alpaca": "succeeded"},
            analysis_event_ids=analysis_ids,
        )

    def run(self, request: NewsRunRequest) -> NewsRunResult:
        if "demo" in request.providers and request.mode is not DataMode.DEMO:
            raise ValueError("demo provider requires demo mode")
        universe = self.universes.resolve(request.mode)
        now = _aware(self.clock(), "clock")
        run_id = f"news-run-{uuid4().hex[:20]}"
        self.repository.create_run(
            NewsRunRecord(
                id=run_id,
                generic_run_id=request.generic_run_id,
                phase=request.phase,
                mode=request.mode,
                slot=request.slot,
                scheduled_for=request.scheduled_for,
                started_at=now,
                completed_at=None,
                status=NewsRunStatus.RUNNING,
                universe_id=universe.snapshot_id,
                requested_providers=request.providers,
                source_count=0,
                event_count=0,
                symbol_count=0,
                unmatched_count=0,
                report_id=None,
                error_summary=None,
            )
        )

        source_count = 0
        event_count = 0
        unmatched_count = 0
        covered_symbols: set[str] = set()
        affected_symbols: set[str] = set()
        analysis_event_ids: set[str] = set()
        provider_statuses: dict[str, str] = {}
        provider_skip_reasons: dict[str, str] = {}
        selected = dict(
            self.registry.selected(
                tuple(provider for provider in request.providers if provider != "demo")
            )
        )

        for provider_name in request.providers:
            provider = self.demo_provider if provider_name == "demo" else selected[provider_name]
            capabilities = (
                NewsProviderCapabilities(True, True, no_sla=True)
                if provider_name == "demo"
                else NEWS_PROVIDER_CAPABILITIES[provider_name]
            )
            scope = request.scope_for(provider_name)
            cursor_before = self.repository.get_cursor(provider_name, scope)
            initial_cursor_value = cursor_before.cursor if cursor_before else None
            if provider is None:
                status = "unconfigured"
                provider_statuses[provider_name] = status
                self.repository.add_provider_run(
                    ProviderRunRecord(
                        run_id=run_id,
                        provider=provider_name,
                        status=status,
                        requests_used=0,
                        items_received=0,
                        items_added=0,
                        symbols_polled=0,
                        symbols_pending=(
                            0
                            if capabilities.market_wide and not capabilities.symbol_scoped
                            else len(universe.identities)
                        ),
                        cursor_before=initial_cursor_value,
                        cursor_after=initial_cursor_value,
                        last_success_at=cursor_before.last_success_at if cursor_before else None,
                        retry_after=None,
                        error=None,
                    )
                )
                continue
            provider_result, provider_counts = self._run_provider(
                request=request,
                universe=universe,
                run_id=run_id,
                provider_name=provider_name,
                provider=provider,
                capabilities=capabilities,
                cursor_before=cursor_before,
                now=now,
            )
            self.repository.add_provider_run(provider_result)
            provider_statuses[provider_name] = provider_result.status
            if (
                provider_result.status == "skipped"
                and provider_result.error is not None
                and isinstance(provider_result.error.get("reason_code"), str)
            ):
                provider_skip_reasons[provider_name] = provider_result.error["reason_code"]
            source_count += provider_counts["source_count"]
            event_count += provider_counts["event_count"]
            unmatched_count += provider_counts["unmatched_count"]
            covered_symbols.update(provider_counts["covered_symbols"])
            affected_symbols.update(provider_counts["affected_symbols"])
            analysis_event_ids.update(provider_counts["analysis_event_ids"])

        success_count = sum(status == "succeeded" for status in provider_statuses.values())
        failure_count = sum(status in _FAILURE_STATES for status in provider_statuses.values())
        if (
            provider_statuses
            and all(status == "skipped" for status in provider_statuses.values())
            and all(
                provider_skip_reasons.get(provider) in _TERMINAL_SKIP_REASONS
                for provider in provider_statuses
            )
        ):
            status = NewsRunStatus.SKIPPED
        elif success_count and not failure_count:
            status = NewsRunStatus.SUCCEEDED
        elif success_count and failure_count:
            status = NewsRunStatus.PARTIAL
        elif event_count > 0 or self.repository.has_usable_event_cache(request.mode):
            status = NewsRunStatus.PARTIAL
        else:
            status = NewsRunStatus.FAILED

        symbols_pending = max(0, len(universe.identities) - len(covered_symbols))
        errors = [
            {"provider": provider, "provider_state": provider_status}
            for provider, provider_status in provider_statuses.items()
            if provider_status in _FAILURE_STATES
        ]
        self.repository.finish_run(
            run_id,
            RepositoryNewsRunResult(
                status=status,
                completed_at=_aware(self.clock(), "clock"),
                source_count=source_count,
                event_count=event_count,
                symbol_count=len(covered_symbols),
                unmatched_count=unmatched_count,
                report_id=None,
                error_summary={"failures": errors} if errors else None,
            ),
        )
        return NewsRunResult(
            run_id=run_id,
            status=status,
            universe_id=universe.snapshot_id,
            source_count=source_count,
            event_count=event_count,
            symbol_count=len(covered_symbols),
            symbols_pending=symbols_pending,
            unmatched_count=unmatched_count,
            affected_symbol_count=len(affected_symbols),
            provider_statuses=provider_statuses,
            analysis_event_ids=tuple(sorted(analysis_event_ids)),
        )

    def _run_provider(
        self,
        *,
        request: NewsRunRequest,
        universe: EffectiveNewsUniverse,
        run_id: str,
        provider_name: str,
        provider: object,
        capabilities: NewsProviderCapabilities,
        cursor_before: ProviderCursorRecord | None,
        now: datetime,
    ) -> tuple[ProviderRunRecord, dict[str, object]]:
        scope = request.scope_for(provider_name)
        since = request.since_for(provider_name)
        current = cursor_before or ProviderCursorRecord(
            provider=provider_name,
            scope=scope,
            cursor=None,
            last_success_at=None,
            budget_date=None,
            requests_used=0,
            consecutive_failures=0,
            circuit_open_until=None,
            updated_at=now,
        )
        initial_cursor = current.cursor
        provider_sources = 0
        provider_events = 0
        provider_unmatched = 0
        items_received = 0
        run_requests = 0
        covered: set[str] = set()
        affected: set[str] = set()
        analysis_ids: set[str] = set()
        retry_after: datetime | None = None
        error_summary: dict[str, object] | None = None

        if current.circuit_open_until is not None and current.circuit_open_until > now:
            status = "skipped"
            retry_after = current.circuit_open_until
            error_summary = {"reason_code": "circuit_open"}
        else:
            policy = self.policies.get(provider_name)
            daily_base = (
                current.requests_used
                if policy is not None
                and policy.window == "daily"
                and current.budget_date == request.until.date()
                else 0
            )
            remaining = policy.cap - daily_base if policy is not None else 1_000_000
            if policy is not None and policy.window == "per_run":
                remaining = policy.cap
            if policy is not None and policy.window == "per_second":
                remaining = policy.cap
            if remaining <= 0:
                status = "skipped"
                assert policy is not None
                error_summary = {"reason_code": f"{policy.window}_budget_exhausted"}
            else:
                status = "succeeded"
                page_number = 0
                seen_cursors = {current.cursor} if current.cursor is not None else set()
                while True:
                    if policy is not None and policy.window in {"daily", "per_run"}:
                        remaining = policy.cap - daily_base - run_requests
                        if remaining <= 0:
                            break
                    try:
                        fetch_request = NewsFetchRequest(
                            since=since,
                            until=request.until,
                            universe=universe.identities,
                            cursor=current.cursor,
                            limit=100,
                            scope=scope,
                        )
                        if isinstance(provider, BudgetAwareNewsProvider):
                            page = provider.fetch_with_budget(
                                fetch_request, requests_remaining=max(0, remaining)
                            )
                        else:
                            page = provider.fetch(fetch_request)  # type: ignore[attr-defined]
                        if not isinstance(page, NewsFetchPage):
                            raise ValueError("provider returned an invalid page")
                        run_requests += page.request_count
                        items_received += len(page.items) + len(page.rejected)
                        if (
                            policy is not None
                            and policy.window in {"daily", "per_run"}
                            and page.request_count > remaining
                        ):
                            raise ValueError("provider page exceeded its request budget")
                        if not page.exhausted and (
                            page.request_count <= 0
                            or page.next_cursor is None
                            or page.next_cursor == current.cursor
                            or page.next_cursor in seen_cursors
                        ):
                            raise ValueError("provider page did not make forward cursor progress")
                        universe_tickers = {identity.ticker for identity in universe.identities}
                        if not set(page.covered_symbols).issubset(universe_tickers):
                            raise ValueError("provider covered symbols outside the universe")
                        prepared = self._prepare_page(
                            page=page,
                            universe=universe,
                            run_id=run_id,
                            provider_name=provider_name,
                            page_number=page_number,
                            now=now,
                            since=since,
                            until=request.until,
                        )
                        cursor_requests = (
                            daily_base + run_requests
                            if policy is not None and policy.window == "daily"
                            else run_requests
                        )
                        next_cursor = ProviderCursorRecord(
                            provider=provider_name,
                            scope=scope,
                            cursor=page.next_cursor,
                            last_success_at=now,
                            budget_date=request.until.date(),
                            requests_used=cursor_requests,
                            consecutive_failures=0,
                            circuit_open_until=None,
                            updated_at=now,
                        )
                        committed = self.repository.commit_provider_page(
                            ProviderPageCommit(
                                sources=prepared.sources,
                                quarantines=prepared.quarantines,
                                events=prepared.events,
                                cursor=next_cursor,
                            )
                        )
                    except ProviderError as error:
                        run_requests += error.consumed_requests
                        status = self._provider_error_status(error)
                        safe_category = (
                            error.category
                            if isinstance(error.category, str)
                            and error.category in _SAFE_PROVIDER_CATEGORIES
                            else "provider_error"
                        )
                        safe_retryable = error.retryable is True
                        error_summary = {
                            "category": safe_category,
                            "retryable": safe_retryable,
                        }
                        safe_status_code = (
                            error.status_code
                            if isinstance(error.status_code, int)
                            and not isinstance(error.status_code, bool)
                            and 100 <= error.status_code <= 599
                            else None
                        )
                        if safe_status_code is not None:
                            error_summary["status_code"] = safe_status_code
                        retry_seconds = error.retry_after_seconds
                        if (
                            isinstance(retry_seconds, (int, float))
                            and not isinstance(retry_seconds, bool)
                            and math.isfinite(float(retry_seconds))
                            and 0 <= float(retry_seconds) <= 86_400
                        ):
                            retry_after = now + timedelta(seconds=float(retry_seconds))
                        current = self._record_failure(
                            replace(
                                current,
                                budget_date=request.until.date(),
                                requests_used=(
                                    daily_base + run_requests
                                    if policy is not None and policy.window == "daily"
                                    else run_requests
                                ),
                            ),
                            now,
                            retry_after,
                        )
                        self.repository.upsert_cursor(current)
                        break
                    except Exception:
                        status = "failed"
                        error_summary = {"category": "validation", "retryable": False}
                        current = self._record_failure(
                            replace(
                                current,
                                budget_date=request.until.date(),
                                requests_used=(
                                    daily_base + run_requests
                                    if policy is not None and policy.window == "daily"
                                    else run_requests
                                ),
                            ),
                            now,
                            None,
                        )
                        self.repository.upsert_cursor(current)
                        break

                    page_number += 1
                    current = next_cursor
                    provider_sources += committed.source_count
                    provider_events += committed.event_count
                    provider_unmatched += prepared.unmatched_count
                    covered.update(page.covered_symbols)
                    affected.update(prepared.affected_symbols)
                    if committed.event_count:
                        analysis_ids.update(prepared.analysis_event_ids)
                    if page.next_cursor is not None:
                        seen_cursors.add(page.next_cursor)
                    if page.exhausted:
                        break

        symbols_pending = (
            0
            if capabilities.market_wide and not capabilities.symbol_scoped
            else max(0, len(universe.identities) - len(covered))
        )
        result = ProviderRunRecord(
            run_id=run_id,
            provider=provider_name,
            status=status,
            requests_used=run_requests,
            items_received=items_received,
            items_added=provider_sources,
            symbols_polled=len(covered),
            symbols_pending=symbols_pending,
            cursor_before=initial_cursor,
            cursor_after=current.cursor,
            last_success_at=current.last_success_at,
            retry_after=retry_after,
            error=error_summary,
        )
        return result, {
            "source_count": provider_sources,
            "event_count": provider_events,
            "unmatched_count": provider_unmatched,
            "covered_symbols": frozenset(covered),
            "affected_symbols": frozenset(affected),
            "analysis_event_ids": frozenset(analysis_ids),
        }

    @staticmethod
    def _provider_error_status(error: ProviderError) -> str:
        status_code = (
            error.status_code
            if isinstance(error.status_code, int) and not isinstance(error.status_code, bool)
            else None
        )
        category = error.category if isinstance(error.category, str) else "provider_error"
        if status_code == 429 or category == "rate_limited":
            return "rate_limited"
        if status_code in {401, 403} or category == "authentication":
            return "unavailable"
        if error.retryable is True or (status_code is not None and 500 <= status_code <= 599):
            return "degraded"
        if category == "unavailable":
            return "unavailable"
        return "failed"

    @staticmethod
    def _record_failure(
        cursor: ProviderCursorRecord,
        now: datetime,
        retry_after: datetime | None,
    ) -> ProviderCursorRecord:
        failures = cursor.consecutive_failures + 1
        circuit = now + timedelta(minutes=15) if failures >= 3 else None
        if retry_after is not None and (circuit is None or retry_after > circuit):
            circuit = retry_after
        return replace(
            cursor,
            consecutive_failures=failures,
            circuit_open_until=circuit,
            updated_at=now,
        )

    def _prepare_page(
        self,
        *,
        page: NewsFetchPage,
        universe: EffectiveNewsUniverse,
        run_id: str,
        provider_name: str,
        page_number: int,
        now: datetime,
        since: datetime,
        until: datetime,
    ) -> _PreparedPage:
        quarantines = [
            _rejected_quarantine(
                rejected,
                run_id=run_id,
                provider=provider_name,
                page_number=page_number,
                index=index,
                now=now,
            )
            for index, rejected in enumerate(page.rejected)
        ]
        valid: list[tuple[NormalizedSourceItem, SourceItemRecord, tuple[ResolvedSymbol, ...]]] = []
        universe_tickers = {identity.ticker for identity in universe.identities}
        for item_index, item in enumerate(page.items, start=len(page.rejected)):
            validation_fields: tuple[str, ...] = ()
            if item.provider != provider_name:
                validation_fields = ("provider",)
            elif not _explicit_symbols(item).issubset(universe_tickers):
                validation_fields = ("symbols",)
            elif _safe_host(item.url) is None:
                validation_fields = ("url",)
            if validation_fields:
                quarantines.append(
                    _quarantine(
                        run_id=run_id,
                        provider=provider_name,
                        page_number=page_number,
                        index=item_index,
                        provider_item_id=item.provider_item_id,
                        title=item.title,
                        url=item.url,
                        fields=validation_fields,
                        now=now,
                    )
                )
                continue
            normalized = normalize_source_item(item)
            normalized = replace_normalized_source_item(
                normalized,
                provider_item_id=_safe_provider_item_id(normalized.provider_item_id),
            )
            symbols = self.resolver.resolve(normalized, universe.identities)
            normalized = replace_normalized_source_item(
                normalized,
                symbols=tuple(symbol.ticker for symbol in symbols),
            )
            source_record = _source_record(normalized)
            stored_source = self.repository.get_source_by_idempotency_key(
                source_record.idempotency_key
            )
            if stored_source is not None and not source_payload_equivalent(
                stored_source, source_record
            ):
                safe_payload: dict[str, object] = {"reason_code": "material_payload_changed"}
                if source_record.provider_item_id is not None:
                    safe_payload["provider_item_id"] = source_record.provider_item_id
                digest = sha256(
                    f"{run_id}\n{provider_name}\n{page_number}\n{item_index}".encode()
                ).hexdigest()
                quarantines.append(
                    QuarantineRecord(
                        id=f"news-quarantine-{digest[:24]}",
                        run_id=run_id,
                        provider=provider_name,
                        reason="source_idempotency_collision",
                        safe_payload=safe_payload,
                        created_at=now,
                    )
                )
                continue
            valid.append((normalized, source_record, symbols))

        candidates = self.repository.latest_event_candidates(
            since=since - timedelta(hours=36),
            until=until + timedelta(minutes=5),
            limit=5000,
        )
        states = {candidate.event.cluster_id: candidate for candidate in candidates}
        events: list[EventVersionRecord] = []
        unmatched = 0
        affected: set[str] = set()
        analysis_ids: list[str] = []

        for normalized, source_record, resolved in valid:
            if not resolved:
                unmatched += 1
            cluster_candidates = tuple(
                ClusterCandidate(
                    candidate.event.cluster_id,
                    replace_normalized_source_item(
                        _normalized_from_record(source),
                        symbols=tuple(symbol.ticker for symbol in candidate.event.symbols),
                    ),
                    tuple(
                        ResolvedSymbol(symbol.ticker, symbol.confidence, symbol.match_basis)
                        for symbol in candidate.event.symbols
                    ),
                )
                for candidate in states.values()
                for source in candidate.sources
            )
            cluster_id = self.clusterer.assign(normalized, cluster_candidates)
            if cluster_id is None:
                cluster_id = self.clusterer.cluster_id_for(normalized)
            previous_record = states.get(cluster_id)
            source_by_id = (
                {source.id: source for source in previous_record.sources}
                if previous_record is not None
                else {}
            )
            source_by_id[source_record.id] = source_record
            all_source_records = tuple(sorted(source_by_id.values(), key=lambda item: item.id))
            previous_symbols = (
                tuple(symbol.ticker for symbol in previous_record.event.symbols)
                if previous_record is not None
                else ()
            )
            current_symbols = tuple(symbol.ticker for symbol in resolved)
            all_sources = tuple(
                replace_normalized_source_item(
                    _normalized_from_record(source),
                    symbols=(
                        current_symbols if source.id == source_record.id else previous_symbols
                    ),
                )
                for source in all_source_records
            )
            symbol_by_ticker: dict[str, ResolvedSymbol] = {}
            for source in all_sources:
                for symbol in self.resolver.resolve(source, universe.identities):
                    existing = symbol_by_ticker.get(symbol.ticker)
                    if existing is None or symbol.confidence > existing.confidence:
                        symbol_by_ticker[symbol.ticker] = symbol
            symbols = tuple(
                sorted(symbol_by_ticker.values(), key=lambda item: (-item.confidence, item.ticker))
            )
            identity_by_ticker = {identity.ticker: identity for identity in universe.identities}
            holding = any(identity_by_ticker[symbol.ticker].is_holding for symbol in symbols)
            top30 = any(identity_by_ticker[symbol.ticker].is_top30 for symbol in symbols)
            conflicting = any(
                SequenceMatcher(None, left.title.casefold(), right.title.casefold()).ratio() < 0.5
                for index, left in enumerate(all_sources)
                for right in all_sources[index + 1 :]
            )
            event_type = _event_type(all_sources)
            importance = self.importance.score(
                ImportanceContext(
                    event_type=event_type,
                    official=any(source.is_official for source in all_sources),
                    holding=holding,
                    top30=top30,
                    independent_sources=len({source.provider for source in all_sources}),
                    affected_symbols=len(symbols),
                    age_hours=max(
                        0.0,
                        (now - min(source.published_at for source in all_sources)).total_seconds()
                        / 3600,
                    ),
                    conflicting_sources=conflicting,
                    minimum_symbol_confidence=(
                        min(symbol.confidence for symbol in symbols) if symbols else 1.0
                    ),
                    sector_wide=len(symbols) >= 3,
                )
            )
            previous = _domain_event(previous_record) if previous_record is not None else None
            version = self.clusterer.version(
                previous,
                cluster_id,
                all_sources,
                symbols,
                event_type,
                importance,
                now,
            )
            if previous is not None and version == previous:
                continue
            event_record = EventVersionRecord(
                id=version.id,
                cluster_id=version.cluster_id,
                version=version.version,
                title=version.title,
                summary=version.summary,
                event_type=version.event_type,
                importance=version.importance,
                importance_score=version.importance_score,
                importance_reasons=version.importance_contributions,
                official=version.official,
                conflicting_sources=version.conflicting_sources,
                low_confidence=version.low_confidence,
                published_at=version.published_at,
                event_at=version.event_at,
                first_seen_at=version.first_seen_at,
                last_seen_at=version.last_seen_at,
                created_at=now,
                source_ids=tuple(source.id for source in all_source_records),
                symbols=tuple(
                    EventSymbolRecord(
                        ticker=symbol.ticker,
                        confidence=symbol.confidence,
                        match_basis=symbol.match_basis,
                        is_holding=identity_by_ticker[symbol.ticker].is_holding,
                        is_top30=identity_by_ticker[symbol.ticker].is_top30,
                    )
                    for symbol in version.symbols
                ),
            )
            events.append(event_record)
            affected.update(symbol.ticker for symbol in event_record.symbols)
            if should_analyze(event_record):
                analysis_ids.append(event_record.id)
            states[cluster_id] = NewsEventRecord(event_record, all_source_records, None)

        return _PreparedPage(
            sources=tuple(record for _normalized, record, _symbols in valid),
            quarantines=tuple(quarantines),
            events=tuple(events),
            unmatched_count=unmatched,
            affected_symbols=frozenset(affected),
            analysis_event_ids=tuple(analysis_ids),
        )

from __future__ import annotations

import base64
import binascii
import json
import math
import re
from collections.abc import Mapping
from contextlib import nullcontext
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import and_, func, literal, or_, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session, aliased

from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.news import (
    ALLOWED_METADATA_KEYS,
    ALLOWED_SAFE_FIELD_KEYS,
    MAX_METADATA_BYTES,
    MAX_SAFE_FIELDS_BYTES,
    ImportanceContribution,
    NewsEventType,
    NewsImportance,
    NewsRunPhase,
    NewsRunStatus,
    NewsScope,
)
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    NewsAiAnalysisORM,
    NewsEventORM,
    NewsEventReviewORM,
    NewsEventSourceORM,
    NewsEventSymbolORM,
    NewsIngestionRunORM,
    NewsProviderCursorORM,
    NewsProviderRunItemORM,
    NewsQuarantineItemORM,
    NewsSourceItemORM,
    NewsUniverseSnapshotORM,
    NewsUniverseSymbolORM,
)

_SENSITIVE_KEY = re.compile(r"key|secret|token|authorization", re.IGNORECASE)
_BEARER_CREDENTIAL = re.compile(r"(?<![a-z0-9_-])bearer\s+", re.IGNORECASE)
_ASSIGNMENT_IDENTIFIER = re.compile(
    r"(?<![a-z0-9_-])(?P<identifier>[a-z0-9_-]{1,500})\s*[:=]", re.IGNORECASE
)
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_SENSITIVE_IDENTIFIER_SEGMENTS = frozenset(
    {"key", "token", "secret", "password", "passwd", "authorization", "apikey"}
)
_SENSITIVE_FLATTENED_NAMES = frozenset({"apikey", "apitoken", "accesstoken"})
_HTTP_URL = re.compile(r"https?://[^\s]+", re.IGNORECASE)
_SAFE_ERROR_KEYS = frozenset(
    {
        "category",
        "code",
        "count",
        "details",
        "failures",
        "field_names",
        "message",
        "operation",
        "provider",
        "provider_state",
        "reason_code",
        "retry_after",
        "retryable",
        "scope",
        "status_code",
        "symbol",
        "symbols",
    }
)
_MAX_SAFE_ERROR_STRING_LENGTH = 500
_MAX_SAFE_ERROR_BYTES = 2048
_AI_STATES = frozenset({"succeeded", "failed"})
_PROVIDER_RUN_STATES = frozenset(
    {
        "succeeded",
        "failed",
        "skipped",
        "unconfigured",
        "unavailable",
        "rate_limited",
        "degraded",
    }
)
_TERMINAL_RUN_STATES = frozenset(
    {
        NewsRunStatus.SUCCEEDED,
        NewsRunStatus.PARTIAL,
        NewsRunStatus.FAILED,
        NewsRunStatus.SKIPPED,
    }
)
_NEWS_UNIVERSE_STATES = frozenset({"latest_screening", "previous_success"})


def _ticker(value: str) -> str:
    normalized = value.strip().upper().replace(".", "-")
    if not normalized:
        raise ValueError("ticker must be nonblank")
    return normalized


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _aware_optional(value: datetime | None) -> datetime | None:
    return _aware(value) if value is not None else None


def _require_aware(value: datetime, field_name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")
    return value.astimezone(UTC)


def _require_aware_optional(value: datetime | None, field_name: str) -> datetime | None:
    return _require_aware(value, field_name) if value is not None else None


def _nonnegative(value: int, field_name: str) -> None:
    if isinstance(value, bool) or value < 0:
        raise ValueError(f"{field_name} must not be negative")


def _copy_json(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("JSON values must be finite")
        return value
    if isinstance(value, Mapping):
        copied: dict[str, Any] = {}
        for key, nested in value.items():
            if not isinstance(key, str):
                raise ValueError("JSON keys must be strings")
            copied[key] = _copy_json(nested)
        return copied
    if isinstance(value, (list, tuple)):
        return [_copy_json(item) for item in value]
    raise ValueError("value must contain only JSON-compatible data")


def _safe_mapping(
    value: Mapping[str, Any], *, allowed_keys: set[str], max_bytes: int, field_name: str
) -> dict[str, Any]:
    copied = _copy_json(value)
    if not isinstance(copied, dict):
        raise ValueError(f"{field_name} must be a mapping")

    def validate_keys(item: Any) -> None:
        if isinstance(item, dict):
            for key, nested in item.items():
                normalized = re.sub(r"[\s-]+", "_", key.strip().lower())
                if (
                    normalized != key
                    or _SENSITIVE_KEY.search(normalized)
                    or normalized not in allowed_keys
                ):
                    raise ValueError(f"{field_name} key {normalized!r} is not allowed")
                validate_keys(nested)
        elif isinstance(item, list):
            for nested in item:
                validate_keys(nested)

    validate_keys(copied)
    encoded = json.dumps(
        copied, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    if len(encoded) > max_bytes:
        raise ValueError(f"{field_name} cannot exceed {max_bytes} UTF-8 bytes")
    return copied


def _copy_safe_error(value: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if value is None:
        return None

    def copy_value(item: Any) -> Any:
        if item is None or isinstance(item, (bool, int)):
            return item
        if isinstance(item, float):
            if not math.isfinite(item):
                raise ValueError("safe error must contain finite JSON values")
            return item
        if isinstance(item, str):
            if len(item) > _MAX_SAFE_ERROR_STRING_LENGTH:
                raise ValueError("safe error strings cannot exceed 500 characters")
            if _BEARER_CREDENTIAL.search(item) or _has_sensitive_assignment(item):
                raise ValueError("safe error contains credential-like text")
            for match in _HTTP_URL.finditer(item):
                url = match.group()
                parsed = urlsplit(url)
                if parsed.username is not None or parsed.password is not None:
                    raise ValueError("safe error URLs cannot include user information")
                if parsed.query or "?" in url.split("#", 1)[0]:
                    raise ValueError("safe error URLs cannot include query parameters")
            return item
        if isinstance(item, Mapping):
            copied: dict[str, Any] = {}
            for key, nested in item.items():
                if not isinstance(key, str):
                    raise ValueError("safe error keys must be strings")
                if _SENSITIVE_KEY.search(key) or key not in _SAFE_ERROR_KEYS:
                    raise ValueError(f"safe error key {key!r} is not allowed")
                copied[key] = copy_value(nested)
            return copied
        if isinstance(item, list):
            return [copy_value(nested) for nested in item]
        raise ValueError("safe error must contain JSON scalars, mappings, and lists only")

    copied = copy_value(value)
    if not isinstance(copied, dict):
        raise ValueError("safe error must be a mapping")
    encoded = json.dumps(
        copied, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    if len(encoded) > _MAX_SAFE_ERROR_BYTES:
        raise ValueError("safe error cannot exceed 2048 UTF-8 bytes")
    return copied


def _has_sensitive_assignment(value: str) -> bool:
    for match in _ASSIGNMENT_IDENTIFIER.finditer(value):
        segments = tuple(
            word.lower()
            for part in re.split(r"[_-]+", match.group("identifier"))
            for word in _CAMEL_BOUNDARY.split(part)
            if word
        )
        if any(segment in _SENSITIVE_IDENTIFIER_SEGMENTS for segment in segments):
            return True
        flattened = "".join(segments)
        if any(name in flattened for name in _SENSITIVE_FLATTENED_NAMES):
            return True
    return False


@dataclass(frozen=True, slots=True)
class UniverseSymbolRecord:
    ticker: str
    name: str
    sector: str | None
    cik: str | None
    rank: int | None
    is_top30: bool
    is_holding: bool

    def __post_init__(self) -> None:
        object.__setattr__(self, "ticker", _ticker(self.ticker))
        if self.rank is not None and self.rank < 1:
            raise ValueError("rank must be at least one")


@dataclass(frozen=True, slots=True)
class NewsUniverseSnapshotRecord:
    id: str
    screening_id: str | None
    market_snapshot_id: str | None
    mode: DataMode
    source_state: str
    identities: tuple[UniverseSymbolRecord, ...]
    created_at: datetime

    def __post_init__(self) -> None:
        object.__setattr__(self, "mode", DataMode(self.mode))
        if self.source_state not in _NEWS_UNIVERSE_STATES:
            raise ValueError("invalid news universe source state")
        object.__setattr__(self, "identities", tuple(self.identities))
        object.__setattr__(self, "created_at", _require_aware(self.created_at, "created_at"))

    @property
    def symbol_count(self) -> int:
        return len(self.identities)


@dataclass(frozen=True, slots=True)
class SourceItemRecord:
    id: str
    provider: str
    provider_item_id: str | None
    idempotency_key: str
    source_name: str
    canonical_url: str
    title: str
    excerpt: str | None
    published_at: datetime
    event_at: datetime | None
    fetched_at: datetime
    content_hash: str
    is_official: bool
    metadata: dict[str, Any]

    def __post_init__(self) -> None:
        if self.excerpt is not None and len(self.excerpt) > 600:
            raise ValueError("excerpt cannot exceed 600 characters")
        object.__setattr__(self, "published_at", _require_aware(self.published_at, "published_at"))
        object.__setattr__(self, "event_at", _require_aware_optional(self.event_at, "event_at"))
        object.__setattr__(self, "fetched_at", _require_aware(self.fetched_at, "fetched_at"))
        object.__setattr__(
            self,
            "metadata",
            _safe_mapping(
                self.metadata,
                allowed_keys=ALLOWED_METADATA_KEYS,
                max_bytes=MAX_METADATA_BYTES,
                field_name="metadata",
            ),
        )


def source_payload_equivalent(left: SourceItemRecord, right: SourceItemRecord) -> bool:
    """Compare immutable source evidence while allowing a later observation time."""

    return replace(left, fetched_at=right.fetched_at) == right


@dataclass(frozen=True, slots=True)
class QuarantineRecord:
    id: str
    run_id: str
    provider: str
    reason: str
    safe_payload: dict[str, Any]
    created_at: datetime

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "safe_payload",
            _safe_mapping(
                self.safe_payload,
                allowed_keys=ALLOWED_SAFE_FIELD_KEYS,
                max_bytes=MAX_SAFE_FIELDS_BYTES,
                field_name="safe_payload",
            ),
        )
        object.__setattr__(self, "created_at", _require_aware(self.created_at, "created_at"))


@dataclass(frozen=True, slots=True)
class EventSymbolRecord:
    ticker: str
    confidence: float
    match_basis: str
    is_holding: bool
    is_top30: bool

    def __post_init__(self) -> None:
        object.__setattr__(self, "ticker", _ticker(self.ticker))
        if isinstance(self.confidence, bool) or not 0 <= self.confidence <= 1:
            raise ValueError("confidence must be between zero and one")


@dataclass(frozen=True, slots=True)
class EventVersionRecord:
    id: str
    cluster_id: str
    version: int
    title: str
    summary: str | None
    event_type: NewsEventType
    importance: NewsImportance
    importance_score: int
    importance_reasons: tuple[ImportanceContribution, ...]
    official: bool
    conflicting_sources: bool
    low_confidence: bool
    published_at: datetime
    event_at: datetime | None
    first_seen_at: datetime
    last_seen_at: datetime
    created_at: datetime
    source_ids: tuple[str, ...]
    symbols: tuple[EventSymbolRecord, ...]

    def __post_init__(self) -> None:
        if self.version < 1:
            raise ValueError("version must be at least one")
        if isinstance(self.importance_score, bool) or not 0 <= self.importance_score <= 100:
            raise ValueError("importance_score must be between zero and 100")
        object.__setattr__(self, "event_type", NewsEventType(self.event_type))
        object.__setattr__(self, "importance", NewsImportance(self.importance))
        object.__setattr__(self, "importance_reasons", tuple(self.importance_reasons))
        object.__setattr__(self, "published_at", _require_aware(self.published_at, "published_at"))
        object.__setattr__(self, "event_at", _require_aware_optional(self.event_at, "event_at"))
        object.__setattr__(
            self, "first_seen_at", _require_aware(self.first_seen_at, "first_seen_at")
        )
        object.__setattr__(self, "last_seen_at", _require_aware(self.last_seen_at, "last_seen_at"))
        object.__setattr__(self, "created_at", _require_aware(self.created_at, "created_at"))
        source_ids = tuple(self.source_ids)
        if not source_ids:
            raise ValueError("news event requires at least one source")
        object.__setattr__(self, "source_ids", source_ids)
        object.__setattr__(self, "symbols", tuple(self.symbols))


@dataclass(frozen=True, slots=True)
class AiAnalysisRecord:
    id: str
    event_id: str
    event_version: int
    prompt_version: str
    model: str
    state: str
    analysis: dict[str, Any]
    safe_error: dict[str, Any] | None
    created_at: datetime

    def __post_init__(self) -> None:
        if self.state not in _AI_STATES:
            raise ValueError("invalid AI analysis state")
        object.__setattr__(self, "analysis", _copy_json(self.analysis))
        object.__setattr__(self, "safe_error", _copy_safe_error(self.safe_error))
        object.__setattr__(self, "created_at", _require_aware(self.created_at, "created_at"))


@dataclass(frozen=True, slots=True)
class ReviewRecord:
    id: str
    event_id: str
    review_kind: str
    before: dict[str, Any]
    after: dict[str, Any]
    reason: str
    created_at: datetime

    def __post_init__(self) -> None:
        object.__setattr__(self, "before", _copy_json(self.before))
        object.__setattr__(self, "after", _copy_json(self.after))
        object.__setattr__(self, "created_at", _require_aware(self.created_at, "created_at"))


@dataclass(frozen=True, slots=True)
class NewsEventRecord:
    event: EventVersionRecord
    sources: tuple[SourceItemRecord, ...]
    ai_analysis: AiAnalysisRecord | None


@dataclass(frozen=True, slots=True)
class NewsEventDetailRecord:
    current: NewsEventRecord
    versions: tuple[EventVersionRecord, ...]


@dataclass(frozen=True, slots=True)
class EventPage:
    items: tuple[NewsEventRecord, ...]
    next_cursor: str | None


@dataclass(frozen=True, slots=True)
class NewsRunRecord:
    id: str
    generic_run_id: str | None
    phase: NewsRunPhase
    mode: DataMode
    slot: str
    scheduled_for: datetime | None
    started_at: datetime
    completed_at: datetime | None
    status: NewsRunStatus
    universe_id: str
    requested_providers: tuple[str, ...]
    source_count: int
    event_count: int
    symbol_count: int
    unmatched_count: int
    report_id: str | None
    error_summary: dict[str, Any] | None

    def __post_init__(self) -> None:
        object.__setattr__(self, "phase", NewsRunPhase(self.phase))
        object.__setattr__(self, "mode", DataMode(self.mode))
        object.__setattr__(self, "status", NewsRunStatus(self.status))
        object.__setattr__(
            self, "scheduled_for", _require_aware_optional(self.scheduled_for, "scheduled_for")
        )
        object.__setattr__(self, "started_at", _require_aware(self.started_at, "started_at"))
        object.__setattr__(
            self, "completed_at", _require_aware_optional(self.completed_at, "completed_at")
        )
        object.__setattr__(self, "requested_providers", tuple(self.requested_providers))
        for field_name in ("source_count", "event_count", "symbol_count", "unmatched_count"):
            _nonnegative(getattr(self, field_name), field_name)
        object.__setattr__(self, "error_summary", _copy_safe_error(self.error_summary))


@dataclass(frozen=True, slots=True)
class NewsRunResult:
    status: NewsRunStatus
    completed_at: datetime
    source_count: int
    event_count: int
    symbol_count: int
    unmatched_count: int
    report_id: str | None
    error_summary: dict[str, Any] | None

    def __post_init__(self) -> None:
        status = NewsRunStatus(self.status)
        if status not in _TERMINAL_RUN_STATES:
            raise ValueError("news run result must be terminal")
        object.__setattr__(self, "status", status)
        object.__setattr__(self, "completed_at", _require_aware(self.completed_at, "completed_at"))
        for field_name in ("source_count", "event_count", "symbol_count", "unmatched_count"):
            _nonnegative(getattr(self, field_name), field_name)
        object.__setattr__(self, "error_summary", _copy_safe_error(self.error_summary))


@dataclass(frozen=True, slots=True)
class ProviderRunRecord:
    run_id: str
    provider: str
    status: str
    requests_used: int
    items_received: int
    items_added: int
    symbols_polled: int
    symbols_pending: int
    cursor_before: str | None
    cursor_after: str | None
    last_success_at: datetime | None
    retry_after: datetime | None
    error: dict[str, Any] | None

    def __post_init__(self) -> None:
        if self.status not in _PROVIDER_RUN_STATES:
            raise ValueError("invalid provider run status")
        for field_name in (
            "requests_used",
            "items_received",
            "items_added",
            "symbols_polled",
            "symbols_pending",
        ):
            _nonnegative(getattr(self, field_name), field_name)
        object.__setattr__(
            self,
            "last_success_at",
            _require_aware_optional(self.last_success_at, "last_success_at"),
        )
        object.__setattr__(
            self, "retry_after", _require_aware_optional(self.retry_after, "retry_after")
        )
        object.__setattr__(self, "error", _copy_safe_error(self.error))


@dataclass(frozen=True, slots=True)
class ProviderCursorRecord:
    provider: str
    scope: str
    cursor: str | None
    last_success_at: datetime | None
    budget_date: date | None
    requests_used: int
    consecutive_failures: int
    circuit_open_until: datetime | None
    updated_at: datetime

    def __post_init__(self) -> None:
        _nonnegative(self.requests_used, "requests_used")
        _nonnegative(self.consecutive_failures, "consecutive_failures")
        object.__setattr__(
            self,
            "last_success_at",
            _require_aware_optional(self.last_success_at, "last_success_at"),
        )
        object.__setattr__(
            self,
            "circuit_open_until",
            _require_aware_optional(self.circuit_open_until, "circuit_open_until"),
        )
        object.__setattr__(self, "updated_at", _require_aware(self.updated_at, "updated_at"))


@dataclass(frozen=True, slots=True)
class ProviderPageCommit:
    sources: tuple[SourceItemRecord, ...]
    quarantines: tuple[QuarantineRecord, ...]
    events: tuple[EventVersionRecord, ...]
    cursor: ProviderCursorRecord

    def __post_init__(self) -> None:
        object.__setattr__(self, "sources", tuple(self.sources))
        object.__setattr__(self, "quarantines", tuple(self.quarantines))
        object.__setattr__(self, "events", tuple(self.events))


@dataclass(frozen=True, slots=True)
class ProviderPageCommitResult:
    source_count: int
    event_count: int

    def __post_init__(self) -> None:
        _nonnegative(self.source_count, "source_count")
        _nonnegative(self.event_count, "event_count")


@dataclass(frozen=True, slots=True)
class StreamRunCommit:
    run: NewsRunRecord
    page: ProviderPageCommit
    provider_run: ProviderRunRecord
    result: NewsRunResult

    def __post_init__(self) -> None:
        if self.run.status is not NewsRunStatus.RUNNING or self.run.completed_at is not None:
            raise ValueError("stream run must start in running state")
        if self.run.mode is not DataMode.LIVE or self.run.phase is not NewsRunPhase.INCREMENTAL:
            raise ValueError("stream run must be live incremental")
        if self.run.requested_providers != ("alpaca",):
            raise ValueError("stream run provider must be alpaca")
        if self.provider_run.run_id != self.run.id or self.provider_run.provider != "alpaca":
            raise ValueError("stream provider audit does not match run")
        if self.page.cursor.provider != "alpaca" or self.page.cursor.scope != "stream":
            raise ValueError("stream cursor must be alpaca stream scope")
        if any(item.run_id != self.run.id for item in self.page.quarantines):
            raise ValueError("stream quarantine does not match run")


@dataclass(frozen=True, slots=True)
class NewsEventQuery:
    symbol: str | None = None
    importance: NewsImportance | None = None
    event_type: NewsEventType | None = None
    importances: tuple[NewsImportance, ...] = ()
    event_types: tuple[NewsEventType, ...] = ()
    mode: DataMode | None = None
    official_only: bool | None = None
    scope: NewsScope = NewsScope.ALL
    ai_state: str | None = None

    def __post_init__(self) -> None:
        if self.symbol is not None:
            object.__setattr__(self, "symbol", _ticker(self.symbol))
        if self.importance is not None:
            object.__setattr__(self, "importance", NewsImportance(self.importance))
        if self.event_type is not None:
            object.__setattr__(self, "event_type", NewsEventType(self.event_type))
        object.__setattr__(
            self,
            "importances",
            tuple(dict.fromkeys(NewsImportance(item) for item in self.importances)),
        )
        object.__setattr__(
            self,
            "event_types",
            tuple(dict.fromkeys(NewsEventType(item) for item in self.event_types)),
        )
        if self.mode is not None:
            object.__setattr__(self, "mode", DataMode(self.mode))
        object.__setattr__(self, "scope", NewsScope(self.scope))
        if self.ai_state is not None and self.ai_state not in _AI_STATES:
            raise ValueError("invalid AI analysis state")


@dataclass(frozen=True, slots=True)
class NewsStatusSummary:
    mode: DataMode
    latest_run: NewsRunRecord | None
    latest_successful_run: NewsRunRecord | None
    latest_fixed_run: NewsRunRecord | None
    latest_universe: NewsUniverseSnapshotRecord | None
    provider_results: tuple[ProviderRunRecord, ...]
    visible_event_count: int


@dataclass(frozen=True, slots=True)
class CalendarSkippedRun:
    run: NewsRunRecord
    provider_runs: tuple[ProviderRunRecord, ...]
    result: NewsRunResult

    def __post_init__(self) -> None:
        if self.run.status is not NewsRunStatus.RUNNING:
            raise ValueError("calendar skipped run must start as running")
        if self.result.status is not NewsRunStatus.SKIPPED:
            raise ValueError("calendar skipped result must be skipped")
        if any(item.run_id != self.run.id for item in self.provider_runs):
            raise ValueError("calendar skipped provider audit does not match run")


def _encode_cursor(created_at: datetime, event_id: str) -> str:
    payload = json.dumps(
        {"created_at": _aware(created_at).isoformat(), "id": event_id},
        separators=(",", ":"),
        sort_keys=True,
    ).encode()
    return base64.urlsafe_b64encode(payload).decode()


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _decode_cursor(cursor: str) -> tuple[datetime, str]:
    try:
        if not isinstance(cursor, str) or not cursor:
            raise ValueError
        padded = cursor + "=" * (-len(cursor) % 4)
        payload = base64.b64decode(padded, altchars=b"-_", validate=True)
        decoded = json.loads(payload, object_pairs_hook=_unique_json_object)
        if not isinstance(decoded, dict) or set(decoded) != {"created_at", "id"}:
            raise ValueError
        if not isinstance(decoded["created_at"], str) or not isinstance(decoded["id"], str):
            raise ValueError
        created_at = datetime.fromisoformat(decoded["created_at"])
        if created_at.tzinfo is None or created_at.utcoffset() is None or not decoded["id"]:
            raise ValueError
        return created_at.astimezone(UTC), decoded["id"]
    except (
        ValueError,
        TypeError,
        UnicodeDecodeError,
        json.JSONDecodeError,
        binascii.Error,
    ) as error:
        raise ValueError("invalid news cursor") from error


def _cluster_mode_predicate(cluster_id: Any, mode: DataMode) -> Any:
    cluster_value = literal(cluster_id) if isinstance(cluster_id, str) else cluster_id
    demo_event = aliased(NewsEventORM)
    live_event = aliased(NewsEventORM)
    demo_clusters = (
        select(demo_event.cluster_id)
        .join(NewsEventSourceORM, NewsEventSourceORM.event_id == demo_event.id)
        .join(NewsSourceItemORM, NewsSourceItemORM.id == NewsEventSourceORM.source_item_id)
        .where(NewsSourceItemORM.provider == "demo")
        .distinct()
    )
    live_clusters = (
        select(live_event.cluster_id)
        .join(NewsEventSourceORM, NewsEventSourceORM.event_id == live_event.id)
        .join(NewsSourceItemORM, NewsSourceItemORM.id == NewsEventSourceORM.source_item_id)
        .where(NewsSourceItemORM.provider != "demo")
        .distinct()
    )
    return (
        and_(cluster_value.in_(demo_clusters), cluster_value.not_in(live_clusters))
        if mode is DataMode.DEMO
        else and_(cluster_value.in_(live_clusters), cluster_value.not_in(demo_clusters))
    )


class NewsRepository:
    def __init__(self, database: Database) -> None:
        self.database = database

    def add_universe_snapshot(self, snapshot: NewsUniverseSnapshotRecord) -> str:
        with self.database.session_factory() as session:
            existing = session.get(NewsUniverseSnapshotORM, snapshot.id)
            if existing is not None:
                return snapshot.id
            session.add(
                NewsUniverseSnapshotORM(
                    id=snapshot.id,
                    screening_id=snapshot.screening_id,
                    market_snapshot_id=snapshot.market_snapshot_id,
                    mode=snapshot.mode.value,
                    source_state=snapshot.source_state,
                    symbol_count=snapshot.symbol_count,
                    created_at=snapshot.created_at,
                )
            )
            session.add_all(
                NewsUniverseSymbolORM(
                    universe_id=snapshot.id,
                    ticker=identity.ticker,
                    name=identity.name,
                    sector=identity.sector,
                    cik=identity.cik,
                    rank=identity.rank,
                    is_top30=identity.is_top30,
                    is_holding=identity.is_holding,
                )
                for identity in snapshot.identities
            )
            session.commit()
        return snapshot.id

    def latest_universe(self, mode: DataMode) -> NewsUniverseSnapshotRecord | None:
        with self.database.session_factory() as session:
            row = session.scalar(
                select(NewsUniverseSnapshotORM)
                .where(NewsUniverseSnapshotORM.mode == DataMode(mode).value)
                .order_by(
                    NewsUniverseSnapshotORM.created_at.desc(),
                    NewsUniverseSnapshotORM.id.desc(),
                )
                .limit(1)
            )
            return self._to_universe(session, row) if row is not None else None

    def get_universe(self, universe_id: str) -> NewsUniverseSnapshotRecord | None:
        with self.database.session_factory() as session:
            row = session.get(NewsUniverseSnapshotORM, universe_id)
            return self._to_universe(session, row) if row is not None else None

    def get_source_by_idempotency_key(self, idempotency_key: str) -> SourceItemRecord | None:
        with self.database.session_factory() as session:
            row = session.scalar(
                select(NewsSourceItemORM).where(
                    NewsSourceItemORM.idempotency_key == idempotency_key
                )
            )
            return self._to_source(row) if row is not None else None

    def add_source_item(self, item: SourceItemRecord) -> str:
        values = {
            "id": item.id,
            "provider": item.provider,
            "provider_item_id": item.provider_item_id,
            "idempotency_key": item.idempotency_key,
            "source_name": item.source_name,
            "canonical_url": item.canonical_url,
            "title": item.title,
            "excerpt": item.excerpt,
            "published_at": item.published_at,
            "event_at": item.event_at,
            "fetched_at": item.fetched_at,
            "content_hash": item.content_hash,
            "is_official": item.is_official,
            "metadata_json": _copy_json(item.metadata),
        }
        statement = (
            sqlite_insert(NewsSourceItemORM)
            .values(**values)
            .on_conflict_do_nothing(index_elements=[NewsSourceItemORM.idempotency_key])
        )
        with self.database.session_factory() as session:
            result = session.execute(statement)
            if result.rowcount == 1:
                stored_id = item.id
            else:
                stored_id = session.scalar(
                    select(NewsSourceItemORM.id).where(
                        NewsSourceItemORM.idempotency_key == item.idempotency_key
                    )
                )
                if stored_id is None:
                    raise RuntimeError("source item conflict did not resolve")
            session.commit()
            return stored_id

    def add_quarantine_item(self, item: QuarantineRecord) -> None:
        with self.database.session_factory() as session:
            session.add(
                NewsQuarantineItemORM(
                    id=item.id,
                    run_id=item.run_id,
                    provider=item.provider,
                    reason=item.reason,
                    safe_payload_json=_copy_json(item.safe_payload),
                    created_at=item.created_at,
                )
            )
            session.commit()

    def add_event_version(self, event: EventVersionRecord) -> bool:
        statement = (
            sqlite_insert(NewsEventORM)
            .values(
                id=event.id,
                cluster_id=event.cluster_id,
                version=event.version,
                title=event.title,
                summary=event.summary,
                event_type=event.event_type.value,
                importance=event.importance.value,
                importance_score=event.importance_score,
                importance_reasons_json=[
                    {"rule": reason.rule, "points": reason.points, "reason": reason.reason}
                    for reason in event.importance_reasons
                ],
                official=event.official,
                conflicting_sources=event.conflicting_sources,
                low_confidence=event.low_confidence,
                published_at=event.published_at,
                event_at=event.event_at,
                first_seen_at=event.first_seen_at,
                last_seen_at=event.last_seen_at,
                created_at=event.created_at,
            )
            .on_conflict_do_nothing(index_elements=[NewsEventORM.cluster_id, NewsEventORM.version])
        )
        with self.database.session_factory() as session:
            result = session.execute(statement)
            if result.rowcount != 1:
                session.commit()
                return False
            session.add_all(
                NewsEventSourceORM(event_id=event.id, source_item_id=source_id)
                for source_id in event.source_ids
            )
            session.add_all(
                NewsEventSymbolORM(
                    event_id=event.id,
                    ticker=symbol.ticker,
                    confidence=symbol.confidence,
                    match_basis=symbol.match_basis,
                    is_holding=symbol.is_holding,
                    is_top30=symbol.is_top30,
                )
                for symbol in event.symbols
            )
            session.commit()
            return True

    def add_ai_analysis(self, analysis: AiAnalysisRecord) -> bool:
        statement = (
            sqlite_insert(NewsAiAnalysisORM)
            .values(
                id=analysis.id,
                event_id=analysis.event_id,
                event_version=analysis.event_version,
                prompt_version=analysis.prompt_version,
                model=analysis.model,
                state=analysis.state,
                analysis_json=_copy_json(analysis.analysis),
                safe_error_json=_copy_safe_error(analysis.safe_error),
                created_at=analysis.created_at,
            )
            .on_conflict_do_nothing(
                index_elements=[
                    NewsAiAnalysisORM.event_id,
                    NewsAiAnalysisORM.event_version,
                    NewsAiAnalysisORM.prompt_version,
                    NewsAiAnalysisORM.model,
                ]
            )
        )
        with self.database.session_factory() as session:
            result = session.execute(statement)
            session.commit()
            return result.rowcount == 1

    def get_ai_analysis(
        self,
        event_id: str,
        event_version: int,
        prompt_version: str,
        model: str,
    ) -> AiAnalysisRecord | None:
        statement = select(NewsAiAnalysisORM).where(
            NewsAiAnalysisORM.event_id == event_id,
            NewsAiAnalysisORM.event_version == event_version,
            NewsAiAnalysisORM.prompt_version == prompt_version,
            NewsAiAnalysisORM.model == model,
        )
        with self.database.session_factory() as session:
            row = session.scalar(statement)
            return self._to_ai_analysis(row) if row is not None else None

    def add_review(self, review: ReviewRecord) -> None:
        with self.database.session_factory() as session:
            session.add(
                NewsEventReviewORM(
                    id=review.id,
                    event_id=review.event_id,
                    review_kind=review.review_kind,
                    before_json=_copy_json(review.before),
                    after_json=_copy_json(review.after),
                    reason=review.reason,
                    created_at=review.created_at,
                )
            )
            session.commit()

    def create_run(self, run: NewsRunRecord) -> None:
        if run.status is not NewsRunStatus.RUNNING:
            raise ValueError("news run must start in running state")
        if run.completed_at is not None:
            raise ValueError("running news run cannot be completed")
        with self.database.session_factory() as session:
            session.add(
                NewsIngestionRunORM(
                    id=run.id,
                    generic_run_id=run.generic_run_id,
                    phase=run.phase.value,
                    mode=run.mode.value,
                    slot=run.slot,
                    scheduled_for=run.scheduled_for,
                    started_at=run.started_at,
                    completed_at=None,
                    status=run.status.value,
                    universe_id=run.universe_id,
                    requested_providers_json=list(run.requested_providers),
                    source_count=run.source_count,
                    event_count=run.event_count,
                    symbol_count=run.symbol_count,
                    unmatched_count=run.unmatched_count,
                    report_id=run.report_id,
                    error_summary_json=_copy_safe_error(run.error_summary),
                )
            )
            session.commit()

    def finish_run(self, run_id: str, result: NewsRunResult) -> None:
        with self.database.session_factory() as session:
            outcome = session.execute(
                update(NewsIngestionRunORM)
                .where(
                    NewsIngestionRunORM.id == run_id,
                    NewsIngestionRunORM.status == NewsRunStatus.RUNNING.value,
                )
                .values(
                    status=result.status.value,
                    completed_at=result.completed_at,
                    source_count=result.source_count,
                    event_count=result.event_count,
                    symbol_count=result.symbol_count,
                    unmatched_count=result.unmatched_count,
                    report_id=result.report_id,
                    error_summary_json=_copy_safe_error(result.error_summary),
                )
            )
            if outcome.rowcount != 1:
                session.rollback()
                raise ValueError("news run is not running")
            session.commit()

    def add_provider_run(self, result: ProviderRunRecord) -> None:
        with self.database.session_factory() as session:
            session.add(
                NewsProviderRunItemORM(
                    run_id=result.run_id,
                    provider=result.provider,
                    status=result.status,
                    requests_used=result.requests_used,
                    items_received=result.items_received,
                    items_added=result.items_added,
                    symbols_polled=result.symbols_polled,
                    symbols_pending=result.symbols_pending,
                    cursor_before=result.cursor_before,
                    cursor_after=result.cursor_after,
                    last_success_at=result.last_success_at,
                    retry_after=result.retry_after,
                    error_json=_copy_safe_error(result.error),
                )
            )
            session.commit()

    def upsert_cursor(self, cursor: ProviderCursorRecord) -> None:
        values = {
            "provider": cursor.provider,
            "scope": cursor.scope,
            "cursor": cursor.cursor,
            "last_success_at": cursor.last_success_at,
            "budget_date": cursor.budget_date,
            "requests_used": cursor.requests_used,
            "consecutive_failures": cursor.consecutive_failures,
            "circuit_open_until": cursor.circuit_open_until,
            "updated_at": cursor.updated_at,
        }
        statement = sqlite_insert(NewsProviderCursorORM).values(**values)
        statement = statement.on_conflict_do_update(
            index_elements=[NewsProviderCursorORM.provider, NewsProviderCursorORM.scope],
            set_={
                key: getattr(statement.excluded, key)
                for key in values
                if key not in {"provider", "scope"}
            },
        )
        with self.database.session_factory() as session:
            session.execute(statement)
            session.commit()

    def get_cursor(self, provider: str, scope: str) -> ProviderCursorRecord | None:
        with self.database.session_factory() as session:
            row = session.scalar(
                select(NewsProviderCursorORM).where(
                    NewsProviderCursorORM.provider == provider,
                    NewsProviderCursorORM.scope == scope,
                )
            )
            return self._to_cursor(row) if row is not None else None

    def _commit_provider_page_session(
        self,
        session: Session,
        commit: ProviderPageCommit,
    ) -> ProviderPageCommitResult:
        inserted_sources = 0
        inserted_events = 0
        with nullcontext():
            for item in commit.sources:
                values = {
                    "id": item.id,
                    "provider": item.provider,
                    "provider_item_id": item.provider_item_id,
                    "idempotency_key": item.idempotency_key,
                    "source_name": item.source_name,
                    "canonical_url": item.canonical_url,
                    "title": item.title,
                    "excerpt": item.excerpt,
                    "published_at": item.published_at,
                    "event_at": item.event_at,
                    "fetched_at": item.fetched_at,
                    "content_hash": item.content_hash,
                    "is_official": item.is_official,
                    "metadata_json": _copy_json(item.metadata),
                }
                statement = (
                    sqlite_insert(NewsSourceItemORM)
                    .values(**values)
                    .on_conflict_do_nothing(index_elements=[NewsSourceItemORM.idempotency_key])
                )
                result = session.execute(statement)
                if result.rowcount == 1:
                    inserted_sources += 1
                else:
                    stored_source = session.scalar(
                        select(NewsSourceItemORM).where(
                            NewsSourceItemORM.idempotency_key == item.idempotency_key
                        )
                    )
                    stored_record = (
                        self._to_source(stored_source) if stored_source is not None else None
                    )
                    if stored_record is None or not source_payload_equivalent(stored_record, item):
                        raise ValueError("source idempotency key resolved to a different payload")

            for item in commit.quarantines:
                statement = (
                    sqlite_insert(NewsQuarantineItemORM)
                    .values(
                        id=item.id,
                        run_id=item.run_id,
                        provider=item.provider,
                        reason=item.reason,
                        safe_payload_json=_copy_json(item.safe_payload),
                        created_at=item.created_at,
                    )
                    .on_conflict_do_nothing(index_elements=[NewsQuarantineItemORM.id])
                )
                result = session.execute(statement)
                if result.rowcount != 1:
                    stored_quarantine = session.get(NewsQuarantineItemORM, item.id)
                    if (
                        stored_quarantine is None
                        or QuarantineRecord(
                            id=stored_quarantine.id,
                            run_id=stored_quarantine.run_id,
                            provider=stored_quarantine.provider,
                            reason=stored_quarantine.reason,
                            safe_payload=_copy_json(stored_quarantine.safe_payload_json),
                            created_at=_aware(stored_quarantine.created_at),
                        )
                        != item
                    ):
                        raise ValueError(
                            "quarantine idempotency key resolved to a different payload"
                        )

            for event in commit.events:
                statement = (
                    sqlite_insert(NewsEventORM)
                    .values(
                        id=event.id,
                        cluster_id=event.cluster_id,
                        version=event.version,
                        title=event.title,
                        summary=event.summary,
                        event_type=event.event_type.value,
                        importance=event.importance.value,
                        importance_score=event.importance_score,
                        importance_reasons_json=[
                            {
                                "rule": reason.rule,
                                "points": reason.points,
                                "reason": reason.reason,
                            }
                            for reason in event.importance_reasons
                        ],
                        official=event.official,
                        conflicting_sources=event.conflicting_sources,
                        low_confidence=event.low_confidence,
                        published_at=event.published_at,
                        event_at=event.event_at,
                        first_seen_at=event.first_seen_at,
                        last_seen_at=event.last_seen_at,
                        created_at=event.created_at,
                    )
                    .on_conflict_do_nothing(
                        index_elements=[NewsEventORM.cluster_id, NewsEventORM.version]
                    )
                )
                result = session.execute(statement)
                if result.rowcount != 1:
                    stored_event = session.scalar(
                        select(NewsEventORM).where(
                            NewsEventORM.cluster_id == event.cluster_id,
                            NewsEventORM.version == event.version,
                        )
                    )
                    if stored_event is None or self._to_event(session, stored_event) != event:
                        raise ValueError("event idempotency key resolved to a different payload")
                    continue
                inserted_events += 1
                session.add_all(
                    NewsEventSourceORM(event_id=event.id, source_item_id=source_id)
                    for source_id in event.source_ids
                )
                session.add_all(
                    NewsEventSymbolORM(
                        event_id=event.id,
                        ticker=symbol.ticker,
                        confidence=symbol.confidence,
                        match_basis=symbol.match_basis,
                        is_holding=symbol.is_holding,
                        is_top30=symbol.is_top30,
                    )
                    for symbol in event.symbols
                )

            cursor = commit.cursor
            cursor_values = {
                "provider": cursor.provider,
                "scope": cursor.scope,
                "cursor": cursor.cursor,
                "last_success_at": cursor.last_success_at,
                "budget_date": cursor.budget_date,
                "requests_used": cursor.requests_used,
                "consecutive_failures": cursor.consecutive_failures,
                "circuit_open_until": cursor.circuit_open_until,
                "updated_at": cursor.updated_at,
            }
            cursor_statement = sqlite_insert(NewsProviderCursorORM).values(**cursor_values)
            cursor_statement = cursor_statement.on_conflict_do_update(
                index_elements=[NewsProviderCursorORM.provider, NewsProviderCursorORM.scope],
                set_={
                    key: getattr(cursor_statement.excluded, key)
                    for key in cursor_values
                    if key not in {"provider", "scope"}
                },
            )
            session.execute(cursor_statement)

        return ProviderPageCommitResult(inserted_sources, inserted_events)

    def commit_provider_page(self, commit: ProviderPageCommit) -> ProviderPageCommitResult:
        """Atomically persist a provider page and advance its cursor."""
        with self.database.session_factory() as session, session.begin():
            return self._commit_provider_page_session(session, commit)

    def commit_stream_run(self, command: StreamRunCommit) -> ProviderPageCommitResult:
        """Persist a complete audited stream item as one transaction."""
        run = command.run
        provider = command.provider_run
        terminal = command.result
        with self.database.session_factory() as session, session.begin():
            session.add(
                NewsIngestionRunORM(
                    id=run.id,
                    generic_run_id=run.generic_run_id,
                    phase=run.phase.value,
                    mode=run.mode.value,
                    slot=run.slot,
                    scheduled_for=run.scheduled_for,
                    started_at=run.started_at,
                    completed_at=None,
                    status=NewsRunStatus.RUNNING.value,
                    universe_id=run.universe_id,
                    requested_providers_json=list(run.requested_providers),
                    source_count=0,
                    event_count=0,
                    symbol_count=run.symbol_count,
                    unmatched_count=run.unmatched_count,
                    report_id=None,
                    error_summary_json=None,
                )
            )
            session.flush()
            inserted = self._commit_provider_page_session(session, command.page)
            session.add(
                NewsProviderRunItemORM(
                    run_id=provider.run_id,
                    provider=provider.provider,
                    status=provider.status,
                    requests_used=provider.requests_used,
                    items_received=provider.items_received,
                    items_added=inserted.source_count,
                    symbols_polled=provider.symbols_polled,
                    symbols_pending=provider.symbols_pending,
                    cursor_before=provider.cursor_before,
                    cursor_after=provider.cursor_after,
                    last_success_at=provider.last_success_at,
                    retry_after=provider.retry_after,
                    error_json=_copy_safe_error(provider.error),
                )
            )
            session.flush()
            outcome = session.execute(
                update(NewsIngestionRunORM)
                .where(
                    NewsIngestionRunORM.id == run.id,
                    NewsIngestionRunORM.status == NewsRunStatus.RUNNING.value,
                )
                .values(
                    status=terminal.status.value,
                    completed_at=terminal.completed_at,
                    source_count=inserted.source_count,
                    event_count=inserted.event_count,
                    symbol_count=terminal.symbol_count,
                    unmatched_count=terminal.unmatched_count,
                    report_id=terminal.report_id,
                    error_summary_json=_copy_safe_error(terminal.error_summary),
                )
            )
            if outcome.rowcount != 1:
                raise ValueError("news run is not running")
        return inserted

    def commit_calendar_skipped_run(self, command: CalendarSkippedRun) -> None:
        """Persist an explicit calendar skip and its provider audit atomically."""
        run = command.run
        terminal = command.result
        with self.database.session_factory.begin() as session:
            session.add(
                NewsIngestionRunORM(
                    id=run.id,
                    generic_run_id=run.generic_run_id,
                    phase=run.phase.value,
                    mode=run.mode.value,
                    slot=run.slot,
                    scheduled_for=run.scheduled_for,
                    started_at=run.started_at,
                    completed_at=terminal.completed_at,
                    status=terminal.status.value,
                    universe_id=run.universe_id,
                    requested_providers_json=list(run.requested_providers),
                    source_count=0,
                    event_count=0,
                    symbol_count=0,
                    unmatched_count=0,
                    report_id=terminal.report_id,
                    error_summary_json=_copy_safe_error(terminal.error_summary),
                )
            )
            session.add_all(
                NewsProviderRunItemORM(
                    run_id=item.run_id,
                    provider=item.provider,
                    status=item.status,
                    requests_used=item.requests_used,
                    items_received=item.items_received,
                    items_added=item.items_added,
                    symbols_polled=item.symbols_polled,
                    symbols_pending=item.symbols_pending,
                    cursor_before=item.cursor_before,
                    cursor_after=item.cursor_after,
                    last_success_at=item.last_success_at,
                    retry_after=item.retry_after,
                    error_json=_copy_safe_error(item.error),
                )
                for item in command.provider_runs
            )

    def latest_event_candidates(
        self, *, since: datetime, until: datetime, limit: int = 5000
    ) -> tuple[NewsEventRecord, ...]:
        since = _require_aware(since, "since")
        until = _require_aware(until, "until")
        if since > until:
            raise ValueError("since must not be after until")
        if isinstance(limit, bool) or not 1 <= limit <= 5000:
            raise ValueError("limit must be between one and 5000")
        latest_versions = (
            select(
                NewsEventORM.cluster_id.label("cluster_id"),
                func.max(NewsEventORM.version).label("version"),
            )
            .group_by(NewsEventORM.cluster_id)
            .subquery()
        )
        recent_source_event_ids = (
            select(NewsEventSourceORM.event_id)
            .join(
                NewsSourceItemORM,
                NewsSourceItemORM.id == NewsEventSourceORM.source_item_id,
            )
            .where(
                or_(
                    and_(
                        NewsSourceItemORM.published_at >= since,
                        NewsSourceItemORM.published_at <= until,
                    ),
                    and_(
                        NewsSourceItemORM.fetched_at >= since,
                        NewsSourceItemORM.fetched_at <= until,
                    ),
                )
            )
        )
        statement = (
            select(NewsEventORM)
            .join(
                latest_versions,
                and_(
                    NewsEventORM.cluster_id == latest_versions.c.cluster_id,
                    NewsEventORM.version == latest_versions.c.version,
                ),
            )
            .where(
                or_(
                    and_(
                        NewsEventORM.last_seen_at >= since,
                        NewsEventORM.last_seen_at <= until,
                    ),
                    NewsEventORM.id.in_(recent_source_event_ids),
                ),
                NewsEventORM.id.in_(select(NewsEventSourceORM.event_id)),
            )
            .order_by(NewsEventORM.created_at.desc(), NewsEventORM.id.desc())
            .limit(limit)
        )
        with self.database.session_factory() as session:
            return tuple(
                self._to_news_event(session, row) for row in session.scalars(statement).all()
            )

    def visible_event_count(self, mode: DataMode | None = None) -> int:
        latest_versions = (
            select(NewsEventORM.cluster_id, func.max(NewsEventORM.version).label("version"))
            .where(
                _cluster_mode_predicate(NewsEventORM.cluster_id, DataMode(mode))
                if mode is not None
                else True
            )
            .group_by(NewsEventORM.cluster_id)
            .subquery()
        )
        with self.database.session_factory() as session:
            return int(session.scalar(select(func.count()).select_from(latest_versions)) or 0)

    def has_usable_event_cache(self, mode: DataMode) -> bool:
        normalized_mode = DataMode(mode)
        statement = (
            select(func.count())
            .select_from(NewsIngestionRunORM)
            .where(
                NewsIngestionRunORM.mode == normalized_mode.value,
                NewsIngestionRunORM.status.in_(
                    [NewsRunStatus.SUCCEEDED.value, NewsRunStatus.PARTIAL.value]
                ),
                NewsIngestionRunORM.completed_at.is_not(None),
                NewsIngestionRunORM.event_count > 0,
            )
        )
        with self.database.session_factory() as session:
            return int(session.scalar(statement) or 0) > 0

    def list_events(
        self, query: NewsEventQuery, *, limit: int, cursor: str | None = None
    ) -> EventPage:
        if isinstance(limit, bool) or not 1 <= limit <= 100:
            raise ValueError("limit must be between one and 100")
        latest_versions = (
            select(
                NewsEventORM.cluster_id.label("cluster_id"),
                func.max(NewsEventORM.version).label("version"),
            )
            .where(
                _cluster_mode_predicate(NewsEventORM.cluster_id, query.mode)
                if query.mode is not None
                else True
            )
            .group_by(NewsEventORM.cluster_id)
            .subquery()
        )
        statement = select(NewsEventORM).join(
            latest_versions,
            and_(
                NewsEventORM.cluster_id == latest_versions.c.cluster_id,
                NewsEventORM.version == latest_versions.c.version,
            ),
        )
        if query.symbol is not None:
            statement = statement.where(
                NewsEventORM.id.in_(
                    select(NewsEventSymbolORM.event_id).where(
                        NewsEventSymbolORM.ticker == query.symbol
                    )
                )
            )
        if query.importance is not None:
            statement = statement.where(NewsEventORM.importance == query.importance.value)
        if query.importances:
            statement = statement.where(
                NewsEventORM.importance.in_([item.value for item in query.importances])
            )
        if query.event_type is not None:
            statement = statement.where(NewsEventORM.event_type == query.event_type.value)
        if query.event_types:
            statement = statement.where(
                NewsEventORM.event_type.in_([item.value for item in query.event_types])
            )
        if query.official_only:
            statement = statement.where(NewsEventORM.official.is_(True))
        if query.scope is NewsScope.HOLDINGS:
            holding_filter = NewsEventSymbolORM.is_holding.is_(True)
            if query.mode is not None:
                latest_universe_id = (
                    select(NewsUniverseSnapshotORM.id)
                    .where(NewsUniverseSnapshotORM.mode == DataMode(query.mode).value)
                    .order_by(
                        NewsUniverseSnapshotORM.created_at.desc(),
                        NewsUniverseSnapshotORM.id.desc(),
                    )
                    .limit(1)
                    .scalar_subquery()
                )
                current_holdings = select(NewsUniverseSymbolORM.ticker).where(
                    NewsUniverseSymbolORM.universe_id == latest_universe_id,
                    NewsUniverseSymbolORM.is_holding.is_(True),
                )
                holding_filter = NewsEventSymbolORM.ticker.in_(current_holdings)
            statement = statement.where(
                NewsEventORM.id.in_(select(NewsEventSymbolORM.event_id).where(holding_filter))
            )
        elif query.scope is NewsScope.TOP30:
            statement = statement.where(
                NewsEventORM.id.in_(
                    select(NewsEventSymbolORM.event_id).where(NewsEventSymbolORM.is_top30.is_(True))
                )
            )
        if query.ai_state is not None:
            newest_ai_state = (
                select(NewsAiAnalysisORM.state)
                .where(
                    NewsAiAnalysisORM.event_id == NewsEventORM.id,
                    NewsAiAnalysisORM.event_version == NewsEventORM.version,
                )
                .order_by(NewsAiAnalysisORM.created_at.desc(), NewsAiAnalysisORM.id.desc())
                .limit(1)
                .correlate(NewsEventORM)
                .scalar_subquery()
            )
            statement = statement.where(newest_ai_state == query.ai_state)
        if cursor is not None:
            created_at, event_id = _decode_cursor(cursor)
            statement = statement.where(
                or_(
                    NewsEventORM.created_at < created_at,
                    and_(
                        NewsEventORM.created_at == created_at,
                        NewsEventORM.id < event_id,
                    ),
                )
            )
        statement = statement.order_by(
            NewsEventORM.created_at.desc(), NewsEventORM.id.desc()
        ).limit(limit + 1)
        with self.database.session_factory() as session:
            rows = session.scalars(statement).all()
            has_more = len(rows) > limit
            visible_rows = rows[:limit]
            current_holdings = (
                self._latest_holding_tickers(session, DataMode(query.mode))
                if query.mode is not None
                else None
            )
            items = tuple(
                self._to_news_event(session, row, current_holdings=current_holdings)
                for row in visible_rows
            )
            next_cursor = (
                _encode_cursor(visible_rows[-1].created_at, visible_rows[-1].id)
                if has_more and visible_rows
                else None
            )
            return EventPage(items, next_cursor)

    def get_event(self, event_id: str) -> NewsEventRecord | None:
        with self.database.session_factory() as session:
            row = session.get(NewsEventORM, event_id)
            return self._to_news_event(session, row) if row is not None else None

    def get_event_detail(
        self, event_id: str, *, mode: DataMode | None = None
    ) -> NewsEventDetailRecord | None:
        with self.database.session_factory() as session:
            requested = session.get(NewsEventORM, event_id)
            if requested is None:
                return None
            rows = session.scalars(
                select(NewsEventORM)
                .where(NewsEventORM.cluster_id == requested.cluster_id)
                .order_by(NewsEventORM.version.asc(), NewsEventORM.id.asc())
            ).all()
            if not rows:
                return None
            current = rows[-1]
            if mode is not None and not session.scalar(
                select(_cluster_mode_predicate(current.cluster_id, DataMode(mode)))
            ):
                return None
            current_holdings = (
                self._latest_holding_tickers(session, DataMode(mode)) if mode is not None else None
            )
            return NewsEventDetailRecord(
                current=self._to_news_event(session, current, current_holdings=current_holdings),
                versions=tuple(
                    self._to_event(session, row, current_holdings=current_holdings) for row in rows
                ),
            )

    def ticker_timeline(
        self,
        ticker: str,
        *,
        mode: DataMode | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> EventPage:
        return self.list_events(
            NewsEventQuery(symbol=_ticker(ticker), mode=mode), limit=limit, cursor=cursor
        )

    def recent_ticker_evidence(
        self,
        ticker: str,
        *,
        mode: DataMode,
        limit: int = 3,
    ) -> tuple[dict[str, Any], ...]:
        normalized = _ticker(ticker)
        return self.recent_ticker_evidence_batch(
            (normalized,),
            mode=mode,
            limit=limit,
        )[normalized]

    def recent_ticker_evidence_batch(
        self,
        tickers: tuple[str, ...],
        *,
        mode: DataMode,
        limit: int = 3,
    ) -> dict[str, tuple[dict[str, Any], ...]]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 10:
            raise ValueError("news evidence limit is invalid")
        normalized = tuple(sorted({_ticker(ticker) for ticker in tickers}))
        if not normalized or len(normalized) > 100:
            raise ValueError("news evidence tickers are invalid")
        latest_versions = (
            select(
                NewsEventORM.cluster_id.label("cluster_id"),
                func.max(NewsEventORM.version).label("version"),
            )
            .where(_cluster_mode_predicate(NewsEventORM.cluster_id, DataMode(mode)))
            .group_by(NewsEventORM.cluster_id)
            .subquery()
        )
        ranked = (
            select(
                NewsEventSymbolORM.ticker.label("ticker"),
                NewsEventSymbolORM.match_basis.label("match_basis"),
                NewsEventORM.id.label("event_id"),
                NewsEventORM.title.label("title"),
                NewsEventORM.event_type.label("event_type"),
                NewsEventORM.importance.label("importance"),
                NewsEventORM.published_at.label("published_at"),
                func.row_number()
                .over(
                    partition_by=NewsEventSymbolORM.ticker,
                    order_by=(NewsEventORM.created_at.desc(), NewsEventORM.id.desc()),
                )
                .label("row_number"),
            )
            .join(
                latest_versions,
                and_(
                    NewsEventORM.cluster_id == latest_versions.c.cluster_id,
                    NewsEventORM.version == latest_versions.c.version,
                ),
            )
            .join(NewsEventSymbolORM, NewsEventSymbolORM.event_id == NewsEventORM.id)
            .where(NewsEventSymbolORM.ticker.in_(normalized))
            .subquery()
        )
        statement = (
            select(ranked)
            .where(ranked.c.row_number <= limit)
            .order_by(ranked.c.ticker, ranked.c.row_number)
        )
        with self.database.session_factory() as session:
            rows = session.execute(statement).mappings().all()
            event_ids = tuple({str(row["event_id"]) for row in rows})
            source_names: dict[str, set[str]] = {event_id: set() for event_id in event_ids}
            if event_ids:
                sources = session.execute(
                    select(NewsEventSourceORM.event_id, NewsSourceItemORM.source_name)
                    .join(
                        NewsSourceItemORM,
                        NewsSourceItemORM.id == NewsEventSourceORM.source_item_id,
                    )
                    .where(NewsEventSourceORM.event_id.in_(event_ids))
                ).all()
                for event_id, source_name in sources:
                    source_names[str(event_id)].add(str(source_name))
        result: dict[str, list[dict[str, Any]]] = {ticker: [] for ticker in normalized}
        for row in rows:
            event_id = str(row["event_id"])
            sources = sorted(source_names[event_id])
            result[str(row["ticker"])].append(
                {
                    "id": event_id,
                    "title": str(row["title"]),
                    "event_type": str(row["event_type"]),
                    "importance": str(row["importance"]),
                    "published_at": _aware(row["published_at"]),
                    "match_basis": str(row["match_basis"]),
                    "sources": sources,
                    "source_count": len(sources),
                }
            )
        return {ticker: tuple(items) for ticker, items in result.items()}

    def brief_candidates(
        self, *, mode: DataMode, as_of: datetime, limit: int
    ) -> tuple[NewsEventRecord, ...]:
        as_of = _require_aware(as_of, "as_of")
        if isinstance(limit, bool) or not 1 <= limit <= 100:
            raise ValueError("limit must be between one and 100")
        eligible = (
            select(
                NewsEventORM.cluster_id.label("cluster_id"),
                func.max(NewsEventORM.version).label("version"),
            )
            .where(
                NewsEventORM.created_at <= as_of,
                NewsEventORM.first_seen_at <= as_of,
                _cluster_mode_predicate(NewsEventORM.cluster_id, DataMode(mode)),
            )
            .group_by(NewsEventORM.cluster_id)
            .subquery()
        )
        statement = (
            select(NewsEventORM)
            .join(
                eligible,
                and_(
                    NewsEventORM.cluster_id == eligible.c.cluster_id,
                    NewsEventORM.version == eligible.c.version,
                ),
            )
            .order_by(
                NewsEventORM.importance_score.desc(),
                NewsEventORM.published_at.desc(),
                NewsEventORM.id.desc(),
            )
            .limit(limit)
        )
        with self.database.session_factory() as session:
            return tuple(
                self._to_news_event(session, row) for row in session.scalars(statement).all()
            )

    def reliable_future_events(
        self, *, mode: DataMode, now: datetime
    ) -> tuple[NewsEventRecord, ...]:
        now = _require_aware(now, "now")
        latest = (
            select(
                NewsEventORM.cluster_id.label("cluster_id"),
                func.max(NewsEventORM.version).label("version"),
            )
            .where(_cluster_mode_predicate(NewsEventORM.cluster_id, DataMode(mode)))
            .group_by(NewsEventORM.cluster_id)
            .subquery()
        )
        reliable_source = (
            select(NewsEventSourceORM.id)
            .join(NewsSourceItemORM, NewsSourceItemORM.id == NewsEventSourceORM.source_item_id)
            .where(
                NewsEventSourceORM.event_id == NewsEventORM.id,
                NewsSourceItemORM.event_at.is_not(None),
                NewsSourceItemORM.event_at == NewsEventORM.event_at,
                NewsSourceItemORM.event_at > now,
            )
            .exists()
        )
        statement = (
            select(NewsEventORM)
            .join(
                latest,
                and_(
                    NewsEventORM.cluster_id == latest.c.cluster_id,
                    NewsEventORM.version == latest.c.version,
                ),
            )
            .where(
                NewsEventORM.event_at > now,
                NewsEventORM.event_type.in_(
                    [NewsEventType.EARNINGS.value, NewsEventType.GUIDANCE.value]
                ),
                reliable_source,
            )
            .order_by(NewsEventORM.event_at.asc(), NewsEventORM.id.asc())
        )
        with self.database.session_factory() as session:
            return tuple(
                self._to_news_event(session, row) for row in session.scalars(statement).all()
            )

    def list_provider_cursors(self) -> tuple[ProviderCursorRecord, ...]:
        with self.database.session_factory() as session:
            rows = session.scalars(
                select(NewsProviderCursorORM).order_by(
                    NewsProviderCursorORM.provider, NewsProviderCursorORM.scope
                )
            ).all()
            return tuple(self._to_cursor(row) for row in rows)

    def list_runs(
        self, *, mode: DataMode | None = None, limit: int = 50
    ) -> tuple[NewsRunRecord, ...]:
        if isinstance(limit, bool) or not 1 <= limit <= 100:
            raise ValueError("limit must be between one and 100")
        statement = select(NewsIngestionRunORM)
        if mode is not None:
            statement = statement.where(NewsIngestionRunORM.mode == DataMode(mode).value)
        statement = statement.order_by(
            NewsIngestionRunORM.started_at.desc(), NewsIngestionRunORM.id.desc()
        ).limit(limit)
        with self.database.session_factory() as session:
            return tuple(self._to_run(row) for row in session.scalars(statement).all())

    def status_summary(self, mode: DataMode) -> NewsStatusSummary:
        normalized_mode = DataMode(mode)
        with self.database.session_factory() as session:
            base = select(NewsIngestionRunORM).where(
                NewsIngestionRunORM.mode == normalized_mode.value
            )
            latest_row = session.scalar(
                base.order_by(
                    NewsIngestionRunORM.started_at.desc(), NewsIngestionRunORM.id.desc()
                ).limit(1)
            )
            latest_successful_row = session.scalar(
                base.where(
                    NewsIngestionRunORM.status.in_(
                        [NewsRunStatus.SUCCEEDED.value, NewsRunStatus.PARTIAL.value]
                    )
                )
                .order_by(NewsIngestionRunORM.started_at.desc(), NewsIngestionRunORM.id.desc())
                .limit(1)
            )
            latest_fixed_row = session.scalar(
                base.where(
                    NewsIngestionRunORM.phase == NewsRunPhase.FIXED.value,
                    NewsIngestionRunORM.status.in_(
                        [NewsRunStatus.SUCCEEDED.value, NewsRunStatus.PARTIAL.value]
                    ),
                )
                .order_by(NewsIngestionRunORM.started_at.desc(), NewsIngestionRunORM.id.desc())
                .limit(1)
            )
            provider_candidates = session.execute(
                select(NewsProviderRunItemORM, NewsIngestionRunORM.started_at)
                .join(
                    NewsIngestionRunORM,
                    NewsIngestionRunORM.id == NewsProviderRunItemORM.run_id,
                )
                .where(NewsIngestionRunORM.mode == normalized_mode.value)
                .order_by(
                    NewsIngestionRunORM.started_at.desc(),
                    NewsIngestionRunORM.id.desc(),
                    NewsProviderRunItemORM.provider,
                )
            ).all()
            provider_rows_by_name: dict[str, NewsProviderRunItemORM] = {}
            skipped_rows_by_name: dict[str, NewsProviderRunItemORM] = {}
            for provider_row, _started_at in provider_candidates:
                if provider_row.status == "skipped":
                    skipped_rows_by_name.setdefault(provider_row.provider, provider_row)
                else:
                    provider_rows_by_name.setdefault(provider_row.provider, provider_row)
            provider_names = sorted(provider_rows_by_name.keys() | skipped_rows_by_name.keys())
            provider_rows = [
                provider_rows_by_name.get(name) or skipped_rows_by_name[name]
                for name in provider_names
            ]
            universe_row = session.scalar(
                select(NewsUniverseSnapshotORM)
                .where(NewsUniverseSnapshotORM.mode == normalized_mode.value)
                .order_by(
                    NewsUniverseSnapshotORM.created_at.desc(),
                    NewsUniverseSnapshotORM.id.desc(),
                )
                .limit(1)
            )
            latest_versions = (
                select(
                    NewsEventORM.cluster_id,
                    func.max(NewsEventORM.version).label("version"),
                )
                .where(_cluster_mode_predicate(NewsEventORM.cluster_id, normalized_mode))
                .group_by(NewsEventORM.cluster_id)
                .subquery()
            )
            visible_event_count = session.scalar(select(func.count()).select_from(latest_versions))
            return NewsStatusSummary(
                mode=normalized_mode,
                latest_run=self._to_run(latest_row) if latest_row is not None else None,
                latest_successful_run=(
                    self._to_run(latest_successful_row)
                    if latest_successful_row is not None
                    else None
                ),
                latest_fixed_run=(
                    self._to_run(latest_fixed_row) if latest_fixed_row is not None else None
                ),
                latest_universe=(
                    self._to_universe(session, universe_row) if universe_row is not None else None
                ),
                provider_results=tuple(self._to_provider_run(row) for row in provider_rows),
                visible_event_count=int(visible_event_count or 0),
            )

    @staticmethod
    def _to_universe(session: Session, row: NewsUniverseSnapshotORM) -> NewsUniverseSnapshotRecord:
        symbols = session.scalars(
            select(NewsUniverseSymbolORM)
            .where(NewsUniverseSymbolORM.universe_id == row.id)
            .order_by(
                NewsUniverseSymbolORM.rank.is_(None),
                NewsUniverseSymbolORM.rank,
                NewsUniverseSymbolORM.ticker,
            )
        ).all()
        identities = tuple(
            UniverseSymbolRecord(
                ticker=symbol.ticker,
                name=symbol.name,
                sector=symbol.sector,
                cik=symbol.cik,
                rank=symbol.rank,
                is_top30=symbol.is_top30,
                is_holding=symbol.is_holding,
            )
            for symbol in symbols
        )
        if row.symbol_count != len(identities):
            raise RuntimeError("news universe symbol count is inconsistent")
        return NewsUniverseSnapshotRecord(
            id=row.id,
            screening_id=row.screening_id,
            market_snapshot_id=row.market_snapshot_id,
            mode=DataMode(row.mode),
            source_state=row.source_state,
            identities=identities,
            created_at=_aware(row.created_at),
        )

    @staticmethod
    def _to_source(row: NewsSourceItemORM) -> SourceItemRecord:
        return SourceItemRecord(
            id=row.id,
            provider=row.provider,
            provider_item_id=row.provider_item_id,
            idempotency_key=row.idempotency_key,
            source_name=row.source_name,
            canonical_url=row.canonical_url,
            title=row.title,
            excerpt=row.excerpt,
            published_at=_aware(row.published_at),
            event_at=_aware_optional(row.event_at),
            fetched_at=_aware(row.fetched_at),
            content_hash=row.content_hash,
            is_official=row.is_official,
            metadata=_copy_json(row.metadata_json),
        )

    @classmethod
    def _to_event(
        cls,
        session: Session,
        row: NewsEventORM,
        *,
        current_holdings: frozenset[str] | None = None,
    ) -> EventVersionRecord:
        source_ids = tuple(
            session.scalars(
                select(NewsEventSourceORM.source_item_id)
                .where(NewsEventSourceORM.event_id == row.id)
                .order_by(NewsEventSourceORM.source_item_id)
            ).all()
        )
        symbols = tuple(
            EventSymbolRecord(
                ticker=symbol.ticker,
                confidence=symbol.confidence,
                match_basis=symbol.match_basis,
                is_holding=(
                    symbol.ticker in current_holdings
                    if current_holdings is not None
                    else symbol.is_holding
                ),
                is_top30=symbol.is_top30,
            )
            for symbol in session.scalars(
                select(NewsEventSymbolORM)
                .where(NewsEventSymbolORM.event_id == row.id)
                .order_by(NewsEventSymbolORM.ticker)
            ).all()
        )
        reasons_json = _copy_json(row.importance_reasons_json)
        return EventVersionRecord(
            id=row.id,
            cluster_id=row.cluster_id,
            version=row.version,
            title=row.title,
            summary=row.summary,
            event_type=NewsEventType(row.event_type),
            importance=NewsImportance(row.importance),
            importance_score=row.importance_score,
            importance_reasons=tuple(
                ImportanceContribution(item["rule"], item["points"], item["reason"])
                for item in reasons_json
            ),
            official=row.official,
            conflicting_sources=row.conflicting_sources,
            low_confidence=row.low_confidence,
            published_at=_aware(row.published_at),
            event_at=_aware_optional(row.event_at),
            first_seen_at=_aware(row.first_seen_at),
            last_seen_at=_aware(row.last_seen_at),
            created_at=_aware(row.created_at),
            source_ids=source_ids,
            symbols=symbols,
        )

    @classmethod
    def _to_news_event(
        cls,
        session: Session,
        row: NewsEventORM,
        *,
        current_holdings: frozenset[str] | None = None,
    ) -> NewsEventRecord:
        sources = tuple(
            cls._to_source(source)
            for source in session.scalars(
                select(NewsSourceItemORM)
                .join(
                    NewsEventSourceORM,
                    NewsEventSourceORM.source_item_id == NewsSourceItemORM.id,
                )
                .where(NewsEventSourceORM.event_id == row.id)
                .order_by(NewsSourceItemORM.id)
            ).all()
        )
        analysis_row = session.scalar(
            select(NewsAiAnalysisORM)
            .where(
                NewsAiAnalysisORM.event_id == row.id,
                NewsAiAnalysisORM.event_version == row.version,
            )
            .order_by(NewsAiAnalysisORM.created_at.desc(), NewsAiAnalysisORM.id.desc())
            .limit(1)
        )
        return NewsEventRecord(
            event=cls._to_event(session, row, current_holdings=current_holdings),
            sources=sources,
            ai_analysis=cls._to_ai_analysis(analysis_row) if analysis_row is not None else None,
        )

    @staticmethod
    def _latest_holding_tickers(session: Session, mode: DataMode) -> frozenset[str]:
        universe_id = session.scalar(
            select(NewsUniverseSnapshotORM.id)
            .where(NewsUniverseSnapshotORM.mode == DataMode(mode).value)
            .order_by(
                NewsUniverseSnapshotORM.created_at.desc(),
                NewsUniverseSnapshotORM.id.desc(),
            )
            .limit(1)
        )
        if universe_id is None:
            return frozenset()
        return frozenset(
            session.scalars(
                select(NewsUniverseSymbolORM.ticker).where(
                    NewsUniverseSymbolORM.universe_id == universe_id,
                    NewsUniverseSymbolORM.is_holding.is_(True),
                )
            ).all()
        )

    @staticmethod
    def _to_ai_analysis(row: NewsAiAnalysisORM) -> AiAnalysisRecord:
        return AiAnalysisRecord(
            id=row.id,
            event_id=row.event_id,
            event_version=row.event_version,
            prompt_version=row.prompt_version,
            model=row.model,
            state=row.state,
            analysis=_copy_json(row.analysis_json),
            safe_error=_copy_json(row.safe_error_json),
            created_at=_aware(row.created_at),
        )

    @staticmethod
    def _to_run(row: NewsIngestionRunORM) -> NewsRunRecord:
        return NewsRunRecord(
            id=row.id,
            generic_run_id=row.generic_run_id,
            phase=NewsRunPhase(row.phase),
            mode=DataMode(row.mode),
            slot=row.slot,
            scheduled_for=_aware_optional(row.scheduled_for),
            started_at=_aware(row.started_at),
            completed_at=_aware_optional(row.completed_at),
            status=NewsRunStatus(row.status),
            universe_id=row.universe_id,
            requested_providers=tuple(_copy_json(row.requested_providers_json)),
            source_count=row.source_count,
            event_count=row.event_count,
            symbol_count=row.symbol_count,
            unmatched_count=row.unmatched_count,
            report_id=row.report_id,
            error_summary=_copy_json(row.error_summary_json),
        )

    @staticmethod
    def _to_provider_run(row: NewsProviderRunItemORM) -> ProviderRunRecord:
        return ProviderRunRecord(
            run_id=row.run_id,
            provider=row.provider,
            status=row.status,
            requests_used=row.requests_used,
            items_received=row.items_received,
            items_added=row.items_added,
            symbols_polled=row.symbols_polled,
            symbols_pending=row.symbols_pending,
            cursor_before=row.cursor_before,
            cursor_after=row.cursor_after,
            last_success_at=_aware_optional(row.last_success_at),
            retry_after=_aware_optional(row.retry_after),
            error=_copy_json(row.error_json),
        )

    @staticmethod
    def _to_cursor(row: NewsProviderCursorORM) -> ProviderCursorRecord:
        return ProviderCursorRecord(
            provider=row.provider,
            scope=row.scope,
            cursor=row.cursor,
            last_success_at=_aware_optional(row.last_success_at),
            budget_date=row.budget_date,
            requests_used=row.requests_used,
            consecutive_failures=row.consecutive_failures,
            circuit_open_until=_aware_optional(row.circuit_open_until),
            updated_at=_aware(row.updated_at),
        )

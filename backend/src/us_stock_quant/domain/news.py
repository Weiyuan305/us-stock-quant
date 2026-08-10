from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from types import MappingProxyType
from typing import Literal

type JsonScalar = str | int | float | bool | None
type JsonValue = JsonScalar | list[JsonValue] | tuple[JsonValue, ...] | Mapping[
    str, "JsonValue"
]

_SENSITIVE_METADATA_KEY = re.compile(r"key|secret|token|authorization", re.IGNORECASE)
ALLOWED_METADATA_KEYS = {
    "accession_number",
    "affected_products",
    "author",
    "category",
    "cik",
    "classification",
    "content_type",
    "country",
    "dataset",
    "dataset_last_updated",
    "domain",
    "entities",
    "event_code",
    "feed_category",
    "firm",
    "form_type",
    "images",
    "language",
    "match_score",
    "name",
    "overall_sentiment_label",
    "overall_sentiment_score",
    "product_type",
    "recalling_firm",
    "related",
    "report_date",
    "sentiment_score",
    "source_country",
    "source_domain",
    "source_kind",
    "status",
    "symbol",
    "type",
}
ALLOWED_SAFE_FIELD_KEYS = {
    "content_type",
    "field_names",
    "provider_item_id",
    "reason_code",
    "status_code",
    "title_hash",
    "url_host",
    "validation_fields",
}
MAX_METADATA_BYTES = 4096
MAX_SAFE_FIELDS_BYTES = 2048


class NewsImportance(StrEnum):
    CRITICAL = "critical"
    HIGH = "high"
    NORMAL = "normal"
    LOW_CONFIDENCE = "low_confidence"


class NewsEventType(StrEnum):
    SEC_FILING = "sec_filing"
    EARNINGS = "earnings"
    GUIDANCE = "guidance"
    MERGER = "merger"
    REGULATORY = "regulatory"
    PRODUCT = "product"
    MANAGEMENT = "management"
    MACRO = "macro"
    RECALL = "recall"
    MARKET = "market"
    OTHER = "other"


class NewsRunStatus(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    PARTIAL = "partial"
    FAILED = "failed"
    SKIPPED = "skipped"


class NewsRunPhase(StrEnum):
    FIXED = "fixed"
    INCREMENTAL = "incremental"


class NewsProviderState(StrEnum):
    HEALTHY = "healthy"
    PENDING = "pending"
    DEGRADED = "degraded"
    UNAVAILABLE = "unavailable"
    UNCONFIGURED = "unconfigured"


class NewsScope(StrEnum):
    ALL = "all"
    HOLDINGS = "holdings"
    TOP30 = "top30"


def _empty_mapping() -> Mapping[str, JsonValue]:
    return MappingProxyType({})


def _nonblank(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not (normalized := value.strip()):
        raise ValueError(f"{field_name} must be nonblank")
    return normalized


def _optional_nonblank(value: str | None, field_name: str) -> str | None:
    if value is None:
        return None
    return _nonblank(value, field_name)


def _utc(value: datetime, field_name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")
    return value.astimezone(UTC)


def _ticker(value: str, field_name: str = "ticker") -> str:
    return _nonblank(value, field_name).upper().replace(".", "-")


def _tickers(values: tuple[str, ...], field_name: str = "symbols") -> tuple[str, ...]:
    return tuple(_ticker(value, field_name) for value in values)


def _aliases(values: tuple[str, ...]) -> tuple[str, ...]:
    aliases: list[str] = []
    for value in values:
        normalized = _ticker(value, "alias")
        if normalized not in aliases:
            aliases.append(normalized)
    return tuple(aliases)


def _cik(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = _nonblank(value, "cik")
    if not normalized.isdigit() or len(normalized) > 10:
        raise ValueError("cik must contain at most ten digits")
    return normalized.zfill(10)


def _normalized_metadata_key(key: str) -> str:
    return re.sub(r"[\s-]+", "_", key.strip().lower())


def _validate_json_key(key: object, field_name: str, allowed_keys: set[str]) -> str:
    if not isinstance(key, str):
        raise ValueError(f"{field_name} keys must be strings")
    normalized = _normalized_metadata_key(key)
    if _SENSITIVE_METADATA_KEY.search(normalized):
        raise ValueError(f"{field_name} key contains sensitive data")
    if normalized not in allowed_keys:
        raise ValueError(f"{field_name} key {normalized!r} is not allowed")
    return normalized


def _validated_json_value(value: object, field_name: str, allowed_keys: set[str]) -> object:
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, str):
        if len(value) > 1000:
            raise ValueError(f"{field_name} string values cannot exceed 1000 characters")
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{field_name} must contain JSON-compatible values")
        return value
    if isinstance(value, Mapping):
        validated: dict[str, object] = {}
        for key, nested_value in value.items():
            validated_key = _validate_json_key(key, field_name, allowed_keys)
            if validated_key in validated:
                raise ValueError(f"{field_name} keys must not duplicate after normalization")
            validated[validated_key] = _validated_json_value(
                nested_value, field_name, allowed_keys
            )
        return validated
    if isinstance(value, list):
        return [_validated_json_value(item, field_name, allowed_keys) for item in value]
    if isinstance(value, tuple):
        raise ValueError(f"{field_name} must contain JSON-compatible values")
    raise ValueError(f"{field_name} must contain JSON-compatible values")


def _freeze_json(value: object) -> JsonValue:
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, Mapping):
        return MappingProxyType(
            {key: _freeze_json(nested_value) for key, nested_value in value.items()}
        )
    if isinstance(value, list):
        return tuple(_freeze_json(item) for item in value)
    raise AssertionError("JSON value must be validated before freezing")


def _freeze_mapping(
    value: Mapping[str, JsonValue],
    field_name: str,
    allowed_keys: set[str],
    max_bytes: int,
) -> Mapping[str, JsonValue]:
    validated = _validated_json_value(value, field_name, allowed_keys)
    if not isinstance(validated, dict):
        raise ValueError(f"{field_name} must be a mapping")
    serialized = json.dumps(
        validated,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    if len(serialized.encode("utf-8")) > max_bytes:
        raise ValueError(f"{field_name} cannot exceed {max_bytes} UTF-8 bytes")
    frozen = _freeze_json(validated)
    if not isinstance(frozen, Mapping):
        raise ValueError(f"{field_name} must be a mapping")
    return frozen


def _string_tuple(values: tuple[str, ...], field_name: str) -> tuple[str, ...]:
    return tuple(_nonblank(value, field_name) for value in values)


@dataclass(frozen=True, slots=True)
class NewsUniverseIdentity:
    ticker: str
    name: str
    aliases: tuple[str, ...] = ()
    cik: str | None = None
    sector: str | None = None
    exchange: str | None = None
    rank: int | None = None
    is_top30: bool = False
    is_holding: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "ticker", _ticker(self.ticker))
        object.__setattr__(self, "name", _nonblank(self.name, "name"))
        object.__setattr__(self, "aliases", _aliases(tuple(self.aliases)))
        object.__setattr__(self, "cik", _cik(self.cik))
        object.__setattr__(self, "sector", _optional_nonblank(self.sector, "sector"))
        object.__setattr__(self, "exchange", _optional_nonblank(self.exchange, "exchange"))
        if self.rank is not None and self.rank < 1:
            raise ValueError("rank must be at least one")


@dataclass(frozen=True, slots=True)
class NewsProviderCapabilities:
    market_wide: bool
    symbol_scoped: bool
    official: bool = False
    supports_cursor: bool = False
    streaming: bool = False
    no_sla: bool = False


@dataclass(frozen=True, slots=True)
class ProviderNewsItem:
    provider: str
    provider_item_id: str | None
    source_name: str
    url: str
    title: str
    excerpt: str | None
    published_at: datetime
    fetched_at: datetime
    symbols: tuple[str, ...] = ()
    is_official: bool = False
    metadata: Mapping[str, JsonValue] = field(default_factory=_empty_mapping)
    event_at: datetime | None = None

    def __post_init__(self) -> None:
        published_at = _utc(self.published_at, "published_at")
        fetched_at = _utc(self.fetched_at, "fetched_at")
        if published_at > fetched_at + timedelta(minutes=5):
            raise ValueError("published_at cannot be more than five minutes in the future")
        excerpt = self.excerpt
        if excerpt is not None and len(excerpt) > 600:
            raise ValueError("excerpt cannot exceed 600 characters")
        object.__setattr__(self, "provider", _nonblank(self.provider, "provider"))
        object.__setattr__(
            self,
            "provider_item_id",
            _optional_nonblank(self.provider_item_id, "provider_item_id"),
        )
        object.__setattr__(self, "source_name", _nonblank(self.source_name, "source_name"))
        object.__setattr__(self, "url", _nonblank(self.url, "url"))
        object.__setattr__(self, "title", _nonblank(self.title, "title"))
        object.__setattr__(self, "excerpt", _optional_nonblank(excerpt, "excerpt"))
        object.__setattr__(self, "published_at", published_at)
        object.__setattr__(self, "fetched_at", fetched_at)
        object.__setattr__(self, "symbols", _tickers(tuple(self.symbols)))
        object.__setattr__(
            self,
            "metadata",
            _freeze_mapping(
                self.metadata,
                "metadata",
                ALLOWED_METADATA_KEYS,
                MAX_METADATA_BYTES,
            ),
        )
        if self.event_at is not None:
            object.__setattr__(self, "event_at", _utc(self.event_at, "event_at"))


@dataclass(frozen=True, slots=True)
class RejectedProviderItem:
    provider: str
    provider_item_id: str | None
    reason: str
    safe_fields: Mapping[str, JsonValue] = field(default_factory=_empty_mapping)

    def __post_init__(self) -> None:
        object.__setattr__(self, "provider", _nonblank(self.provider, "provider"))
        object.__setattr__(
            self,
            "provider_item_id",
            _optional_nonblank(self.provider_item_id, "provider_item_id"),
        )
        object.__setattr__(self, "reason", _nonblank(self.reason, "reason"))
        object.__setattr__(
            self,
            "safe_fields",
            _freeze_mapping(
                self.safe_fields,
                "safe_fields",
                ALLOWED_SAFE_FIELD_KEYS,
                MAX_SAFE_FIELDS_BYTES,
            ),
        )


@dataclass(frozen=True, slots=True)
class NormalizedSourceItem:
    provider: str
    provider_item_id: str | None
    source_name: str
    canonical_url: str
    title: str
    excerpt: str | None
    published_at: datetime
    fetched_at: datetime
    content_hash: str
    symbols: tuple[str, ...] = ()
    is_official: bool = False
    metadata: Mapping[str, JsonValue] = field(default_factory=_empty_mapping)
    event_at: datetime | None = None

    def __post_init__(self) -> None:
        excerpt = self.excerpt
        if excerpt is not None and len(excerpt) > 600:
            raise ValueError("excerpt cannot exceed 600 characters")
        object.__setattr__(self, "provider", _nonblank(self.provider, "provider"))
        object.__setattr__(
            self,
            "provider_item_id",
            _optional_nonblank(self.provider_item_id, "provider_item_id"),
        )
        object.__setattr__(self, "source_name", _nonblank(self.source_name, "source_name"))
        object.__setattr__(self, "canonical_url", _nonblank(self.canonical_url, "canonical_url"))
        object.__setattr__(self, "title", _nonblank(self.title, "title"))
        object.__setattr__(self, "excerpt", _optional_nonblank(excerpt, "excerpt"))
        object.__setattr__(self, "published_at", _utc(self.published_at, "published_at"))
        object.__setattr__(self, "fetched_at", _utc(self.fetched_at, "fetched_at"))
        object.__setattr__(self, "content_hash", _nonblank(self.content_hash, "content_hash"))
        object.__setattr__(self, "symbols", _tickers(tuple(self.symbols)))
        object.__setattr__(
            self,
            "metadata",
            _freeze_mapping(
                self.metadata,
                "metadata",
                ALLOWED_METADATA_KEYS,
                MAX_METADATA_BYTES,
            ),
        )
        if self.event_at is not None:
            object.__setattr__(self, "event_at", _utc(self.event_at, "event_at"))


@dataclass(frozen=True, slots=True)
class ResolvedSymbol:
    ticker: str
    confidence: float
    match_basis: str

    def __post_init__(self) -> None:
        if isinstance(self.confidence, bool) or not 0 <= self.confidence <= 1:
            raise ValueError("confidence must be between zero and one")
        object.__setattr__(self, "ticker", _ticker(self.ticker))
        object.__setattr__(self, "match_basis", _nonblank(self.match_basis, "match_basis"))


@dataclass(frozen=True, slots=True)
class ImportanceContribution:
    rule: str
    points: int
    reason: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "rule", _nonblank(self.rule, "rule"))
        object.__setattr__(self, "reason", _nonblank(self.reason, "reason"))


@dataclass(frozen=True, slots=True)
class NewsEventVersion:
    id: str
    cluster_id: str
    version: int
    title: str
    summary: str | None
    event_type: NewsEventType
    importance: NewsImportance
    importance_score: int
    importance_contributions: tuple[ImportanceContribution, ...]
    official: bool
    conflicting_sources: bool
    low_confidence: bool
    published_at: datetime
    first_seen_at: datetime
    last_seen_at: datetime
    source_ids: tuple[str, ...]
    symbols: tuple[ResolvedSymbol, ...]
    event_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.version < 1:
            raise ValueError("version must be at least one")
        if isinstance(self.importance_score, bool) or not 0 <= self.importance_score <= 100:
            raise ValueError("importance_score must be between zero and 100")
        object.__setattr__(self, "id", _nonblank(self.id, "id"))
        object.__setattr__(self, "cluster_id", _nonblank(self.cluster_id, "cluster_id"))
        object.__setattr__(self, "title", _nonblank(self.title, "title"))
        object.__setattr__(self, "summary", _optional_nonblank(self.summary, "summary"))
        object.__setattr__(self, "event_type", NewsEventType(self.event_type))
        object.__setattr__(self, "importance", NewsImportance(self.importance))
        object.__setattr__(self, "importance_contributions", tuple(self.importance_contributions))
        object.__setattr__(self, "published_at", _utc(self.published_at, "published_at"))
        object.__setattr__(self, "first_seen_at", _utc(self.first_seen_at, "first_seen_at"))
        object.__setattr__(self, "last_seen_at", _utc(self.last_seen_at, "last_seen_at"))
        object.__setattr__(self, "source_ids", _string_tuple(tuple(self.source_ids), "source_id"))
        object.__setattr__(self, "symbols", tuple(self.symbols))
        if self.event_at is not None:
            object.__setattr__(self, "event_at", _utc(self.event_at, "event_at"))


@dataclass(frozen=True, slots=True)
class NewsFetchRequest:
    since: datetime
    until: datetime
    universe: tuple[NewsUniverseIdentity, ...]
    cursor: str | None
    limit: int
    scope: str

    def __post_init__(self) -> None:
        since = _utc(self.since, "since")
        until = _utc(self.until, "until")
        if since > until:
            raise ValueError("since must not be after until")
        if isinstance(self.limit, bool) or self.limit < 1:
            raise ValueError("limit must be at least one")
        object.__setattr__(self, "since", since)
        object.__setattr__(self, "until", until)
        object.__setattr__(self, "universe", tuple(self.universe))
        object.__setattr__(self, "cursor", _optional_nonblank(self.cursor, "cursor"))
        object.__setattr__(self, "scope", _nonblank(self.scope, "scope"))


@dataclass(frozen=True, slots=True)
class NewsFetchPage:
    items: tuple[ProviderNewsItem, ...]
    next_cursor: str | None
    request_count: int
    exhausted: bool
    rejected: tuple[RejectedProviderItem, ...] = ()
    covered_symbols: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if isinstance(self.request_count, bool) or self.request_count < 0:
            raise ValueError("request_count must not be negative")
        object.__setattr__(self, "items", tuple(self.items))
        object.__setattr__(self, "next_cursor", _optional_nonblank(self.next_cursor, "next_cursor"))
        object.__setattr__(self, "rejected", tuple(self.rejected))
        object.__setattr__(
            self,
            "covered_symbols",
            tuple(dict.fromkeys(_tickers(tuple(self.covered_symbols), "covered_symbol"))),
        )


@dataclass(frozen=True, slots=True)
class NewsProviderProbe:
    provider: str
    configured: bool
    state: NewsProviderState
    capabilities: NewsProviderCapabilities
    message: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "provider", _nonblank(self.provider, "provider"))
        state = NewsProviderState(self.state)
        if not self.configured and state is not NewsProviderState.UNCONFIGURED:
            raise ValueError("unconfigured providers must use UNCONFIGURED state")
        if self.configured and state is NewsProviderState.UNCONFIGURED:
            raise ValueError("configured providers cannot be UNCONFIGURED")
        object.__setattr__(self, "state", state)
        object.__setattr__(self, "message", _optional_nonblank(self.message, "message"))


@dataclass(frozen=True, slots=True)
class NewsAnalysis:
    summary_zh: str
    confirmed_facts: tuple[str, ...]
    impact_direction: Literal["positive", "negative", "mixed", "uncertain"]
    horizon: Literal["intraday", "days", "weeks", "long_term"]
    catalysts: tuple[str, ...]
    risks: tuple[str, ...]
    uncertainties: tuple[str, ...]
    needs_human_review: tuple[str, ...]

    def __post_init__(self) -> None:
        if self.impact_direction not in {"positive", "negative", "mixed", "uncertain"}:
            raise ValueError("impact_direction is invalid")
        if self.horizon not in {"intraday", "days", "weeks", "long_term"}:
            raise ValueError("horizon is invalid")
        object.__setattr__(self, "summary_zh", _nonblank(self.summary_zh, "summary_zh"))
        object.__setattr__(
            self,
            "confirmed_facts",
            _string_tuple(tuple(self.confirmed_facts), "confirmed_fact"),
        )
        object.__setattr__(self, "catalysts", _string_tuple(tuple(self.catalysts), "catalyst"))
        object.__setattr__(self, "risks", _string_tuple(tuple(self.risks), "risk"))
        object.__setattr__(
            self,
            "uncertainties",
            _string_tuple(tuple(self.uncertainties), "uncertainty"),
        )
        object.__setattr__(
            self,
            "needs_human_review",
            _string_tuple(tuple(self.needs_human_review), "needs_human_review"),
        )

"""Deterministic application services for turning provider news into events."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from hashlib import sha256
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from us_stock_quant.domain.news import (
    ImportanceContribution,
    JsonValue,
    NewsEventType,
    NewsEventVersion,
    NewsImportance,
    NewsUniverseIdentity,
    NormalizedSourceItem,
    ProviderNewsItem,
    ResolvedSymbol,
)

WEIGHTS = {
    "official": 30,
    "material_event": 25,
    "holding": 20,
    "top30": 12,
    "corroboration": 10,
    "broad_impact": 8,
    "recency": 10,
    "conflict": -10,
}

MATERIAL_TYPES = frozenset(
    {
        NewsEventType.SEC_FILING,
        NewsEventType.EARNINGS,
        NewsEventType.GUIDANCE,
        NewsEventType.MERGER,
        NewsEventType.REGULATORY,
        NewsEventType.RECALL,
    }
)

_LEGAL_SUFFIXES = frozenset(
    {"inc", "incorporated", "corporation", "corp", "company", "co", "ltd", "limited", "plc"}
)
_GENERIC_NAME_WORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "apple",
        "at",
        "bank",
        "best",
        "business",
        "capital",
        "company",
        "day",
        "first",
        "for",
        "from",
        "general",
        "global",
        "group",
        "home",
        "market",
        "new",
        "one",
        "or",
        "our",
        "service",
        "the",
        "this",
        "today",
        "union",
        "us",
        "world",
    }
)
_TRACKING_QUERY_NAMES = frozenset({"ref", "source", "campaign"})
_WHITESPACE = re.compile(r"\s+")
_WORD = re.compile(r"\b[a-z0-9]+\b")


@dataclass(frozen=True, slots=True)
class ImportanceContext:
    event_type: NewsEventType
    official: bool
    holding: bool
    top30: bool
    independent_sources: int
    affected_symbols: int
    age_hours: float
    conflicting_sources: bool
    minimum_symbol_confidence: float
    sector_wide: bool = False


@dataclass(frozen=True, slots=True)
class ImportanceResult:
    importance: NewsImportance
    score: int
    contributions: tuple[ImportanceContribution, ...]


@dataclass(frozen=True, slots=True)
class ClusterCandidate:
    cluster_id: str
    item: NormalizedSourceItem
    symbols: tuple[ResolvedSymbol, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "symbols", tuple(self.symbols))


def _collapsed(value: str) -> str:
    return _WHITESPACE.sub(" ", value).strip()


def _thaw_json(value: JsonValue) -> JsonValue:
    if isinstance(value, Mapping):
        return {key: _thaw_json(nested) for key, nested in value.items()}
    if isinstance(value, tuple):
        return [_thaw_json(nested) for nested in value]
    return value


def replace_normalized_source_item(
    item: NormalizedSourceItem, **changes: object
) -> NormalizedSourceItem:
    return replace(
        item,
        metadata={key: _thaw_json(value) for key, value in item.metadata.items()},
        **changes,
    )


def _canonical_url(url: str) -> str:
    parts = urlsplit(url)
    credentials, separator, host = parts.netloc.rpartition("@")
    normalized_netloc = f"{credentials}@{host.casefold()}" if separator else parts.netloc.casefold()
    retained = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if not (key.casefold().startswith("utm_") or key.casefold() in _TRACKING_QUERY_NAMES)
    ]
    retained.sort()
    return urlunsplit(
        (parts.scheme.casefold(), normalized_netloc, parts.path, urlencode(retained), "")
    )


def normalize_source_item(item: ProviderNewsItem) -> NormalizedSourceItem:
    """Remove tracking variance while preserving the validated provider payload."""
    title = _collapsed(item.title)
    canonical_url = _canonical_url(item.url)
    content_hash = sha256(f"{title}\n{canonical_url}".encode()).hexdigest()
    return NormalizedSourceItem(
        provider=item.provider,
        provider_item_id=item.provider_item_id,
        source_name=item.source_name,
        canonical_url=canonical_url,
        title=title,
        excerpt=item.excerpt,
        published_at=item.published_at,
        fetched_at=item.fetched_at,
        content_hash=content_hash,
        symbols=item.symbols,
        is_official=item.is_official,
        metadata={key: _thaw_json(value) for key, value in item.metadata.items()},
        event_at=item.event_at,
    )


def _metadata_text(item: ProviderNewsItem | NormalizedSourceItem, key: str) -> str:
    value = item.metadata.get(key)
    return value.casefold() if isinstance(value, str) else ""


def _text(item: ProviderNewsItem | NormalizedSourceItem) -> str:
    return " ".join(part for part in (item.title, item.excerpt or "") if part).casefold()


def _has(text: str, *terms: str) -> bool:
    return any(re.search(rf"\b{re.escape(term)}\b", text) for term in terms)


def classify_event_type(item: ProviderNewsItem | NormalizedSourceItem) -> NewsEventType:
    """Classify only deterministic source metadata and headline/excerpt evidence."""
    provider = item.provider.casefold()
    metadata = item.metadata
    title = item.title.casefold()
    text = _text(item)
    dataset = _metadata_text(item, "dataset")
    classification = _metadata_text(item, "classification")
    feed_category = _metadata_text(item, "feed_category")

    if provider == "sec" or metadata.get("form_type") or metadata.get("accession_number"):
        return NewsEventType.SEC_FILING
    if "recall" in dataset or "recall" in classification or _has(title, "recall", "recalled"):
        return NewsEventType.RECALL
    if _has(text, "earnings", "results"):
        return NewsEventType.EARNINGS
    if _has(text, "guidance", "forecast", "outlook"):
        return NewsEventType.GUIDANCE
    if _has(text, "merger", "acquisition", "takeover"):
        return NewsEventType.MERGER
    if _has(text, "fda", "ftc", "doj", "regulator", "regulatory", "enforcement"):
        return NewsEventType.REGULATORY
    if _has(text, "ceo", "cfo", "appoint", "appointed", "resign", "resigns", "resigned"):
        return NewsEventType.MANAGEMENT
    if _has(text, "launch", "launches", "launched", "product"):
        return NewsEventType.PRODUCT
    if _has(text, "fed", "rates", "cpi", "economy") or "monetary policy" in feed_category:
        return NewsEventType.MACRO
    if _has(text, "rally", "selloff", "market-wide", "marketwide"):
        return NewsEventType.MARKET
    return NewsEventType.OTHER


def _name_key(value: str) -> str:
    tokens = _WORD.findall(value.casefold())
    while tokens and tokens[-1] in _LEGAL_SUFFIXES:
        tokens.pop()
    return " ".join(tokens)


def _safe_name(value: str) -> bool:
    return len(value) >= 5 and value not in _GENERIC_NAME_WORDS


def _metadata_names(item: ProviderNewsItem | NormalizedSourceItem) -> tuple[str, ...]:
    names: list[str] = []
    for key in ("name", "recalling_firm"):
        value = item.metadata.get(key)
        if isinstance(value, str):
            names.append(value)
    entities = item.metadata.get("entities")
    if isinstance(entities, tuple):
        for entity in entities:
            if isinstance(entity, Mapping):
                value = entity.get("name")
                if isinstance(value, str):
                    names.append(value)
    return tuple(names)


def _ciks(item: ProviderNewsItem | NormalizedSourceItem) -> frozenset[str]:
    ciks: set[str] = set()
    value = item.metadata.get("cik")
    if isinstance(value, str) and value.isdigit() and len(value) <= 10:
        ciks.add(value.zfill(10))
    entities = item.metadata.get("entities")
    if isinstance(entities, tuple):
        for entity in entities:
            if isinstance(entity, Mapping):
                value = entity.get("cik")
                if isinstance(value, str) and value.isdigit() and len(value) <= 10:
                    ciks.add(value.zfill(10))
    return frozenset(ciks)


def _provider_symbols(item: ProviderNewsItem | NormalizedSourceItem) -> frozenset[str]:
    symbols = set(item.symbols)
    value = item.metadata.get("symbol")
    if isinstance(value, str) and value.strip():
        symbols.add(value.strip().upper().replace(".", "-"))
    entities = item.metadata.get("entities")
    if isinstance(entities, tuple):
        for entity in entities:
            if isinstance(entity, Mapping):
                value = entity.get("symbol")
                if isinstance(value, str) and value.strip():
                    symbols.add(value.strip().upper().replace(".", "-"))
    return frozenset(symbols)


class TickerResolver:
    def resolve(
        self,
        item: ProviderNewsItem | NormalizedSourceItem,
        universe: tuple[NewsUniverseIdentity, ...],
    ) -> tuple[ResolvedSymbol, ...]:
        by_ticker = {identity.ticker: identity for identity in universe}
        matches: dict[str, ResolvedSymbol] = {}

        def add(identity: NewsUniverseIdentity, confidence: float, basis: str) -> None:
            existing = matches.get(identity.ticker)
            candidate = ResolvedSymbol(identity.ticker, confidence, basis)
            if existing is None or candidate.confidence > existing.confidence:
                matches[identity.ticker] = candidate

        for ticker in _provider_symbols(item):
            if identity := by_ticker.get(ticker):
                add(identity, 1.0, "provider_symbol")

        ciks = _ciks(item)
        for identity in universe:
            if identity.cik and identity.cik in ciks:
                add(identity, 1.0, "cik")

        supplied_names = {_name_key(name) for name in _metadata_names(item)}
        for identity in universe:
            identity_name = _name_key(identity.name)
            if identity_name and identity_name in supplied_names:
                add(identity, 0.94, "exact_name")

        tokens = set(_WORD.findall(_text(item)))
        aliases: dict[str, list[NewsUniverseIdentity]] = {}
        for identity in universe:
            for alias in identity.aliases:
                alias_key = _name_key(alias)
                if _safe_name(alias_key):
                    aliases.setdefault(alias_key, []).append(identity)
        for alias, identities in aliases.items():
            if len(identities) == 1 and all(token in tokens for token in alias.split()):
                add(identities[0], 0.86, "alias")

        return tuple(sorted(matches.values(), key=lambda match: (-match.confidence, match.ticker)))


def _title_similarity(left: str, right: str) -> float:
    return SequenceMatcher(None, _collapsed(left).casefold(), _collapsed(right).casefold()).ratio()


def _source_id(item: NormalizedSourceItem) -> str:
    return f"{item.provider}:{item.provider_item_id or item.content_hash}"


class EventClusterer:
    def __init__(self, similarity_threshold: float = 0.92, window_hours: float = 36) -> None:
        self.similarity_threshold = similarity_threshold
        self.window_hours = window_hours

    @staticmethod
    def cluster_id_for(item: NormalizedSourceItem) -> str:
        key = "\n".join(
            (
                item.provider,
                item.provider_item_id or item.canonical_url,
                item.published_at.isoformat(),
            )
        )
        return sha256(key.encode()).hexdigest()[:16]

    def same_event(
        self,
        left: NormalizedSourceItem,
        right: NormalizedSourceItem,
        symbols: Iterable[str | ResolvedSymbol] = (),
    ) -> bool:
        if (
            left.provider.casefold() == right.provider.casefold()
            and left.provider_item_id is not None
            and left.provider_item_id == right.provider_item_id
        ):
            return True
        if left.canonical_url == right.canonical_url:
            return True
        high_confidence = {
            (
                symbol.ticker
                if isinstance(symbol, ResolvedSymbol)
                else symbol.upper().replace(".", "-")
            )
            for symbol in symbols
            if not isinstance(symbol, ResolvedSymbol) or symbol.confidence >= 0.80
        }
        if not high_confidence:
            return False
        if abs(left.published_at - right.published_at) > timedelta(hours=self.window_hours):
            return False
        return _title_similarity(left.title, right.title) >= self.similarity_threshold

    def assign(
        self, item: NormalizedSourceItem, candidates: Iterable[ClusterCandidate]
    ) -> str | None:
        matched: list[tuple[float, str]] = []
        for candidate in candidates:
            symbols = tuple(
                symbol
                for symbol in candidate.symbols
                if symbol.confidence >= 0.80 and symbol.ticker in item.symbols
            )
            if self.same_event(item, candidate.item, symbols):
                matched.append(
                    (_title_similarity(item.title, candidate.item.title), candidate.cluster_id)
                )
        return min(matched, key=lambda entry: (-entry[0], entry[1]))[1] if matched else None

    def version(
        self,
        previous: NewsEventVersion | None,
        cluster_id: str,
        sources: Iterable[NormalizedSourceItem],
        symbols: Iterable[ResolvedSymbol],
        event_type: NewsEventType,
        importance: ImportanceResult,
        now: datetime,
    ) -> NewsEventVersion:
        source_items = tuple(sources)
        if not source_items:
            raise ValueError("sources must not be empty")
        source_ids = tuple(sorted(_source_id(source) for source in source_items))
        ordered_symbols = tuple(
            sorted(symbols, key=lambda symbol: (-symbol.confidence, symbol.ticker))
        )
        chosen = min(
            source_items,
            key=lambda source: (
                0 if source.is_official else 1,
                source.published_at,
                source.source_name.casefold(),
                _source_id(source),
            ),
        )
        conflicting = any(
            _title_similarity(left.title, right.title) < 0.50
            for index, left in enumerate(source_items)
            for right in source_items[index + 1 :]
        )
        published_at = min(source.published_at for source in source_items)
        last_seen_at = max(source.fetched_at for source in source_items)
        future_event_times = [
            source.event_at for source in source_items if source.event_at and source.event_at > now
        ]
        event_at = min(future_event_times) if future_event_times else None
        low_confidence = importance.importance is NewsImportance.LOW_CONFIDENCE

        unchanged = previous is not None and (
            previous.source_ids == source_ids
            and previous.symbols == ordered_symbols
            and previous.conflicting_sources == conflicting
            and previous.event_type is NewsEventType(event_type)
            and previous.importance is importance.importance
            and previous.importance_score == importance.score
            and previous.title == chosen.title
        )
        if unchanged:
            return previous
        version = 1 if previous is None else previous.version + 1
        return NewsEventVersion(
            id=f"{cluster_id}-v{version}",
            cluster_id=cluster_id,
            version=version,
            title=chosen.title,
            summary=chosen.excerpt,
            event_type=event_type,
            importance=importance.importance,
            importance_score=importance.score,
            importance_contributions=importance.contributions,
            official=any(source.is_official for source in source_items),
            conflicting_sources=conflicting,
            low_confidence=low_confidence,
            published_at=published_at,
            first_seen_at=now if previous is None else previous.first_seen_at,
            last_seen_at=last_seen_at,
            source_ids=source_ids,
            symbols=ordered_symbols,
            event_at=event_at,
        )


class ImportanceEngine:
    def score(self, context: ImportanceContext) -> ImportanceResult:
        contributions: list[ImportanceContribution] = []

        def contribute(rule: str, reason: str) -> None:
            contributions.append(ImportanceContribution(rule, WEIGHTS[rule], reason))

        if context.official:
            contribute("official", "Official source")
        if NewsEventType(context.event_type) in MATERIAL_TYPES:
            contribute("material_event", "Material event type")
        if context.holding:
            contribute("holding", "Portfolio holding")
        if context.top30:
            contribute("top30", "Top-30 universe member")
        if context.independent_sources >= 2:
            contribute("corroboration", "Two or more independent sources")
        if context.affected_symbols >= 3 or context.sector_wide:
            contribute("broad_impact", "Broad symbol or sector impact")
        if context.age_hours <= 6:
            contribute("recency", "Published within six hours")
        if context.conflicting_sources:
            contribute("conflict", "Conflicting source titles")
        score = min(100, max(0, sum(entry.points for entry in contributions)))
        return ImportanceResult(
            importance=classify_importance(score, context.minimum_symbol_confidence),
            score=score,
            contributions=tuple(contributions),
        )


def classify_importance(score: int, minimum_confidence: float) -> NewsImportance:
    if minimum_confidence < 0.80:
        return NewsImportance.LOW_CONFIDENCE
    if score >= 70:
        return NewsImportance.CRITICAL
    if score >= 45:
        return NewsImportance.HIGH
    return NewsImportance.NORMAL

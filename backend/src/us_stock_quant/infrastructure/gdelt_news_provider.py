from __future__ import annotations

import hashlib
import re
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from threading import Lock
from urllib.parse import unquote, urlsplit, urlunsplit

from us_stock_quant.domain.news import (
    NewsFetchPage,
    NewsFetchRequest,
    NewsProviderProbe,
    NewsProviderState,
    NewsUniverseIdentity,
    ProviderNewsItem,
    RejectedProviderItem,
)
from us_stock_quant.infrastructure.news_provider_base import (
    DEFAULT_POLICIES,
    NEWS_PROVIDER_CAPABILITIES,
    NewsHttpClient,
)
from us_stock_quant.infrastructure.provider_errors import ProviderError

_SAFE_QUERY_TEXT = re.compile(r"[^A-Za-z0-9 .&-]+")
_QUERY_OPERATOR = re.compile(r"\b(?:AND|OR|NOT)\b", re.IGNORECASE)
_SENSITIVE_VALUE = re.compile(r"key|secret|token|authorization|bearer(?:\s|$)", re.IGNORECASE)
_MAX_VENDOR_TEXT = 200
_MIN_REQUEST_INTERVAL_SECONDS = 6.0


class GdeltNewsProvider:
    name = "gdelt"
    capabilities = NEWS_PROVIDER_CAPABILITIES[name]
    url = "https://api.gdeltproject.org/api/v2/doc/doc"

    def __init__(
        self,
        *,
        client: NewsHttpClient | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        monotonic: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self._client = client or NewsHttpClient(self.name)
        self._clock = clock
        self._monotonic = monotonic
        self._sleeper = sleeper
        self._last_request_started_at: float | None = None
        self._request_lock = Lock()

    def __repr__(self) -> str:
        return "GdeltNewsProvider(configured=True)"

    @staticmethod
    def _safe_client_error(error: Exception) -> tuple[str, bool, int | None, float | None]:
        if isinstance(error, ProviderError):
            return (
                error.category,
                error.retryable,
                error.status_code,
                error.retry_after_seconds,
            )
        return ("unavailable", True, None, None)

    def _get_json(self, params: Mapping[str, object]) -> object:
        failure: tuple[str, bool, int | None, float | None] | None = None
        with self._request_lock:
            started_at = self._monotonic()
            if self._last_request_started_at is not None:
                remaining = _MIN_REQUEST_INTERVAL_SECONDS - (
                    started_at - self._last_request_started_at
                )
                if remaining > 0:
                    self._sleeper(remaining)
                    started_at = self._monotonic()
            self._last_request_started_at = started_at
            try:
                return self._client.get_json(self.url, params=params)
            except Exception as error:
                failure = self._safe_client_error(error)
        assert failure is not None
        category, retryable, status_code, retry_after = failure
        if category == "invalid_response" and status_code == 200:
            category = "rate_limited"
            retryable = True
            retry_after = max(_MIN_REQUEST_INTERVAL_SECONDS, retry_after or 0.0)
        raise ProviderError(
            "GDELT News request failed.",
            category=category,
            retryable=retryable,
            status_code=status_code,
            retry_after_seconds=retry_after,
        ) from None

    @staticmethod
    def _ordered_identities(
        universe: tuple[NewsUniverseIdentity, ...],
    ) -> tuple[NewsUniverseIdentity, ...]:
        result: list[NewsUniverseIdentity] = []
        seen: set[str] = set()
        for identity in sorted(universe, key=lambda item: (item.ticker, item.name.casefold())):
            if identity.ticker in seen:
                continue
            seen.add(identity.ticker)
            result.append(identity)
        return tuple(result)

    @staticmethod
    def _safe_query_term(value: str) -> str | None:
        without_operators = _QUERY_OPERATOR.sub(" ", value)
        normalized = " ".join(_SAFE_QUERY_TEXT.sub("", without_operators).split())
        if not normalized:
            return None
        return normalized[:100]

    @classmethod
    def _queries(cls, request: NewsFetchRequest) -> tuple[str, ...]:
        identities = cls._ordered_identities(request.universe)
        if not identities:
            return ("sourcelang:english",)
        queries: list[str] = []
        cap = DEFAULT_POLICIES[cls.name].cap
        for index in range(0, len(identities), 12):
            if len(queries) >= cap:
                break
            terms: list[str] = []
            for identity in identities[index : index + 12]:
                for raw in (identity.name, identity.ticker):
                    term = cls._safe_query_term(raw)
                    if term is not None and term.casefold() not in {
                        existing.casefold() for existing in terms
                    }:
                        terms.append(term)
            expression = " OR ".join(f'"{term}"' for term in terms)
            queries.append(f"({expression}) AND sourcelang:english")
        return tuple(queries)

    @staticmethod
    def _params(request: NewsFetchRequest, query: str) -> dict[str, object]:
        return {
            "query": query,
            "mode": "artlist",
            "format": "json",
            "maxrecords": 250,
            "startdatetime": request.since.astimezone(UTC).strftime("%Y%m%d%H%M%S"),
            "enddatetime": request.until.astimezone(UTC).strftime("%Y%m%d%H%M%S"),
        }

    @staticmethod
    def _bounded_text(value: object, *, required: bool = False) -> str | None:
        if isinstance(value, str) and (normalized := value.strip()):
            if len(normalized) <= _MAX_VENDOR_TEXT:
                return normalized
        if required:
            raise ValueError("provider text is invalid")
        return None

    @staticmethod
    def _article_url(value: object) -> str:
        parsed = None
        if isinstance(value, str) and value.strip():
            try:
                parsed = urlsplit(value.strip())
            except (TypeError, ValueError, OverflowError, OSError):
                pass
        if (
            parsed is None
            or parsed.scheme.lower() not in {"http", "https"}
            or not parsed.netloc
            or parsed.username is not None
            or parsed.password is not None
            or "@" in unquote(parsed.netloc)
        ):
            raise ValueError("article URL is invalid") from None
        return urlunsplit((parsed.scheme.lower(), parsed.netloc, parsed.path, "", ""))

    @staticmethod
    def _timestamp(value: object) -> datetime:
        parsed: datetime | None = None
        if isinstance(value, str) and value.strip():
            candidate = value.strip()
            try:
                parsed = datetime.strptime(candidate, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
            except (TypeError, ValueError, OverflowError, OSError):
                try:
                    iso = datetime.fromisoformat(candidate.replace("Z", "+00:00"))
                    if iso.tzinfo is not None and iso.utcoffset() is not None:
                        parsed = iso.astimezone(UTC)
                except (TypeError, ValueError, OverflowError, OSError):
                    pass
        if parsed is None:
            raise ValueError("invalid provider timestamp") from None
        return parsed

    def _item(self, raw: object, *, fetched_at: datetime) -> ProviderNewsItem:
        if not isinstance(raw, Mapping):
            raise ValueError("news row must be an object")
        title = self._bounded_text(raw.get("title"), required=True)
        assert title is not None
        url = self._article_url(raw.get("url"))
        published_at = self._timestamp(raw.get("seendate"))
        provider_id = hashlib.sha256(f"{url}\n{published_at.isoformat()}".encode()).hexdigest()
        domain = self._bounded_text(raw.get("domain"))
        source_country = self._bounded_text(raw.get("sourcecountry"))
        language = self._bounded_text(raw.get("language"))
        metadata: dict[str, str] = {}
        if source_country is not None and _SENSITIVE_VALUE.search(source_country) is None:
            metadata["source_country"] = source_country
        if language is not None and _SENSITIVE_VALUE.search(language) is None:
            metadata["language"] = language
        safe_domain = (
            domain if domain is not None and _SENSITIVE_VALUE.search(domain) is None else None
        )
        if safe_domain is not None:
            metadata["domain"] = safe_domain
        return ProviderNewsItem(
            provider=self.name,
            provider_item_id=provider_id,
            source_name=safe_domain or "GDELT",
            url=url,
            title=title,
            excerpt=None,
            published_at=published_at,
            fetched_at=fetched_at,
            symbols=(),
            is_official=False,
            metadata=metadata,
        )

    @staticmethod
    def _root_rows(payload: object) -> list[object]:
        rows: list[object] | None = None
        invalid = False
        try:
            if isinstance(payload, Mapping):
                articles = payload.get("articles")
                if isinstance(articles, list):
                    rows = []
                    iterator = iter(articles)
                    for _ in range(251):
                        try:
                            rows.append(next(iterator))
                        except StopIteration:
                            break
                    if len(rows) > 250:
                        invalid = True
        except Exception:
            invalid = True
        if rows is None or invalid:
            raise ProviderError(
                "GDELT News returned an invalid response.",
                category="schema_changed",
                retryable=False,
            ) from None
        return rows

    def fetch(self, request: NewsFetchRequest) -> NewsFetchPage:
        fetched_at = self._clock().astimezone(UTC)
        items: list[ProviderNewsItem] = []
        rejected: list[RejectedProviderItem] = []
        seen_ids: set[str] = set()
        calls = 0
        for query in self._queries(request):
            calls += 1
            try:
                payload = self._get_json(self._params(request, query))
            except ProviderError as error:
                raise error.with_consumed_requests(calls) from None
            for raw in self._root_rows(payload):
                try:
                    item = self._item(raw, fetched_at=fetched_at)
                except Exception:
                    rejected.append(
                        RejectedProviderItem(
                            provider=self.name,
                            provider_item_id=None,
                            reason="invalid_provider_item",
                        )
                    )
                    continue
                assert item.provider_item_id is not None
                if item.provider_item_id in seen_ids:
                    continue
                seen_ids.add(item.provider_item_id)
                items.append(item)
        return NewsFetchPage(tuple(items), None, calls, True, tuple(rejected))

    def probe(self) -> NewsProviderProbe:
        now = self._clock().astimezone(UTC)
        request = NewsFetchRequest(
            since=now - timedelta(days=1),
            until=now,
            universe=(),
            cursor=None,
            limit=1,
            scope="all",
        )
        failure: ProviderError | None = None
        try:
            self.fetch(request)
        except ProviderError as error:
            failure = error
        if failure is None:
            return NewsProviderProbe(self.name, True, NewsProviderState.HEALTHY, self.capabilities)
        if failure.status_code in {401, 403} or failure.category == "authentication":
            state = NewsProviderState.UNAVAILABLE
            message = "GDELT News access is unavailable."
        elif (
            failure.status_code == 429
            or failure.retryable
            or (failure.status_code is not None and 500 <= failure.status_code <= 599)
        ):
            state = NewsProviderState.DEGRADED
            message = "GDELT News is temporarily unavailable."
        else:
            state = NewsProviderState.UNAVAILABLE
            message = "GDELT News returned an invalid response."
        return NewsProviderProbe(self.name, True, state, self.capabilities, message)

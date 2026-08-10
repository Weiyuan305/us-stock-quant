from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from urllib.parse import unquote, urlsplit, urlunsplit

from pydantic import SecretStr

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

_CURSOR = re.compile(r"batch:(\d+)")
_TOPIC = re.compile(r"[a-z0-9_]+")
_SENSITIVE_VALUE = re.compile(r"key|secret|token|authorization|bearer(?:\s|$)", re.IGNORECASE)
_MAX_PROVIDER_ID = 200
_MAX_VENDOR_TEXT = 200


class AlphaVantageNewsProvider:
    name = "alpha_vantage"
    capabilities = NEWS_PROVIDER_CAPABILITIES[name]
    url = "https://www.alphavantage.co/query"

    def __init__(
        self,
        api_key: SecretStr | None,
        *,
        topics: tuple[str, ...] = (),
        client: NewsHttpClient | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        if not isinstance(api_key, SecretStr) or not api_key.get_secret_value().strip():
            raise ValueError("Alpha Vantage API key must be a nonblank SecretStr")
        self._api_key = api_key
        self._topics = self._normalize_topics(topics)
        self._client = client or NewsHttpClient(self.name)
        self._clock = clock

    def __repr__(self) -> str:
        return "AlphaVantageNewsProvider(configured=True)"

    @staticmethod
    def _normalize_topics(values: tuple[str, ...]) -> tuple[str, ...]:
        normalized: list[str] = []
        for value in values:
            if not isinstance(value, str) or not (topic := value.strip().lower()):
                raise ValueError("invalid Alpha Vantage news topic")
            if _TOPIC.fullmatch(topic) is None:
                raise ValueError("invalid Alpha Vantage news topic")
            if topic not in normalized:
                normalized.append(topic)
        return tuple(normalized)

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
        try:
            return self._client.get_json(self.url, params=params)
        except Exception as error:
            failure = self._safe_client_error(error)
        assert failure is not None
        category, retryable, status_code, retry_after = failure
        raise ProviderError(
            "Alpha Vantage News request failed.",
            category=category,
            retryable=retryable,
            status_code=status_code,
            retry_after_seconds=retry_after,
        ) from None

    @staticmethod
    def _ordered_identities(
        universe: tuple[NewsUniverseIdentity, ...],
    ) -> tuple[NewsUniverseIdentity, ...]:
        ordered = sorted(
            universe,
            key=lambda identity: (
                not identity.is_holding,
                not identity.is_top30,
                identity.rank is None,
                identity.rank if identity.rank is not None else 0,
                identity.ticker,
            ),
        )
        result: list[NewsUniverseIdentity] = []
        seen: set[str] = set()
        for identity in ordered:
            if identity.ticker in seen:
                continue
            seen.add(identity.ticker)
            result.append(identity)
        return tuple(result)

    @staticmethod
    def _cursor(value: str | None) -> int:
        if value is None:
            return 0
        match = _CURSOR.fullmatch(value)
        if match is None:
            raise ValueError("invalid Alpha Vantage news cursor")
        return int(match.group(1))

    @staticmethod
    def _budget(value: int | None) -> int:
        cap = DEFAULT_POLICIES["alpha_vantage"].cap
        if value is None:
            return cap
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError("requests_remaining must be a nonnegative integer")
        return min(value, cap)

    @classmethod
    def _batches(cls, request: NewsFetchRequest) -> tuple[tuple[str, ...], ...]:
        priority = tuple(
            identity.ticker
            for identity in cls._ordered_identities(request.universe)
            if identity.is_holding or identity.is_top30
        )
        if not priority:
            return ((),)
        return tuple(priority[index : index + 50] for index in range(0, len(priority), 50))

    @staticmethod
    def _provider_item_id(value: object) -> str | None:
        normalized: str | None = None
        if isinstance(value, str):
            normalized = value.strip()
        elif isinstance(value, int) and not isinstance(value, bool):
            normalized = str(value)
        elif isinstance(value, float) and math.isfinite(value):
            normalized = str(value)
        if (
            not normalized
            or len(normalized) > _MAX_PROVIDER_ID
            or "?" in normalized
            or _SENSITIVE_VALUE.search(normalized) is not None
        ):
            return None
        return normalized

    @staticmethod
    def _timestamp(value: object) -> datetime:
        parsed: datetime | None = None
        if isinstance(value, str) and value.strip():
            try:
                candidate = datetime.strptime(value.strip(), "%Y%m%dT%H%M%S").replace(tzinfo=UTC)
                if candidate.year >= 1970:
                    parsed = candidate
            except (TypeError, ValueError, OverflowError, OSError):
                pass
        if parsed is None:
            raise ValueError("invalid provider timestamp") from None
        return parsed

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
    def _bounded_text(value: object, *, required: bool = False) -> str | None:
        if isinstance(value, str) and (normalized := value.strip()):
            if len(normalized) <= _MAX_VENDOR_TEXT:
                return normalized
        if required:
            raise ValueError("provider text is invalid")
        return None

    @staticmethod
    def _matched_tickers(
        value: object,
        allowed_symbols: set[str],
    ) -> tuple[str, ...]:
        if not isinstance(value, list):
            raise ValueError("ticker_sentiment must be a list")
        matched: list[str] = []
        for raw in value:
            if not isinstance(raw, Mapping):
                continue
            ticker = raw.get("ticker")
            if not isinstance(ticker, str) or not ticker.strip():
                continue
            normalized = ticker.strip().upper().replace(".", "-")
            if normalized in allowed_symbols and normalized not in matched:
                matched.append(normalized)
        return tuple(matched)

    @staticmethod
    def _sentiment_score(value: object) -> float | None:
        if isinstance(value, bool) or value is None:
            return None
        try:
            result = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return result if math.isfinite(result) else None

    def _item(
        self,
        raw: object,
        *,
        allowed_symbols: set[str],
        fetched_at: datetime,
    ) -> ProviderNewsItem:
        if not isinstance(raw, Mapping):
            raise ValueError("news row must be an object")
        title = self._bounded_text(raw.get("title"), required=True)
        assert title is not None
        summary = raw.get("summary")
        if summary is not None and not isinstance(summary, str):
            raise ValueError("summary is invalid")
        excerpt = summary.strip()[:600] if isinstance(summary, str) and summary.strip() else None
        url = self._article_url(raw.get("url"))
        published_at = self._timestamp(raw.get("time_published"))
        provider_id = self._provider_item_id(raw.get("id"))
        if provider_id is None:
            digest_input = f"{url}\n{published_at.isoformat()}".encode()
            provider_id = hashlib.sha256(digest_input).hexdigest()
        entities = self._matched_tickers(raw.get("ticker_sentiment", []), allowed_symbols)
        metadata: dict[str, str | float | list[str]] = {"entities": list(entities)}
        sentiment_label = self._bounded_text(raw.get("overall_sentiment_label"))
        if sentiment_label is not None:
            metadata["overall_sentiment_label"] = sentiment_label
        sentiment_score = self._sentiment_score(raw.get("overall_sentiment_score"))
        if sentiment_score is not None:
            metadata["overall_sentiment_score"] = sentiment_score
        source_domain = self._bounded_text(raw.get("source_domain"))
        if source_domain is not None and _SENSITIVE_VALUE.search(source_domain) is None:
            metadata["source_domain"] = source_domain
        source = self._bounded_text(raw.get("source")) or "Alpha Vantage"
        return ProviderNewsItem(
            provider=self.name,
            provider_item_id=provider_id,
            source_name=source,
            url=url,
            title=title,
            excerpt=excerpt,
            published_at=published_at,
            fetched_at=fetched_at,
            symbols=entities,
            metadata=metadata,
        )

    @staticmethod
    def _root_rows(payload: object) -> tuple[list[object] | None, bool]:
        rows: list[object] | None = None
        rate_limited = False
        failed = False
        try:
            if isinstance(payload, Mapping):
                rate_limited = "Information" in payload or "Note" in payload
                if not rate_limited:
                    feed = payload.get("feed")
                    if isinstance(feed, list):
                        rows = list(feed)
        except Exception:
            failed = True
        if failed:
            raise ProviderError(
                "Alpha Vantage News returned an invalid response.",
                category="schema_changed",
                retryable=False,
            ) from None
        return rows, rate_limited

    def _parse_payload(
        self,
        payload: object,
        *,
        allowed_symbols: set[str],
        fetched_at: datetime,
        seen_ids: set[str],
    ) -> tuple[list[ProviderNewsItem], list[RejectedProviderItem]]:
        rows, rate_limited = self._root_rows(payload)
        if rate_limited:
            raise ProviderError(
                "Alpha Vantage News rate limit reached.",
                category="rate_limited",
                retryable=True,
            )
        if rows is None:
            raise ProviderError(
                "Alpha Vantage News returned an invalid response.",
                category="schema_changed",
                retryable=False,
            )
        items: list[ProviderNewsItem] = []
        rejected: list[RejectedProviderItem] = []
        for raw in rows:
            raw_id: str | None = None
            try:
                if isinstance(raw, Mapping):
                    raw_id = self._provider_item_id(raw.get("id"))
                item = self._item(
                    raw,
                    allowed_symbols=allowed_symbols,
                    fetched_at=fetched_at,
                )
            except Exception:
                safe_fields = {"provider_item_id": raw_id} if raw_id is not None else {}
                rejected.append(
                    RejectedProviderItem(
                        provider=self.name,
                        provider_item_id=raw_id,
                        reason="invalid_provider_item",
                        safe_fields=safe_fields,
                    )
                )
                continue
            assert item.provider_item_id is not None
            if item.provider_item_id in seen_ids:
                continue
            seen_ids.add(item.provider_item_id)
            items.append(item)
        return items, rejected

    def _params(self, request: NewsFetchRequest, symbols: tuple[str, ...]) -> dict[str, object]:
        params: dict[str, object] = {
            "function": "NEWS_SENTIMENT",
            "time_from": request.since.astimezone(UTC).strftime("%Y%m%dT%H%M"),
            "time_to": request.until.astimezone(UTC).strftime("%Y%m%dT%H%M"),
            "limit": 50,
            "apikey": self._api_key.get_secret_value(),
        }
        if symbols:
            params["tickers"] = ",".join(symbols)
        if self._topics:
            params["topics"] = ",".join(self._topics)
        return params

    def fetch(
        self,
        request: NewsFetchRequest,
        *,
        requests_remaining: int | None = None,
    ) -> NewsFetchPage:
        start = self._cursor(request.cursor)
        budget = self._budget(requests_remaining)
        batches = self._batches(request)
        allowed_symbols = {identity.ticker for identity in request.universe}
        fetched_at = self._clock().astimezone(UTC)
        items: list[ProviderNewsItem] = []
        rejected: list[RejectedProviderItem] = []
        seen_ids: set[str] = set()
        calls = 0
        index = start
        while index < len(batches) and calls < budget:
            calls += 1
            failure: ProviderError | None = None
            try:
                payload = self._get_json(self._params(request, batches[index]))
                mapped, quarantined = self._parse_payload(
                    payload,
                    allowed_symbols=allowed_symbols,
                    fetched_at=fetched_at,
                    seen_ids=seen_ids,
                )
            except ProviderError as error:
                failure = error
            if failure is not None:
                raise failure.with_consumed_requests(calls) from None
            items.extend(mapped)
            rejected.extend(quarantined)
            index += 1
        has_more = index < len(batches)
        covered_symbols = tuple(symbol for batch in batches[start:index] for symbol in batch)
        return NewsFetchPage(
            items=tuple(items),
            next_cursor=f"batch:{index}" if has_more else None,
            request_count=calls,
            exhausted=not has_more,
            rejected=tuple(rejected),
            covered_symbols=covered_symbols,
        )

    def fetch_with_budget(
        self, request: NewsFetchRequest, *, requests_remaining: int
    ) -> NewsFetchPage:
        return self.fetch(request, requests_remaining=requests_remaining)

    def probe(self) -> NewsProviderProbe:
        now = self._clock().astimezone(UTC)
        request = NewsFetchRequest(
            since=now - timedelta(days=7),
            until=now,
            universe=(),
            cursor=None,
            limit=1,
            scope="all",
        )
        failure: ProviderError | None = None
        try:
            self.fetch(request, requests_remaining=1)
        except ProviderError as error:
            failure = error
        if failure is None:
            return NewsProviderProbe(
                provider=self.name,
                configured=True,
                state=NewsProviderState.HEALTHY,
                capabilities=self.capabilities,
            )
        if failure.status_code == 401 or failure.category == "authentication":
            state = NewsProviderState.UNAVAILABLE
            message = "Alpha Vantage News authentication failed."
        elif failure.status_code == 403:
            state = NewsProviderState.UNAVAILABLE
            message = "Alpha Vantage News access is unavailable."
        elif (
            failure.status_code == 429
            or (failure.status_code is not None and 500 <= failure.status_code <= 599)
            or failure.retryable
        ):
            state = NewsProviderState.DEGRADED
            message = "Alpha Vantage News is temporarily unavailable."
        else:
            state = NewsProviderState.UNAVAILABLE
            message = "Alpha Vantage News returned an invalid response."
        return NewsProviderProbe(
            provider=self.name,
            configured=True,
            state=state,
            capabilities=self.capabilities,
            message=message,
        )

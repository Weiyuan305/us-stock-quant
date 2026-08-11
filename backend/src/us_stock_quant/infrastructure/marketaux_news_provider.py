from __future__ import annotations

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
_SENSITIVE_VALUE = re.compile(r"key|secret|token|authorization|bearer(?:\s|$)", re.IGNORECASE)
_MAX_PROVIDER_ID = 200
_MAX_VENDOR_TEXT = 200


class MarketauxNewsProvider:
    name = "marketaux"
    capabilities = NEWS_PROVIDER_CAPABILITIES[name]
    url = "https://api.marketaux.com/v1/news/all"

    def __init__(
        self,
        api_key: SecretStr | None,
        *,
        client: NewsHttpClient | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        if not isinstance(api_key, SecretStr) or not api_key.get_secret_value().strip():
            raise ValueError("Marketaux API key must be a nonblank SecretStr")
        self._api_key = api_key
        self._client = client or NewsHttpClient(self.name)
        self._clock = clock

    def __repr__(self) -> str:
        return "MarketauxNewsProvider(configured=True)"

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
            "Marketaux News request failed.",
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
            raise ValueError("invalid Marketaux news cursor")
        return int(match.group(1))

    @staticmethod
    def _budget(value: int | None) -> int:
        cap = DEFAULT_POLICIES["marketaux"].cap
        if value is None:
            return cap
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError("requests_remaining must be a nonnegative integer")
        return min(value, cap)

    @classmethod
    def _batches(cls, request: NewsFetchRequest) -> tuple[tuple[str, ...], ...]:
        symbols = tuple(identity.ticker for identity in cls._ordered_identities(request.universe))
        if not symbols:
            return ((),)
        return tuple(symbols[index : index + 50] for index in range(0, len(symbols), 50))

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
                candidate = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
                if candidate.tzinfo is not None and candidate.utcoffset() is not None:
                    parsed = candidate.astimezone(UTC)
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
    def _matched_entities(
        value: object,
        allowed_symbols: set[str],
    ) -> tuple[str, ...]:
        if not isinstance(value, list):
            raise ValueError("entities must be a list")
        matched: list[str] = []
        for raw in value:
            if not isinstance(raw, Mapping):
                continue
            symbol = raw.get("symbol")
            if not isinstance(symbol, str) or not symbol.strip():
                continue
            normalized = symbol.strip().upper().replace(".", "-")
            if normalized in allowed_symbols and normalized not in matched:
                matched.append(normalized)
        return tuple(matched)

    def _item(
        self,
        raw: object,
        *,
        allowed_symbols: set[str],
        fetched_at: datetime,
    ) -> ProviderNewsItem:
        if not isinstance(raw, Mapping):
            raise ValueError("news row must be an object")
        provider_id = self._provider_item_id(raw.get("uuid"))
        if provider_id is None:
            raise ValueError("news ID is missing")
        title = self._bounded_text(raw.get("title"), required=True)
        assert title is not None
        description = raw.get("description")
        if description is None:
            description = raw.get("snippet")
        if description is not None and not isinstance(description, str):
            raise ValueError("description is invalid")
        excerpt = (
            description.strip()[:600]
            if isinstance(description, str) and description.strip()
            else None
        )
        entities = self._matched_entities(raw.get("entities", []), allowed_symbols)
        metadata: dict[str, str | list[str]] = {"entities": list(entities)}
        source_domain = self._bounded_text(raw.get("source_domain"))
        if source_domain is not None and _SENSITIVE_VALUE.search(source_domain) is None:
            metadata["source_domain"] = source_domain
        source = self._bounded_text(raw.get("source")) or "Marketaux"
        return ProviderNewsItem(
            provider=self.name,
            provider_item_id=provider_id,
            source_name=source,
            url=self._article_url(raw.get("url")),
            title=title,
            excerpt=excerpt,
            published_at=self._timestamp(raw.get("published_at")),
            fetched_at=fetched_at,
            symbols=entities,
            metadata=metadata,
        )

    @staticmethod
    def _root_rows(payload: object) -> list[object]:
        rows: list[object] | None = None
        try:
            if isinstance(payload, Mapping):
                data = payload.get("data")
                if isinstance(data, list):
                    rows = list(data)
        except Exception:
            pass
        if rows is None:
            raise ProviderError(
                "Marketaux News returned an invalid response.",
                category="schema_changed",
                retryable=False,
            ) from None
        return rows

    def _parse_payload(
        self,
        payload: object,
        *,
        allowed_symbols: set[str],
        fetched_at: datetime,
        seen_ids: set[str],
    ) -> tuple[list[ProviderNewsItem], list[RejectedProviderItem]]:
        items: list[ProviderNewsItem] = []
        rejected: list[RejectedProviderItem] = []
        for raw in self._root_rows(payload):
            raw_id: str | None = None
            try:
                if isinstance(raw, Mapping):
                    raw_id = self._provider_item_id(raw.get("uuid"))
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
            "api_token": self._api_key.get_secret_value(),
            "published_after": request.since.astimezone(UTC).strftime("%Y-%m-%dT%H:%M"),
            "published_before": request.until.astimezone(UTC).strftime("%Y-%m-%dT%H:%M"),
            "language": "en",
            "limit": 3,
        }
        if symbols:
            params["symbols"] = ",".join(symbols)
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
            message = "Marketaux News authentication failed."
        elif failure.status_code == 403:
            state = NewsProviderState.UNAVAILABLE
            message = "Marketaux News access is unavailable."
        elif (
            failure.status_code == 429
            or (failure.status_code is not None and 500 <= failure.status_code <= 599)
            or failure.retryable
        ):
            state = NewsProviderState.DEGRADED
            message = "Marketaux News is temporarily unavailable."
        else:
            state = NewsProviderState.UNAVAILABLE
            message = "Marketaux News returned an invalid response."
        return NewsProviderProbe(
            provider=self.name,
            configured=True,
            state=state,
            capabilities=self.capabilities,
            message=message,
        )

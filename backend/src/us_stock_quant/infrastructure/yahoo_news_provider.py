from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from urllib.parse import unquote, urlsplit, urlunsplit

import yfinance as yf

from us_stock_quant.domain.news import (
    NewsFetchPage,
    NewsFetchRequest,
    NewsProviderProbe,
    NewsProviderState,
    NewsUniverseIdentity,
    ProviderNewsItem,
    RejectedProviderItem,
)
from us_stock_quant.infrastructure.news_provider_base import NEWS_PROVIDER_CAPABILITIES
from us_stock_quant.infrastructure.provider_errors import ProviderError

_CURSOR = re.compile(r"group:(0|[1-9][0-9]{0,8})")
_TICKER = re.compile(r"[A-Z][A-Z0-9.-]{0,15}")
_SENSITIVE_VALUE = re.compile(r"key|secret|token|authorization|bearer(?:\s|$)", re.IGNORECASE)
_MAX_PROVIDER_ID = 200
_MAX_VENDOR_TEXT = 200
_MAX_ROWS_PER_TICKER = 10
_CURRENT_KEYS = {"title", "canonicalUrl", "pubDate", "finance"}
_LEGACY_KEYS = {
    "uuid",
    "title",
    "publisher",
    "link",
    "providerPublishTime",
    "relatedTickers",
}


class YahooNewsProvider:
    name = "yahoo"
    capabilities = NEWS_PROVIDER_CAPABILITIES[name]

    def __init__(
        self,
        *,
        ticker_factory: Callable[[str], object] = yf.Ticker,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._ticker_factory = ticker_factory
        self._clock = clock

    def __repr__(self) -> str:
        return "YahooNewsProvider(configured=True)"

    @staticmethod
    def _cursor(value: str | None) -> int:
        if value is None:
            return 0
        match = _CURSOR.fullmatch(value)
        if match is None:
            raise ValueError("invalid Yahoo news cursor")
        return int(match.group(1))

    @staticmethod
    def _symbols(universe: tuple[NewsUniverseIdentity, ...]) -> tuple[str, ...]:
        result: list[str] = []
        for identity in universe:
            if identity.ticker not in result:
                result.append(identity.ticker)
        return tuple(result)

    @classmethod
    def _selection(cls, request: NewsFetchRequest) -> tuple[tuple[str, ...], str | None, bool]:
        group_number = cls._cursor(request.cursor)
        symbols = cls._symbols(request.universe)
        if not symbols:
            return (), None, True
        groups = tuple(symbols[index : index + 10] for index in range(0, len(symbols), 10))
        selected = groups[group_number % len(groups)]
        if len(groups) == 1:
            return selected, None, True
        next_group = group_number + 1 if group_number < 999_999_999 else 0
        return selected, f"group:{next_group}", False

    @staticmethod
    def _provider_item_id(value: object) -> str | None:
        normalized: str | None = None
        if isinstance(value, str):
            normalized = value.strip()
        elif isinstance(value, int) and not isinstance(value, bool):
            normalized = str(value)
        if (
            not normalized
            or len(normalized) > _MAX_PROVIDER_ID
            or "?" in normalized
            or _SENSITIVE_VALUE.search(normalized)
        ):
            return None
        return normalized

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
    def _iso_timestamp(value: object) -> datetime:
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
    def _unix_timestamp(value: object) -> datetime:
        parsed: datetime | None = None
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            try:
                candidate = float(value)
                if math.isfinite(candidate):
                    parsed = datetime.fromtimestamp(candidate, UTC)
            except (TypeError, ValueError, OverflowError, OSError):
                pass
        if parsed is None:
            raise ValueError("invalid provider timestamp") from None
        return parsed

    @staticmethod
    def _tickers(value: object, queried: str) -> tuple[str, ...]:
        if not isinstance(value, list):
            raise ValueError("related tickers must be a list")
        result = [queried]
        for raw in value[:100]:
            if not isinstance(raw, str):
                continue
            ticker = raw.strip().upper().replace(".", "-")
            if _TICKER.fullmatch(ticker) is not None and ticker not in result:
                result.append(ticker)
        return tuple(result)

    def _current_item(
        self, raw: Mapping[str, object], content: object, *, queried: str, fetched_at: datetime
    ) -> ProviderNewsItem:
        if not isinstance(content, Mapping):
            raise ValueError("content must be an object")
        title = self._bounded_text(content.get("title"), required=True)
        assert title is not None
        summary = content.get("summary")
        if summary is None:
            summary = content.get("description")
        if summary is not None and not isinstance(summary, str):
            raise ValueError("summary is invalid")
        excerpt = summary.strip()[:600] if isinstance(summary, str) and summary.strip() else None
        canonical = content.get("canonicalUrl")
        if not isinstance(canonical, Mapping):
            raise ValueError("canonical URL is invalid")
        url = self._article_url(canonical.get("url"))
        published_at = self._iso_timestamp(content.get("pubDate"))
        provider_id = self._provider_item_id(raw.get("id"))
        if provider_id is None:
            provider_id = self._provider_item_id(content.get("id"))
        if provider_id is None:
            provider_id = hashlib.sha256(f"{url}\n{published_at.isoformat()}".encode()).hexdigest()
        provider = content.get("provider")
        source = None
        if isinstance(provider, Mapping):
            source = self._bounded_text(provider.get("displayName"))
        finance = content.get("finance")
        if not isinstance(finance, Mapping):
            raise ValueError("finance tickers are invalid")
        symbols = self._tickers(finance.get("stockTickers", []), queried)
        content_type = self._bounded_text(content.get("contentType"))
        metadata = {"content_type": content_type} if content_type is not None else {}
        return ProviderNewsItem(
            provider=self.name,
            provider_item_id=provider_id,
            source_name=source or "Yahoo Finance",
            url=url,
            title=title,
            excerpt=excerpt,
            published_at=published_at,
            fetched_at=fetched_at,
            symbols=symbols,
            is_official=False,
            metadata=metadata,
        )

    def _legacy_item(
        self, raw: Mapping[str, object], *, queried: str, fetched_at: datetime
    ) -> ProviderNewsItem:
        provider_id = self._provider_item_id(raw.get("uuid"))
        if provider_id is None:
            raise ValueError("legacy ID is invalid")
        title = self._bounded_text(raw.get("title"), required=True)
        assert title is not None
        source = self._bounded_text(raw.get("publisher")) or "Yahoo Finance"
        content_type = self._bounded_text(raw.get("type"))
        metadata = {"content_type": content_type} if content_type is not None else {}
        return ProviderNewsItem(
            provider=self.name,
            provider_item_id=provider_id,
            source_name=source,
            url=self._article_url(raw.get("link")),
            title=title,
            excerpt=None,
            published_at=self._unix_timestamp(raw.get("providerPublishTime")),
            fetched_at=fetched_at,
            symbols=self._tickers(raw.get("relatedTickers", []), queried),
            is_official=False,
            metadata=metadata,
        )

    def _item(self, raw: object, *, queried: str, fetched_at: datetime) -> ProviderNewsItem:
        if not isinstance(raw, Mapping):
            raise ValueError("news row must be an object")
        try:
            has_content = "content" in raw
        except Exception as error:
            raise ValueError("news row is invalid") from error
        if has_content:
            return self._current_item(
                raw, raw.get("content"), queried=queried, fetched_at=fetched_at
            )
        return self._legacy_item(raw, queried=queried, fetched_at=fetched_at)

    @staticmethod
    def _root_rows(payload: object) -> list[object]:
        rows: list[object] | None = None
        invalid = False
        try:
            if isinstance(payload, list):
                rows = []
                iterator = iter(payload)
                for _ in range(_MAX_ROWS_PER_TICKER + 1):
                    try:
                        rows.append(next(iterator))
                    except StopIteration:
                        break
                if len(rows) > _MAX_ROWS_PER_TICKER:
                    invalid = True
        except Exception:
            invalid = True
        if rows is None or invalid:
            raise ProviderError(
                "Yahoo News returned an invalid response.",
                category="schema_changed",
                retryable=False,
            ) from None
        return rows

    @staticmethod
    def _recognizable(raw: object) -> bool:
        if not isinstance(raw, Mapping):
            return False
        try:
            content = raw.get("content")
            if isinstance(content, Mapping):
                return all(key in content for key in _CURRENT_KEYS)
            return all(key in raw for key in _LEGACY_KEYS)
        except Exception:
            return False

    def _get_news(self, symbol: str) -> object:
        failure: tuple[str, bool, int | None, float | None] | None = None
        try:
            ticker = self._ticker_factory(symbol)
            method = ticker.get_news
            return method(count=10, tab="news")
        except Exception as error:
            if isinstance(error, ProviderError):
                failure = (
                    error.category,
                    error.retryable,
                    error.status_code,
                    error.retry_after_seconds,
                )
            else:
                failure = ("unavailable", True, None, None)
        assert failure is not None
        category, retryable, status_code, retry_after = failure
        raise ProviderError(
            "Yahoo News request failed.",
            category=category,
            retryable=retryable,
            status_code=status_code,
            retry_after_seconds=retry_after,
        ) from None

    def fetch(self, request: NewsFetchRequest) -> NewsFetchPage:
        selected, next_cursor, exhausted = self._selection(request)
        fetched_at = self._clock().astimezone(UTC)
        items: list[ProviderNewsItem] = []
        rejected: list[RejectedProviderItem] = []
        seen_ids: set[str] = set()
        for symbol in selected:
            rows = self._root_rows(self._get_news(symbol))
            recognized = tuple(self._recognizable(raw) for raw in rows)
            if rows and not any(recognized):
                raise ProviderError(
                    "Yahoo News returned an invalid response.",
                    category="schema_changed",
                    retryable=False,
                ) from None
            for raw, is_recognizable in zip(rows, recognized, strict=True):
                raw_id: str | None = None
                try:
                    if not is_recognizable:
                        raise ValueError("unknown Yahoo news row")
                    if isinstance(raw, Mapping):
                        raw_id = self._provider_item_id(raw.get("id")) or self._provider_item_id(
                            raw.get("uuid")
                        )
                    item = self._item(raw, queried=symbol, fetched_at=fetched_at)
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
                if not request.since <= item.published_at <= request.until:
                    continue
                if item.provider_item_id in seen_ids:
                    continue
                seen_ids.add(item.provider_item_id)
                items.append(item)
        return NewsFetchPage(
            tuple(items),
            next_cursor,
            len(selected),
            exhausted,
            tuple(rejected),
            selected,
        )

    def probe(self) -> NewsProviderProbe:
        now = self._clock().astimezone(UTC)
        request = NewsFetchRequest(
            since=now - timedelta(days=1),
            until=now,
            universe=(NewsUniverseIdentity("AAPL", "Apple"),),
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
            message = "Yahoo News access is unavailable."
        elif (
            failure.status_code == 429
            or failure.retryable
            or (failure.status_code is not None and 500 <= failure.status_code <= 599)
        ):
            state = NewsProviderState.DEGRADED
            message = "Yahoo News is temporarily unavailable."
        else:
            state = NewsProviderState.UNAVAILABLE
            message = "Yahoo News returned an invalid response."
        return NewsProviderProbe(self.name, True, state, self.capabilities, message)

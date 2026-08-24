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
    NEWS_PROVIDER_CAPABILITIES,
    NewsHttpClient,
)
from us_stock_quant.infrastructure.provider_errors import ProviderError

_CURSOR = re.compile(r"group:(\d+)")
_SENSITIVE_ID = re.compile(r"key|secret|token|authorization|bearer(?:\s|$)", re.IGNORECASE)
_MAX_PROVIDER_ID = 200
_MAX_VENDOR_TEXT = 200


class FinnhubNewsProvider:
    name = "finnhub"
    capabilities = NEWS_PROVIDER_CAPABILITIES[name]
    url = "https://finnhub.io/api/v1/company-news"

    def __init__(
        self,
        api_key: SecretStr | None,
        *,
        client: NewsHttpClient | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        if not isinstance(api_key, SecretStr) or not api_key.get_secret_value().strip():
            raise ValueError("Finnhub API key must be a nonblank SecretStr")
        self._api_key = api_key
        self._client = client or NewsHttpClient(self.name)
        self._clock = clock

    def __repr__(self) -> str:
        return "FinnhubNewsProvider(configured=True)"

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
            "Finnhub News request failed.",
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
    def _group_number(request: NewsFetchRequest) -> int:
        value = request.cursor
        if value is None and _CURSOR.fullmatch(request.scope):
            value = request.scope
        if value is None:
            return 0
        match = _CURSOR.fullmatch(value)
        if match is None:
            raise ValueError("invalid Finnhub news cursor")
        return int(match.group(1))

    @classmethod
    def _selection(
        cls,
        request: NewsFetchRequest,
    ) -> tuple[tuple[NewsUniverseIdentity, ...], str | None, bool]:
        group_number = cls._group_number(request)
        ordered = cls._ordered_identities(request.universe)
        priorities = tuple(
            identity for identity in ordered if identity.is_holding or identity.is_top30
        )
        pinned = priorities[:10]
        pinned_tickers = {identity.ticker for identity in pinned}
        rotating = tuple(identity for identity in ordered if identity.ticker not in pinned_tickers)
        if not rotating:
            return pinned, None, True
        width = 20 - len(pinned)
        group_count = math.ceil(len(rotating) / width)
        start = (group_number % group_count) * width
        selected = (*pinned, *rotating[start : start + width])
        return selected, f"group:{group_number + 1}", False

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
            or _SENSITIVE_ID.search(normalized) is not None
        ):
            return None
        return normalized

    @staticmethod
    def _timestamp(value: object) -> datetime:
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
            or (
                parsed.hostname is not None
                and parsed.hostname.casefold() in {"finnhub.io", "www.finnhub.io"}
                and parsed.path.casefold().startswith("/api/")
            )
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

    def _item(
        self,
        raw: object,
        *,
        symbol: str,
        fetched_at: datetime,
    ) -> ProviderNewsItem:
        if not isinstance(raw, Mapping):
            raise ValueError("news row must be an object")
        provider_id = self._provider_item_id(raw.get("id"))
        if provider_id is None:
            raise ValueError("news ID is missing")
        title = self._bounded_text(raw.get("headline"), required=True)
        assert title is not None
        summary = raw.get("summary")
        if summary is not None and not isinstance(summary, str):
            raise ValueError("summary is invalid")
        excerpt = summary.strip()[:600] if isinstance(summary, str) and summary.strip() else None
        category = self._bounded_text(raw.get("category"), required=True)
        assert category is not None
        related = self._bounded_text(raw.get("related"))
        metadata: dict[str, str] = {"category": category}
        if related is not None:
            metadata["related"] = related
        source = self._bounded_text(raw.get("source")) or "Finnhub"
        return ProviderNewsItem(
            provider=self.name,
            provider_item_id=provider_id,
            source_name=source,
            url=self._article_url(raw.get("url")),
            title=title,
            excerpt=excerpt,
            published_at=self._timestamp(raw.get("datetime")),
            fetched_at=fetched_at,
            symbols=(symbol,),
            metadata=metadata,
        )

    @staticmethod
    def _root_rows(payload: object) -> list[object]:
        rows: list[object] | None = None
        if isinstance(payload, list):
            try:
                rows = list(payload)
            except Exception:
                pass
        if rows is None:
            raise ProviderError(
                "Finnhub News returned an invalid response.",
                category="schema_changed",
                retryable=False,
            ) from None
        return rows

    def _page(
        self,
        payloads: tuple[tuple[str, object], ...],
        *,
        fetched_at: datetime,
        next_cursor: str | None,
        exhausted: bool,
    ) -> NewsFetchPage:
        items: list[ProviderNewsItem] = []
        rejected: list[RejectedProviderItem] = []
        seen_ids: set[str] = set()
        for symbol, payload in payloads:
            for raw in self._root_rows(payload):
                raw_id: str | None = None
                try:
                    if isinstance(raw, Mapping):
                        raw_id = self._provider_item_id(raw.get("id"))
                    item = self._item(raw, symbol=symbol, fetched_at=fetched_at)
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
        return NewsFetchPage(
            items=tuple(items),
            next_cursor=next_cursor,
            request_count=len(payloads),
            exhausted=exhausted,
            rejected=tuple(rejected),
            covered_symbols=tuple(symbol for symbol, _payload in payloads),
        )

    def _params(self, request: NewsFetchRequest, symbol: str) -> dict[str, object]:
        return {
            "symbol": symbol,
            "from": request.since.astimezone(UTC).date().isoformat(),
            "to": request.until.astimezone(UTC).date().isoformat(),
            "token": self._api_key.get_secret_value(),
        }

    def fetch(self, request: NewsFetchRequest) -> NewsFetchPage:
        selected, next_cursor, exhausted = self._selection(request)
        fetched_at = self._clock().astimezone(UTC)
        payloads = tuple(
            (identity.ticker, self._get_json(self._params(request, identity.ticker)))
            for identity in selected
        )
        return self._page(
            payloads,
            fetched_at=fetched_at,
            next_cursor=next_cursor,
            exhausted=exhausted,
        )

    def probe(self) -> NewsProviderProbe:
        now = self._clock().astimezone(UTC)
        request = NewsFetchRequest(
            since=now - timedelta(days=7),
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
            return NewsProviderProbe(
                provider=self.name,
                configured=True,
                state=NewsProviderState.HEALTHY,
                capabilities=self.capabilities,
            )
        if failure.status_code == 401 or failure.category == "authentication":
            state = NewsProviderState.UNAVAILABLE
            message = "Finnhub News authentication failed."
        elif failure.status_code == 403:
            state = NewsProviderState.UNAVAILABLE
            message = "Finnhub News access is unavailable."
        elif (
            failure.status_code == 429
            or (failure.status_code is not None and 500 <= failure.status_code <= 599)
            or failure.retryable
        ):
            state = NewsProviderState.DEGRADED
            message = "Finnhub News is temporarily unavailable."
        else:
            state = NewsProviderState.UNAVAILABLE
            message = "Finnhub News returned an invalid response."
        return NewsProviderProbe(
            provider=self.name,
            configured=True,
            state=state,
            capabilities=self.capabilities,
            message=message,
        )

from __future__ import annotations

import asyncio
import inspect
import json
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import websockets
from pydantic import SecretStr
from websockets.exceptions import WebSocketException

from us_stock_quant.domain.news import (
    NewsFetchPage,
    NewsFetchRequest,
    NewsProviderProbe,
    NewsProviderState,
    ProviderNewsItem,
    RejectedProviderItem,
)
from us_stock_quant.infrastructure.news_provider_base import (
    NEWS_PROVIDER_CAPABILITIES,
    NewsHttpClient,
)
from us_stock_quant.infrastructure.provider_errors import ProviderError

_SENSITIVE_ID = re.compile(r"key|secret|token|authorization", re.IGNORECASE)
_MAX_STREAM_FRAME_BYTES = 1024 * 1024
_RECONNECT_DELAYS = (1, 2, 4, 8, 16, 30, 60)
_MAX_BACKFILL_PAGES = 20


class AlpacaNewsProvider:
    name = "alpaca"
    capabilities = NEWS_PROVIDER_CAPABILITIES[name]
    rest_url = "https://data.alpaca.markets/v1beta1/news"
    stream_url = "wss://stream.data.alpaca.markets/v1beta1/news"

    def __init__(
        self,
        api_key: SecretStr | None,
        secret_key: SecretStr | None,
        *,
        client: NewsHttpClient | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        websocket_factory: Callable[[str], Any] = websockets.connect,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        to_thread: Callable[..., Awaitable[Any]] = asyncio.to_thread,
    ) -> None:
        self._api_key = api_key
        self._secret_key = secret_key
        self._configured = self._has_value(api_key) and self._has_value(secret_key)
        self._client = client or NewsHttpClient(self.name)
        self._clock = clock
        self._websocket_factory = websocket_factory
        self._sleep = sleep
        self._to_thread = to_thread

    @staticmethod
    def _has_value(value: SecretStr | None) -> bool:
        return value is not None and bool(value.get_secret_value().strip())

    def __repr__(self) -> str:
        return f"AlpacaNewsProvider(configured={self._configured})"

    def _configuration_error(self) -> ProviderError:
        return ProviderError(
            "Alpaca News credentials are not configured.",
            category="authentication",
            retryable=False,
        )

    def _headers(self) -> dict[str, str]:
        if not self._configured or self._api_key is None or self._secret_key is None:
            raise self._configuration_error()
        return {
            "APCA-API-KEY-ID": self._api_key.get_secret_value(),
            "APCA-API-SECRET-KEY": self._secret_key.get_secret_value(),
            "Accept": "application/json",
        }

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
            return self._client.get_json(self.rest_url, params=params, headers=self._headers())
        except Exception as error:
            failure = self._safe_client_error(error)
        assert failure is not None
        category, retryable, status_code, retry_after = failure
        raise ProviderError(
            "Alpaca News request failed.",
            category=category,
            retryable=retryable,
            status_code=status_code,
            retry_after_seconds=retry_after,
        ) from None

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
        if not isinstance(value, str) or not value.strip():
            raise ValueError("article URL is missing")
        parsed = urlsplit(value.strip())
        if (
            parsed.scheme.lower() not in {"http", "https"}
            or not parsed.netloc
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise ValueError("article URL is invalid")
        return urlunsplit((parsed.scheme.lower(), parsed.netloc, parsed.path, "", ""))

    @staticmethod
    def _provider_item_id(value: object) -> str | None:
        if isinstance(value, bool) or value is None:
            return None
        if (
            isinstance(value, (str, int))
            and (normalized := str(value).strip())
            and len(normalized) <= 200
            and "?" not in normalized
            and _SENSITIVE_ID.search(normalized) is None
        ):
            return normalized
        return None

    @staticmethod
    def _symbols(value: object) -> tuple[str, ...]:
        if not isinstance(value, list):
            raise ValueError("symbols must be a list")
        symbols: list[str] = []
        for raw in value:
            if not isinstance(raw, str) or not raw.strip():
                raise ValueError("symbol is invalid")
            symbol = raw.strip().upper().replace(".", "-")
            if symbol not in symbols:
                symbols.append(symbol)
        return tuple(symbols)

    @staticmethod
    def _images_count(value: object) -> int:
        if value is None:
            return 0
        if isinstance(value, list):
            return len(value)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError("images is invalid")
        return value

    def _item(self, raw: object, fetched_at: datetime) -> ProviderNewsItem:
        if not isinstance(raw, Mapping):
            raise ValueError("news row must be an object")
        provider_item_id = self._provider_item_id(raw.get("id"))
        if provider_item_id is None:
            raise ValueError("news ID is missing")
        title = raw.get("headline")
        if not isinstance(title, str) or not title.strip():
            raise ValueError("headline is missing")
        summary = raw.get("summary")
        if summary is not None and not isinstance(summary, str):
            raise ValueError("summary is invalid")
        excerpt = summary.strip()[:600] if isinstance(summary, str) and summary.strip() else None
        source = raw.get("source")
        source_name = source.strip() if isinstance(source, str) and source.strip() else "Alpaca"
        author = raw.get("author")
        if author is not None and not isinstance(author, str):
            raise ValueError("author is invalid")
        metadata: dict[str, str | int] = {"images": self._images_count(raw.get("images"))}
        if isinstance(author, str) and author.strip():
            metadata["author"] = author.strip()
        return ProviderNewsItem(
            provider=self.name,
            provider_item_id=provider_item_id,
            source_name=source_name,
            url=self._article_url(raw.get("url")),
            title=title.strip(),
            excerpt=excerpt,
            published_at=self._timestamp(raw.get("created_at")),
            fetched_at=fetched_at,
            symbols=self._symbols(raw.get("symbols", [])),
            metadata=metadata,
        )

    def _page(self, payload: object, fetched_at: datetime) -> NewsFetchPage:
        if not isinstance(payload, Mapping) or not isinstance(payload.get("news"), list):
            raise ProviderError(
                "Alpaca News returned an invalid response.",
                category="schema_changed",
                retryable=False,
            )
        next_cursor = payload.get("next_page_token")
        if next_cursor is not None and (
            not isinstance(next_cursor, str) or not next_cursor.strip()
        ):
            raise ProviderError(
                "Alpaca News returned an invalid response.",
                category="schema_changed",
                retryable=False,
            )
        items: list[ProviderNewsItem] = []
        rejected: list[RejectedProviderItem] = []
        for raw in payload["news"]:
            try:
                items.append(self._item(raw, fetched_at))
            except (TypeError, ValueError):
                raw_id = self._provider_item_id(raw.get("id")) if isinstance(raw, Mapping) else None
                safe_fields = {"provider_item_id": raw_id} if raw_id is not None else {}
                rejected.append(
                    RejectedProviderItem(
                        provider=self.name,
                        provider_item_id=raw_id,
                        reason="invalid_provider_item",
                        safe_fields=safe_fields,
                    )
                )
        normalized_cursor = next_cursor.strip() if isinstance(next_cursor, str) else None
        return NewsFetchPage(
            items=tuple(items),
            next_cursor=normalized_cursor,
            request_count=1,
            exhausted=normalized_cursor is None,
            rejected=tuple(rejected),
        )

    def fetch(self, request: NewsFetchRequest) -> NewsFetchPage:
        if not self._configured:
            raise self._configuration_error()
        params: dict[str, object] = {
            "start": request.since.isoformat(),
            "end": request.until.isoformat(),
            "limit": min(request.limit, 50),
            "sort": "asc",
        }
        symbols = tuple(dict.fromkeys(identity.ticker for identity in request.universe))
        if symbols:
            params["symbols"] = ",".join(symbols)
        if request.cursor is not None:
            params["page_token"] = request.cursor
        fetched_at = self._clock().astimezone(UTC)
        page = self._page(self._get_json(params), fetched_at)
        return NewsFetchPage(
            items=page.items,
            next_cursor=page.next_cursor,
            request_count=page.request_count,
            exhausted=page.exhausted,
            rejected=page.rejected,
            covered_symbols=symbols,
        )

    @staticmethod
    def _stream_cursor(value: str | None, now: datetime) -> datetime:
        if value is None:
            return now - timedelta(minutes=15)
        parsed: datetime | None = None
        if isinstance(value, str) and value.strip() and len(value) <= 64:
            try:
                candidate = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
                if candidate.tzinfo is not None and candidate.utcoffset() is not None:
                    parsed = candidate.astimezone(UTC)
            except (TypeError, ValueError, OverflowError, OSError):
                pass
        if parsed is None:
            raise ProviderError(
                "Alpaca News stream cursor is invalid.",
                category="invalid_response",
                retryable=False,
            ) from None
        return parsed

    async def _backfill(
        self,
        start: datetime,
        until: datetime,
    ) -> AsyncIterator[ProviderNewsItem]:
        page_token: str | None = None
        seen_tokens: set[str] = set()
        seen_items: set[str] = set()
        for _page_number in range(_MAX_BACKFILL_PAGES):
            params: dict[str, object] = {
                "start": start.isoformat(),
                "end": until.isoformat(),
                "limit": 50,
                "sort": "asc",
            }
            if page_token is not None:
                params["page_token"] = page_token
            payload = await self._to_thread(self._get_json, params)
            page = self._page(payload, self._clock().astimezone(UTC))
            for item in page.items:
                item_id = item.provider_item_id
                if item_id is not None and item_id not in seen_items:
                    seen_items.add(item_id)
                    yield item
            if page.exhausted:
                return
            next_token = page.next_cursor
            if next_token is None or next_token == page_token or next_token in seen_tokens:
                raise ProviderError(
                    "Alpaca News backfill pagination is invalid.",
                    category="schema_changed",
                    retryable=False,
                )
            seen_tokens.add(next_token)
            page_token = next_token
        raise ProviderError(
            "Alpaca News backfill page limit exceeded.",
            category="invalid_response",
            retryable=False,
        )

    @staticmethod
    def _stream_messages(frame: object) -> list[Mapping[str, object]]:
        if isinstance(frame, str):
            try:
                frame_size = len(frame.encode("utf-8"))
            except UnicodeEncodeError:
                raise ProviderError(
                    "Alpaca News stream frame is invalid.",
                    category="schema_changed",
                    retryable=False,
                ) from None
            if frame_size > _MAX_STREAM_FRAME_BYTES:
                raise ProviderError(
                    "Alpaca News stream frame is invalid.",
                    category="schema_changed",
                    retryable=False,
                )
        elif isinstance(frame, bytes):
            if len(frame) > _MAX_STREAM_FRAME_BYTES:
                raise ProviderError(
                    "Alpaca News stream frame is invalid.",
                    category="schema_changed",
                    retryable=False,
                )
        else:
            raise ProviderError(
                "Alpaca News stream frame is invalid.",
                category="schema_changed",
                retryable=False,
            )
        try:
            decoded = json.loads(frame)
        except (json.JSONDecodeError, UnicodeDecodeError, TypeError):
            raise ProviderError(
                "Alpaca News stream frame is invalid.",
                category="schema_changed",
                retryable=False,
            ) from None
        if isinstance(decoded, Mapping):
            return [decoded]
        if isinstance(decoded, list) and all(isinstance(item, Mapping) for item in decoded):
            return decoded
        raise ProviderError(
            "Alpaca News stream frame is invalid.",
            category="schema_changed",
            retryable=False,
        )

    @staticmethod
    def _raise_stream_error(messages: list[Mapping[str, object]]) -> None:
        for message in messages:
            if message.get("T") != "error":
                continue
            code = message.get("code")
            if isinstance(code, bool) or not isinstance(code, int) or not 100 <= code <= 599:
                raise ProviderError(
                    "Alpaca News stream error response is invalid.",
                    category="schema_changed",
                    retryable=False,
                )
            if code in {401, 403}:
                category, retryable = "authentication", False
            elif code in {402, 406}:
                category, retryable = "license", False
            elif code == 429:
                category, retryable = "rate_limited", True
            elif 500 <= code <= 599:
                category, retryable = "unavailable", True
            else:
                category, retryable = "invalid_response", False
            raise ProviderError(
                "Alpaca News stream access failed.",
                category=category,
                retryable=retryable,
                status_code=code,
            )

    async def _connect(self) -> Any:
        connection = self._websocket_factory(self.stream_url)
        return await connection if inspect.isawaitable(connection) else connection

    async def _authenticate(self, socket: Any) -> None:
        connected = self._stream_messages(await socket.recv())
        self._raise_stream_error(connected)
        if not any(
            message.get("T") == "success" and message.get("msg") == "connected"
            for message in connected
        ):
            raise ProviderError(
                "Alpaca News stream handshake failed.",
                category="schema_changed",
                retryable=False,
            )
        headers = self._headers()
        await socket.send(
            json.dumps(
                {
                    "action": "auth",
                    "key": headers["APCA-API-KEY-ID"],
                    "secret": headers["APCA-API-SECRET-KEY"],
                }
            )
        )
        authenticated = self._stream_messages(await socket.recv())
        self._raise_stream_error(authenticated)
        if not any(
            message.get("T") == "success" and message.get("msg") == "authenticated"
            for message in authenticated
        ):
            raise ProviderError(
                "Alpaca News stream authentication response is invalid.",
                category="schema_changed",
                retryable=False,
            )
        await socket.send(json.dumps({"action": "subscribe", "news": ["*"]}))

    async def stream(self, *, cursor: str | None) -> AsyncIterator[ProviderNewsItem]:
        now = self._clock().astimezone(UTC)
        last_committed = self._stream_cursor(cursor, now)
        retry_index = 0
        while True:
            socket: Any | None = None
            try:
                backfill_until = self._clock().astimezone(UTC)
                async for item in self._backfill(last_committed, backfill_until):
                    yield item
                    last_committed = max(last_committed, item.published_at)

                socket = await self._connect()
                await self._authenticate(socket)
                while True:
                    messages = self._stream_messages(await socket.recv())
                    self._raise_stream_error(messages)
                    for message in messages:
                        if message.get("T") != "n":
                            continue
                        try:
                            item = self._item(message, self._clock().astimezone(UTC))
                        except (TypeError, ValueError):
                            continue
                        yield item
                        last_committed = max(last_committed, item.published_at)
                        retry_index = 0
            except asyncio.CancelledError:
                raise
            except ProviderError as error:
                if not error.retryable:
                    raise
            except (WebSocketException, TimeoutError, OSError, EOFError):
                pass
            finally:
                if socket is not None:
                    try:
                        closed = socket.close()
                        if inspect.isawaitable(closed):
                            await closed
                    except asyncio.CancelledError:
                        raise
                    except (WebSocketException, TimeoutError, OSError, EOFError):
                        pass
            delay = _RECONNECT_DELAYS[min(retry_index, len(_RECONNECT_DELAYS) - 1)]
            retry_index += 1
            await self._sleep(delay)

    def probe(self) -> NewsProviderProbe:
        if not self._configured:
            return NewsProviderProbe(
                provider=self.name,
                configured=False,
                state=NewsProviderState.UNCONFIGURED,
                capabilities=self.capabilities,
            )
        now = self._clock().astimezone(UTC)
        params: dict[str, object] = {
            "start": (now - timedelta(days=7)).isoformat(),
            "end": now.isoformat(),
            "limit": 1,
            "sort": "asc",
        }
        failure: ProviderError | None = None
        try:
            self._page(self._get_json(params), now)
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
            message = "Alpaca News authentication failed."
        elif failure.status_code == 403:
            state = NewsProviderState.UNAVAILABLE
            message = "Alpaca credentials do not include News access."
        elif (
            failure.status_code == 429
            or (failure.status_code is not None and 500 <= failure.status_code <= 599)
            or failure.retryable
        ):
            state = NewsProviderState.DEGRADED
            message = "Alpaca News is temporarily unavailable."
        else:
            state = NewsProviderState.UNAVAILABLE
            message = "Alpaca News returned an invalid response."
        return NewsProviderProbe(
            provider=self.name,
            configured=True,
            state=state,
            capabilities=self.capabilities,
            message=message,
        )

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from traceback import format_exception

import pytest
from pydantic import SecretStr
from websockets.exceptions import WebSocketException

from us_stock_quant.domain.news import (
    NewsFetchRequest,
    NewsProviderState,
    NewsUniverseIdentity,
)
from us_stock_quant.infrastructure.alpaca_news_provider import AlpacaNewsProvider
from us_stock_quant.infrastructure.news_provider_base import NEWS_PROVIDER_CAPABILITIES
from us_stock_quant.infrastructure.provider_errors import ProviderError

FIXTURES = Path(__file__).parents[1] / "fixtures" / "news"
NOW = datetime(2026, 8, 8, 12, tzinfo=UTC)


def _fixture(name: str) -> object:
    return json.loads((FIXTURES / name).read_text())


def _request(*, cursor: str | None = None, limit: int = 75) -> NewsFetchRequest:
    return NewsFetchRequest(
        since=datetime(2026, 8, 1, tzinfo=UTC),
        until=datetime(2026, 8, 8, tzinfo=UTC),
        universe=(
            NewsUniverseIdentity("aapl", "Apple", cik="320193"),
            NewsUniverseIdentity("MSFT", "Microsoft", cik="789019"),
            NewsUniverseIdentity("AAPL", "Apple duplicate", cik="320193"),
        ),
        cursor=cursor,
        limit=limit,
        scope="top30",
    )


class _JsonClient:
    def __init__(self, *results: object) -> None:
        self.results = list(results)
        self.calls: list[tuple[str, Mapping[str, object], Mapping[str, str]]] = []
        self.closed = False

    def get_json(
        self,
        url: str,
        *,
        params: Mapping[str, object] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> object:
        self.calls.append((url, dict(params or {}), dict(headers or {})))
        result = self.results.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result

    def close(self) -> None:
        self.closed = True


class _BlockingJsonClient(_JsonClient):
    def __init__(self) -> None:
        super().__init__({"news": [], "next_page_token": None})
        self.started = threading.Event()
        self.release = threading.Event()

    def get_json(
        self,
        url: str,
        *,
        params: Mapping[str, object] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> object:
        self.started.set()
        self.release.wait(timeout=2)
        return super().get_json(url, params=params, headers=headers)


class _Socket:
    def __init__(self, *messages: object) -> None:
        self.messages = list(messages)
        self.sent: list[dict[str, object]] = []
        self.closed = False

    async def recv(self) -> object:
        if not self.messages:
            raise OSError("socket disconnected with private upstream detail")
        value = self.messages.pop(0)
        if isinstance(value, BaseException):
            raise value
        return value

    async def send(self, payload: str) -> None:
        self.sent.append(json.loads(payload))

    async def close(self) -> None:
        self.closed = True


class _BlockingSocket(_Socket):
    def __init__(self) -> None:
        super().__init__(
            json.dumps({"T": "success", "msg": "connected"}),
            json.dumps({"T": "success", "msg": "authenticated"}),
        )
        self.waiting = asyncio.Event()

    async def recv(self) -> object:
        if self.messages:
            return await super().recv()
        self.waiting.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


class _CloseErrorBlockingSocket(_BlockingSocket):
    async def close(self) -> None:
        self.closed = True
        raise OSError("close failed with private transport detail")


class _WebSocketFactory:
    def __init__(self, *results: object) -> None:
        self.results = list(results)
        self.calls: list[str] = []

    def __call__(self, url: str) -> object:
        self.calls.append(url)
        if not self.results:
            raise OSError("socket unavailable with private upstream detail")
        result = self.results.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result


def _credentials() -> tuple[SecretStr, SecretStr]:
    return SecretStr("test-key-value"), SecretStr("test-secret-value")


def _raw_news(
    item_id: str,
    *,
    created_at: str = "2026-08-08T11:59:00Z",
    ticker: str = "AAPL",
) -> dict[str, object]:
    return {
        "T": "n",
        "id": item_id,
        "headline": f"Headline {item_id}",
        "summary": "Safe summary.",
        "source": "Reuters",
        "author": "Reporter",
        "url": f"https://news.example/{item_id}",
        "created_at": created_at,
        "symbols": [ticker],
        "images": [],
    }


def _connected_socket(*messages: object) -> _Socket:
    return _Socket(
        json.dumps({"T": "success", "msg": "connected"}),
        json.dumps({"T": "success", "msg": "authenticated"}),
        *messages,
    )


def test_alpaca_maps_entitlement_pagination_and_quarantine() -> None:
    client = _JsonClient(_fixture("alpaca_page.json"))
    key, secret = _credentials()
    provider = AlpacaNewsProvider(key, secret, client=client, clock=lambda: NOW)

    page = provider.fetch(_request(cursor="previous-page"))

    assert provider.name == "alpaca"
    assert provider.capabilities == NEWS_PROVIDER_CAPABILITIES["alpaca"]
    assert provider.stream_url == "wss://stream.data.alpaca.markets/v1beta1/news"
    assert page.request_count == 1
    assert page.covered_symbols == ("AAPL", "MSFT")
    assert page.next_cursor == "next-page-token"
    assert page.exhausted is False
    assert len(page.items) == 1
    item = page.items[0]
    assert item.provider_item_id == "39012894"
    assert item.symbols == ("AAPL", "MSFT")
    assert dict(item.metadata) == {"author": "Reuters", "images": 0}
    assert "content" not in item.metadata
    assert item.excerpt == "Two technology companies announced a new cloud partnership."
    assert [(entry.provider_item_id, dict(entry.safe_fields)) for entry in page.rejected] == [
        ("39012895", {"provider_item_id": "39012895"})
    ]
    url, params, headers = client.calls[0]
    assert url == "https://data.alpaca.markets/v1beta1/news"
    assert params == {
        "start": "2026-08-01T00:00:00+00:00",
        "end": "2026-08-08T00:00:00+00:00",
        "symbols": "AAPL,MSFT",
        "limit": 50,
        "sort": "asc",
        "page_token": "previous-page",
    }
    assert headers == {
        "APCA-API-KEY-ID": key.get_secret_value(),
        "APCA-API-SECRET-KEY": secret.get_secret_value(),
        "Accept": "application/json",
    }
    assert client.closed is False


def test_alpaca_caps_summary_and_discards_body_and_image_values() -> None:
    payload = _fixture("alpaca_page.json")
    assert isinstance(payload, dict)
    row = payload["news"][0]
    row["summary"] = "x" * 700
    row["content"] = "article body must not be retained"
    row["images"] = [
        {"url": "https://images.example.test/private-image", "size": "large"},
        "not-even-a-mapping",
    ]
    row["source"] = "   "
    payload["news"] = [row]
    payload["next_page_token"] = None
    key, secret = _credentials()

    page = AlpacaNewsProvider(key, secret, client=_JsonClient(payload), clock=lambda: NOW).fetch(
        _request(limit=2)
    )

    item = page.items[0]
    assert item.excerpt == "x" * 600
    assert item.source_name == "Alpaca"
    assert dict(item.metadata) == {"author": "Reuters", "images": 2}
    assert "content" not in repr(item)
    assert "private-image" not in repr(item)
    assert page.next_cursor is None
    assert page.exhausted is True


@pytest.mark.parametrize("root", [[], {}, {"news": {}}, {"news": [], "next_page_token": 7}])
def test_alpaca_rejects_malformed_page_schema(root: object) -> None:
    key, secret = _credentials()
    provider = AlpacaNewsProvider(key, secret, client=_JsonClient(root), clock=lambda: NOW)

    with pytest.raises(ProviderError) as captured:
        provider.fetch(_request())

    assert captured.value.category == "schema_changed"
    assert captured.value.retryable is False


def test_alpaca_missing_configuration_is_zero_call_and_safe() -> None:
    client = _JsonClient({"news": []})
    provider = AlpacaNewsProvider(None, SecretStr(""), client=client, clock=lambda: NOW)

    assert repr(provider) == "AlpacaNewsProvider(configured=False)"
    probe = provider.probe()
    assert probe.configured is False
    assert probe.state is NewsProviderState.UNCONFIGURED
    assert probe.capabilities == NEWS_PROVIDER_CAPABILITIES["alpaca"]
    with pytest.raises(ProviderError) as captured:
        provider.fetch(_request())
    assert captured.value.category == "authentication"
    assert captured.value.retryable is False
    assert client.calls == []


@pytest.mark.parametrize(
    ("status", "expected_state", "message"),
    [
        (401, NewsProviderState.UNAVAILABLE, "Alpaca News authentication failed."),
        (
            403,
            NewsProviderState.UNAVAILABLE,
            "Alpaca credentials do not include News access.",
        ),
        (429, NewsProviderState.DEGRADED, "Alpaca News is temporarily unavailable."),
        (503, NewsProviderState.DEGRADED, "Alpaca News is temporarily unavailable."),
        (400, NewsProviderState.UNAVAILABLE, "Alpaca News returned an invalid response."),
    ],
)
def test_alpaca_probe_maps_safe_states(
    status: int,
    expected_state: NewsProviderState,
    message: str,
) -> None:
    failure = ProviderError(
        "fixed client failure",
        category="invalid_response",
        retryable=status in {429, 503},
        status_code=status,
    )
    client = _JsonClient(failure)
    key, secret = _credentials()

    probe = AlpacaNewsProvider(key, secret, client=client, clock=lambda: NOW).probe()

    assert probe.configured is True
    assert probe.state is expected_state
    assert probe.message == message
    _, params, _ = client.calls[0]
    assert params == {
        "start": "2026-08-01T12:00:00+00:00",
        "end": "2026-08-08T12:00:00+00:00",
        "limit": 1,
        "sort": "asc",
    }


@pytest.mark.parametrize("payload", [{"news": []}, {"news": [], "next_page_token": None}])
def test_alpaca_valid_empty_probe_is_healthy(payload: object) -> None:
    key, secret = _credentials()

    probe = AlpacaNewsProvider(key, secret, client=_JsonClient(payload), clock=lambda: NOW).probe()

    assert probe.state is NewsProviderState.HEALTHY
    assert probe.message is None


def test_alpaca_repr_and_errors_never_render_credentials_or_raw_client_details() -> None:
    key, secret = _credentials()
    failure = ProviderError(
        "authorization: bearer private upstream detail",
        category="unavailable",
        retryable=True,
    )
    provider = AlpacaNewsProvider(key, secret, client=_JsonClient(failure), clock=lambda: NOW)

    with pytest.raises(ProviderError) as captured:
        provider.fetch(_request())

    rendered = "".join(
        (
            repr(provider),
            str(captured.value),
            repr(captured.value),
            "".join(format_exception(captured.value)),
        )
    )
    assert repr(provider) == "AlpacaNewsProvider(configured=True)"
    assert captured.value.category == "unavailable"
    assert captured.value.retryable is True
    assert captured.value.__cause__ is None
    assert captured.value.__context__ is None
    for forbidden in (
        key.get_secret_value(),
        secret.get_secret_value(),
        "private upstream detail",
    ):
        assert forbidden not in rendered


def test_alpaca_quarantine_omits_sensitive_or_query_bearing_vendor_ids() -> None:
    payload = _fixture("alpaca_page.json")
    assert isinstance(payload, dict)
    row = payload["news"][1]
    row["id"] = "https://vendor.example/item?token=private-value"
    payload["news"] = [row]
    key, secret = _credentials()

    page = AlpacaNewsProvider(key, secret, client=_JsonClient(payload), clock=lambda: NOW).fetch(
        _request()
    )

    assert page.rejected[0].provider_item_id is None
    assert dict(page.rejected[0].safe_fields) == {}
    assert "private-value" not in repr(page.rejected)


def test_alpaca_probe_treats_5xx_as_degraded_even_if_client_marks_nonretryable() -> None:
    key, secret = _credentials()
    failure = ProviderError(
        "fixed failure",
        category="invalid_response",
        retryable=False,
        status_code=500,
    )

    probe = AlpacaNewsProvider(key, secret, client=_JsonClient(failure), clock=lambda: NOW).probe()

    assert probe.state is NewsProviderState.DEGRADED
    assert probe.message == "Alpaca News is temporarily unavailable."


def test_alpaca_extreme_offset_timestamp_is_quarantined_without_aborting_siblings() -> None:
    raw_timestamp = "0001-01-01T00:00:00+14:00"
    payload = _fixture("alpaca_page.json")
    assert isinstance(payload, dict)
    bad_row = payload["news"][1]
    bad_row["created_at"] = raw_timestamp
    bad_row["url"] = "https://example.test/articles/extreme-timestamp"
    payload["news"] = [payload["news"][0], bad_row]
    key, secret = _credentials()

    page = AlpacaNewsProvider(key, secret, client=_JsonClient(payload), clock=lambda: NOW).fetch(
        _request()
    )

    assert [item.provider_item_id for item in page.items] == ["39012894"]
    assert [item.provider_item_id for item in page.rejected] == ["39012895"]
    assert raw_timestamp not in repr(page)


def test_alpaca_timestamp_failure_is_fixed_and_chain_free() -> None:
    raw_timestamp = "0001-01-01T00:00:00+14:00"

    with pytest.raises(ValueError, match="^invalid provider timestamp$") as captured:
        AlpacaNewsProvider._timestamp(raw_timestamp)

    rendered = "".join(
        (
            str(captured.value),
            repr(captured.value),
            "".join(format_exception(captured.value)),
        )
    )
    assert captured.value.__cause__ is None
    assert captured.value.__context__ is None
    assert raw_timestamp not in rendered


def test_alpaca_rejects_article_urls_with_percent_encoded_userinfo() -> None:
    user_marker = "user-marker"
    password_marker = "password-marker"
    payload = _fixture("alpaca_page.json")
    assert isinstance(payload, dict)
    row = payload["news"][0]
    row["url"] = (
        f"https://{user_marker}%40example.test:{password_marker}%2Fvalue@news.example.test/item"
    )
    payload["news"] = [row]
    key, secret = _credentials()

    page = AlpacaNewsProvider(key, secret, client=_JsonClient(payload), clock=lambda: NOW).fetch(
        _request()
    )

    assert page.items == ()
    assert [entry.provider_item_id for entry in page.rejected] == ["39012894"]
    rendered = repr(page)
    for forbidden in (user_marker, password_marker):
        assert forbidden not in rendered


def test_alpaca_article_userinfo_failure_is_fixed_and_chain_free() -> None:
    raw_url = "https://user-marker:password-marker@news.example.test/item"

    with pytest.raises(ValueError, match="^article URL is invalid$") as captured:
        AlpacaNewsProvider._article_url(raw_url)

    rendered = "".join(
        (
            str(captured.value),
            repr(captured.value),
            "".join(format_exception(captured.value)),
        )
    )
    assert captured.value.__cause__ is None
    assert captured.value.__context__ is None
    assert "user-marker" not in rendered
    assert "password-marker" not in rendered


@pytest.mark.asyncio
async def test_alpaca_stream_backfills_then_authenticates_and_subscribes() -> None:
    rest = _JsonClient({"news": [_raw_news("rest-missed")], "next_page_token": None})
    socket = _connected_socket(
        json.dumps(
            [
                {"T": "subscription", "news": ["*"]},
                _raw_news("socket-1"),
            ]
        )
    )
    factory = _WebSocketFactory(socket)
    key, secret = _credentials()
    provider = AlpacaNewsProvider(
        key,
        secret,
        client=rest,
        websocket_factory=factory,
        clock=lambda: NOW,
    )
    stream = provider.stream(cursor="2026-08-08T11:45:00+00:00")

    first = await anext(stream)
    second = await anext(stream)
    await stream.aclose()

    assert [first.provider_item_id, second.provider_item_id] == ["rest-missed", "socket-1"]
    assert factory.calls == [provider.stream_url]
    assert socket.sent == [
        {
            "action": "auth",
            "key": key.get_secret_value(),
            "secret": secret.get_secret_value(),
        },
        {"action": "subscribe", "news": ["*"]},
    ]
    assert socket.closed is True
    assert rest.calls[0][1] == {
        "start": "2026-08-08T11:45:00+00:00",
        "end": "2026-08-08T12:00:00+00:00",
        "limit": 50,
        "sort": "asc",
    }


@pytest.mark.asyncio
async def test_alpaca_stream_none_cursor_uses_bounded_startup_lookback() -> None:
    rest = _JsonClient({"news": [], "next_page_token": None})
    socket = _connected_socket(json.dumps(_raw_news("socket-1")))
    key, secret = _credentials()
    provider = AlpacaNewsProvider(
        key,
        secret,
        client=rest,
        websocket_factory=_WebSocketFactory(socket),
        clock=lambda: NOW,
    )
    stream = provider.stream(cursor=None)

    assert (await anext(stream)).provider_item_id == "socket-1"
    await stream.aclose()

    assert rest.calls[0][1]["start"] == "2026-08-08T11:45:00+00:00"


@pytest.mark.asyncio
async def test_alpaca_stream_rejects_naive_or_invalid_cursor_without_network() -> None:
    rest = _JsonClient({"news": []})
    factory = _WebSocketFactory()
    key, secret = _credentials()
    provider = AlpacaNewsProvider(
        key,
        secret,
        client=rest,
        websocket_factory=factory,
        clock=lambda: NOW,
    )

    for cursor in ("2026-08-08T11:45:00", "not-a-timestamp"):
        with pytest.raises(
            ProviderError, match=r"^Alpaca News stream cursor is invalid\.$"
        ) as error:
            await anext(provider.stream(cursor=cursor))
        assert error.value.category == "invalid_response"
        assert error.value.retryable is False

    assert rest.calls == []
    assert factory.calls == []


@pytest.mark.asyncio
async def test_alpaca_stream_rest_pagination_deduplicates_and_rejects_cycles() -> None:
    duplicate = _raw_news("duplicate")
    rest = _JsonClient(
        {"news": [duplicate, duplicate], "next_page_token": "page-2"},
        {"news": [], "next_page_token": "page-2"},
    )
    key, secret = _credentials()
    provider = AlpacaNewsProvider(
        key,
        secret,
        client=rest,
        websocket_factory=_WebSocketFactory(),
        clock=lambda: NOW,
    )
    stream = provider.stream(cursor="2026-08-08T11:45:00Z")

    assert (await anext(stream)).provider_item_id == "duplicate"
    with pytest.raises(
        ProviderError, match=r"^Alpaca News backfill pagination is invalid\.$"
    ) as error:
        await anext(stream)

    assert error.value.category == "schema_changed"
    assert error.value.retryable is False
    assert [call[1].get("page_token") for call in rest.calls] == [None, "page-2"]


@pytest.mark.asyncio
async def test_alpaca_stream_rest_backfill_is_capped_at_twenty_pages() -> None:
    pages = [{"news": [], "next_page_token": f"page-{index + 1}"} for index in range(20)]
    key, secret = _credentials()
    rest = _JsonClient(*pages)
    provider = AlpacaNewsProvider(
        key,
        secret,
        client=rest,
        websocket_factory=_WebSocketFactory(),
        clock=lambda: NOW,
    )

    with pytest.raises(
        ProviderError, match=r"^Alpaca News backfill page limit exceeded\.$"
    ) as error:
        await anext(provider.stream(cursor="2026-08-08T11:45:00Z"))

    assert error.value.category == "invalid_response"
    assert error.value.retryable is False
    assert len(rest.calls) == 20


@pytest.mark.asyncio
async def test_alpaca_stream_cursor_advances_only_after_yield_acknowledgement() -> None:
    rest = _JsonClient(
        {"news": [], "next_page_token": None},
        {"news": [], "next_page_token": None},
    )
    first_socket = _connected_socket(
        json.dumps(_raw_news("socket-1", created_at="2026-08-08T11:58:00Z")),
        OSError("disconnect with private body"),
    )
    second_socket = _connected_socket(
        json.dumps(_raw_news("socket-2", created_at="2026-08-08T11:57:00Z"))
    )
    delays: list[float] = []

    async def sleep(delay: float) -> None:
        delays.append(delay)

    key, secret = _credentials()
    provider = AlpacaNewsProvider(
        key,
        secret,
        client=rest,
        websocket_factory=_WebSocketFactory(first_socket, second_socket),
        clock=lambda: NOW,
        sleep=sleep,
    )
    stream = provider.stream(cursor="2026-08-08T11:45:00Z")

    assert (await anext(stream)).provider_item_id == "socket-1"
    assert (await anext(stream)).provider_item_id == "socket-2"
    await stream.aclose()

    assert delays == [1]
    assert rest.calls[1][1]["start"] == "2026-08-08T11:58:00+00:00"


@pytest.mark.asyncio
async def test_alpaca_stream_retry_backoff_caps_at_sixty_seconds() -> None:
    delays: list[float] = []

    async def sleep(delay: float) -> None:
        delays.append(delay)
        if len(delays) == 8:
            raise ProviderError("test stop", category="invalid_response", retryable=False)

    key, secret = _credentials()
    rest = _JsonClient(*({"news": [], "next_page_token": None} for _ in range(8)))
    provider = AlpacaNewsProvider(
        key,
        secret,
        client=rest,
        websocket_factory=_WebSocketFactory(*(OSError("private disconnect") for _ in range(8))),
        clock=lambda: NOW,
        sleep=sleep,
    )

    with pytest.raises(ProviderError, match="^test stop$"):
        await anext(provider.stream(cursor="2026-08-08T11:45:00Z"))

    assert delays == [1, 2, 4, 8, 16, 30, 60, 60]


@pytest.mark.asyncio
async def test_alpaca_stream_websocket_library_failure_is_retried_without_raw_detail() -> None:
    marker = "private-handshake-detail"
    delays: list[float] = []

    async def sleep(delay: float) -> None:
        delays.append(delay)
        raise ProviderError("fixed test stop", category="invalid_response", retryable=False)

    key, secret = _credentials()
    provider = AlpacaNewsProvider(
        key,
        secret,
        client=_JsonClient({"news": [], "next_page_token": None}),
        websocket_factory=_WebSocketFactory(WebSocketException(marker)),
        clock=lambda: NOW,
        sleep=sleep,
    )

    with pytest.raises(ProviderError, match="^fixed test stop$") as captured:
        await anext(provider.stream(cursor="2026-08-08T11:45:00Z"))

    assert delays == [1]
    assert marker not in str(captured.value)


@pytest.mark.asyncio
async def test_alpaca_stream_accumulated_backoff_resets_only_after_acknowledged_news() -> None:
    delays: list[float] = []

    async def sleep(delay: float) -> None:
        delays.append(delay)

    first_news = _connected_socket(
        json.dumps(_raw_news("socket-after-retries")),
        OSError("disconnect after acknowledged item"),
    )
    second_news = _connected_socket(json.dumps(_raw_news("socket-after-reset")))
    rest = _JsonClient(*({"news": [], "next_page_token": None} for _ in range(4)))
    key, secret = _credentials()
    provider = AlpacaNewsProvider(
        key,
        secret,
        client=rest,
        websocket_factory=_WebSocketFactory(
            OSError("first disconnect"),
            OSError("second disconnect"),
            first_news,
            second_news,
        ),
        clock=lambda: NOW,
        sleep=sleep,
    )
    stream = provider.stream(cursor="2026-08-08T11:45:00Z")

    assert (await anext(stream)).provider_item_id == "socket-after-retries"
    assert delays == [1, 2]
    assert (await anext(stream)).provider_item_id == "socket-after-reset"
    await stream.aclose()

    assert delays == [1, 2, 1]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [429, 500, 503, 599])
async def test_alpaca_stream_retryable_control_errors_reconnect(
    status: int,
) -> None:
    delays: list[float] = []

    async def sleep(delay: float) -> None:
        delays.append(delay)

    failed = _Socket(
        json.dumps({"T": "success", "msg": "connected"}),
        json.dumps({"T": "error", "code": status, "msg": "private upstream error"}),
    )
    recovered = _connected_socket(json.dumps(_raw_news(f"recovered-{status}")))
    rest = _JsonClient(
        {"news": [], "next_page_token": None},
        {"news": [], "next_page_token": None},
    )
    key, secret = _credentials()
    provider = AlpacaNewsProvider(
        key,
        secret,
        client=rest,
        websocket_factory=_WebSocketFactory(failed, recovered),
        clock=lambda: NOW,
        sleep=sleep,
    )
    stream = provider.stream(cursor="2026-08-08T11:45:00Z")

    item = await anext(stream)
    await stream.aclose()

    assert item.provider_item_id == f"recovered-{status}"
    assert delays == [1]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "category"),
    [
        (401, "authentication"),
        (403, "authentication"),
        (402, "license"),
        (406, "license"),
        (400, "invalid_response"),
    ],
)
async def test_alpaca_stream_fixed_control_error_classification(
    status: int,
    category: str,
) -> None:
    socket = _Socket(
        json.dumps({"T": "success", "msg": "connected"}),
        json.dumps({"T": "error", "code": status, "msg": "private upstream error"}),
    )
    key, secret = _credentials()
    provider = AlpacaNewsProvider(
        key,
        secret,
        client=_JsonClient({"news": [], "next_page_token": None}),
        websocket_factory=_WebSocketFactory(socket),
        clock=lambda: NOW,
    )

    with pytest.raises(ProviderError) as captured:
        await anext(provider.stream(cursor="2026-08-08T11:45:00Z"))

    assert captured.value.category == category
    assert captured.value.retryable is False
    assert captured.value.status_code == status
    assert "private upstream error" not in str(captured.value)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "messages",
    [
        (json.dumps({"T": "success", "msg": 1}),),
        (
            json.dumps({"T": "success", "msg": "connected"}),
            json.dumps({"T": "success", "msg": ["authenticated"]}),
        ),
    ],
)
async def test_alpaca_stream_rejects_malformed_control_frames_as_schema(
    messages: tuple[str, ...],
) -> None:
    key, secret = _credentials()
    provider = AlpacaNewsProvider(
        key,
        secret,
        client=_JsonClient({"news": [], "next_page_token": None}),
        websocket_factory=_WebSocketFactory(_Socket(*messages)),
        clock=lambda: NOW,
    )

    with pytest.raises(ProviderError) as captured:
        await anext(provider.stream(cursor="2026-08-08T11:45:00Z"))

    assert captured.value.category == "schema_changed"
    assert captured.value.retryable is False


@pytest.mark.asyncio
async def test_alpaca_rest_backfill_never_blocks_event_loop_and_is_cancellable() -> None:
    client = _BlockingJsonClient()
    key, secret = _credentials()
    provider = AlpacaNewsProvider(
        key,
        secret,
        client=client,
        websocket_factory=_WebSocketFactory(),
        clock=lambda: NOW,
    )
    stream = provider.stream(cursor="2026-08-08T11:45:00Z")
    request = asyncio.create_task(anext(stream))
    watchdog = threading.Timer(1, client.release.set)
    watchdog.start()
    started_at = asyncio.get_running_loop().time()
    try:
        while not client.started.is_set():
            await asyncio.sleep(0)
        assert asyncio.get_running_loop().time() - started_at < 0.5

        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(request, timeout=0.5)
    finally:
        client.release.set()
        watchdog.cancel()
        await stream.aclose()


@pytest.mark.asyncio
async def test_alpaca_stream_frame_schema_errors_are_fixed_and_safe() -> None:
    secret_marker = "raw-private-message"
    oversized = "x" * (1024 * 1024 + 1)
    key, secret = _credentials()

    for frame in ("not-json-" + secret_marker, "\ud800", oversized):
        rest = _JsonClient({"news": [], "next_page_token": None})
        socket = _connected_socket(frame)
        provider = AlpacaNewsProvider(
            key,
            secret,
            client=rest,
            websocket_factory=_WebSocketFactory(socket),
            clock=lambda: NOW,
        )
        with pytest.raises(ProviderError) as captured:
            await anext(provider.stream(cursor="2026-08-08T11:45:00Z"))
        rendered = "".join((str(captured.value), repr(captured.value)))
        assert captured.value.category == "schema_changed"
        assert captured.value.retryable is False
        assert secret_marker not in rendered
        assert key.get_secret_value() not in rendered
        assert secret.get_secret_value() not in rendered


@pytest.mark.asyncio
async def test_alpaca_stream_authentication_error_is_fixed_and_credential_safe() -> None:
    marker = "private-license-detail"
    socket = _Socket(
        json.dumps({"T": "success", "msg": "connected"}),
        json.dumps({"T": "error", "code": 403, "msg": marker}),
    )
    key, secret = _credentials()
    provider = AlpacaNewsProvider(
        key,
        secret,
        client=_JsonClient({"news": [], "next_page_token": None}),
        websocket_factory=_WebSocketFactory(socket),
        clock=lambda: NOW,
    )

    with pytest.raises(ProviderError) as captured:
        await anext(provider.stream(cursor="2026-08-08T11:45:00Z"))

    assert captured.value.category == "authentication"
    assert captured.value.retryable is False
    rendered = "".join((str(captured.value), repr(captured.value)))
    assert marker not in rendered
    assert key.get_secret_value() not in rendered
    assert secret.get_secret_value() not in rendered
    assert socket.closed is True


@pytest.mark.asyncio
async def test_alpaca_stream_contains_malformed_news_rows_without_raw_payload() -> None:
    marker = "private-malformed-headline"
    malformed = _raw_news("bad")
    malformed["headline"] = marker
    malformed["created_at"] = "invalid"
    socket = _connected_socket(json.dumps([malformed, _raw_news("good")]))
    key, secret = _credentials()
    provider = AlpacaNewsProvider(
        key,
        secret,
        client=_JsonClient({"news": [], "next_page_token": None}),
        websocket_factory=_WebSocketFactory(socket),
        clock=lambda: NOW,
    )
    stream = provider.stream(cursor="2026-08-08T11:45:00Z")

    item = await anext(stream)
    await stream.aclose()

    assert item.provider_item_id == "good"
    assert marker not in repr(item)


@pytest.mark.asyncio
async def test_alpaca_stream_cancellation_closes_open_socket() -> None:
    socket = _BlockingSocket()
    key, secret = _credentials()
    provider = AlpacaNewsProvider(
        key,
        secret,
        client=_JsonClient({"news": [], "next_page_token": None}),
        websocket_factory=_WebSocketFactory(socket),
        clock=lambda: NOW,
    )
    stream = provider.stream(cursor="2026-08-08T11:45:00Z")
    task = asyncio.create_task(anext(stream))
    await asyncio.wait_for(socket.waiting.wait(), timeout=1)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await stream.aclose()

    assert socket.closed is True


@pytest.mark.asyncio
async def test_alpaca_stream_close_transport_error_does_not_mask_cancellation() -> None:
    socket = _CloseErrorBlockingSocket()
    key, secret = _credentials()
    provider = AlpacaNewsProvider(
        key,
        secret,
        client=_JsonClient({"news": [], "next_page_token": None}),
        websocket_factory=_WebSocketFactory(socket),
        clock=lambda: NOW,
    )
    stream = provider.stream(cursor="2026-08-08T11:45:00Z")
    task = asyncio.create_task(anext(stream))
    await asyncio.wait_for(socket.waiting.wait(), timeout=1)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await stream.aclose()

    assert socket.closed is True


@pytest.mark.asyncio
async def test_alpaca_stream_untrusted_error_code_is_fixed_schema_error() -> None:
    socket = _Socket(
        json.dumps({"T": "success", "msg": "connected"}),
        json.dumps({"T": "error", "code": [], "msg": "private raw error"}),
    )
    key, secret = _credentials()
    provider = AlpacaNewsProvider(
        key,
        secret,
        client=_JsonClient({"news": [], "next_page_token": None}),
        websocket_factory=_WebSocketFactory(socket),
        clock=lambda: NOW,
    )

    with pytest.raises(ProviderError) as captured:
        await anext(provider.stream(cursor="2026-08-08T11:45:00Z"))

    assert captured.value.category == "schema_changed"
    assert captured.value.retryable is False
    assert "private raw error" not in str(captured.value)

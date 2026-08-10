from __future__ import annotations

from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from traceback import format_exception

import httpx
import pytest

from us_stock_quant.domain.news import (
    NewsFetchPage,
    NewsFetchRequest,
    NewsProviderCapabilities,
    NewsProviderProbe,
    NewsProviderState,
)
from us_stock_quant.infrastructure.news_provider_base import (
    DEFAULT_POLICIES,
    NEWS_PROVIDER_CAPABILITIES,
    PROVIDER_DISPLAY_ORDER,
    NewsHttpClient,
    NewsProviderRegistry,
    NewsTextResponse,
    ProviderBudgetPolicy,
    parse_retry_after,
    sanitize_provider_error,
)
from us_stock_quant.infrastructure.provider_errors import ProviderError


class _ChunkedStream(httpx.SyncByteStream):
    def __init__(self, chunks: tuple[bytes, ...]) -> None:
        self._chunks = chunks

    def __iter__(self):  # type: ignore[no-untyped-def]
        yield from self._chunks


class _Provider:
    def __init__(
        self,
        name: str,
        *,
        capabilities: NewsProviderCapabilities | None = None,
        probe_capabilities: NewsProviderCapabilities | None = None,
    ) -> None:
        self.name = name
        self.capabilities = capabilities or NEWS_PROVIDER_CAPABILITIES[name]
        self._probe_capabilities = probe_capabilities or self.capabilities
        self.probe_calls = 0

    def probe(self) -> NewsProviderProbe:
        self.probe_calls += 1
        return NewsProviderProbe(
            provider=self.name,
            configured=True,
            state=NewsProviderState.HEALTHY,
            capabilities=self._probe_capabilities,
        )

    def fetch(self, request: NewsFetchRequest) -> NewsFetchPage:
        del request
        return NewsFetchPage((), None, 0, True)


def _client(handler) -> httpx.Client:  # type: ignore[no-untyped-def]
    return httpx.Client(transport=httpx.MockTransport(handler))


def _assert_safe_provider_error(
    error: BaseException,
    *,
    category: str,
    retryable: bool,
) -> None:
    rendered = "".join((str(error), repr(error), "".join(format_exception(error))))
    assert isinstance(error, ProviderError)
    assert str(error) in {
        "news provider request failed",
        "news provider returned an invalid response",
    }
    assert error.category == category
    assert error.retryable is retryable
    assert error.__cause__ is None
    assert error.__context__ is None
    for forbidden in ("secret", "hidden", "api_key", "private.example", "maximum recursion"):
        assert forbidden not in rendered


def test_safe_error_removes_query_tokens_and_response_bodies() -> None:
    error = sanitize_provider_error(
        "https://api.test/news?api_token=hidden",
        status_code=429,
        body="secret body",
    )

    assert error == {"category": "rate_limited", "status_code": 429, "retryable": True}
    assert "hidden" not in repr(error)
    assert "secret body" not in repr(error)


@pytest.mark.parametrize(
    ("status_code", "category", "retryable"),
    [
        (401, "authentication", False),
        (403, "unavailable", False),
        (429, "rate_limited", True),
        (500, "unavailable", True),
        (503, "unavailable", True),
        (400, "invalid_response", False),
        (600, "invalid_response", False),
    ],
)
def test_safe_error_classifies_only_safe_scalars(
    status_code: int,
    category: str,
    retryable: bool,
) -> None:
    assert sanitize_provider_error(
        "https://user:password@example.test/path?token=secret",
        status_code=status_code,
        body="authorization: Bearer secret",
    ) == {
        "category": category,
        "status_code": status_code,
        "retryable": retryable,
    }


def test_safe_error_classifies_transport_failures_without_exception_details() -> None:
    assert sanitize_provider_error("https://private.example/path") == {
        "category": "unavailable",
        "retryable": True,
    }


def test_parse_retry_after_accepts_seconds_and_http_dates_with_bounds() -> None:
    now = datetime(2026, 8, 8, 12, 0, tzinfo=UTC)

    assert parse_retry_after("12", now=now) == 12.0
    assert parse_retry_after("12.5", now=now) == 12.5
    assert parse_retry_after(format_datetime(now + timedelta(seconds=30)), now=now) == 30.0
    assert parse_retry_after(format_datetime(now - timedelta(seconds=30)), now=now) == 0.0
    assert parse_retry_after("999999", now=now) == 86_400.0


@pytest.mark.parametrize("value", [None, "", "not-a-date", "-1", "nan", "inf", "-inf"])
def test_parse_retry_after_rejects_malformed_negative_and_nonfinite_values(
    value: str | None,
) -> None:
    assert parse_retry_after(value) is None


def test_budget_rejects_manual_refresh_after_daily_cap() -> None:
    policy = ProviderBudgetPolicy.daily("marketaux", cap=64)

    assert policy.allow(used=63, requested=1).allowed is True
    assert policy.allow(used=63, requested=1).remaining == 0
    assert policy.allow(used=64, requested=1).reason == "daily_budget_exhausted"
    assert policy.allow(used=64, requested=1).remaining == 0


def test_budget_supports_exact_windows_and_default_caps() -> None:
    assert ProviderBudgetPolicy.per_run("demo", cap=2).window == "per_run"
    assert ProviderBudgetPolicy.per_second("demo", cap=8).allow(7).allowed is True
    assert ProviderBudgetPolicy.per_second("demo", cap=8).allow(8).reason == (
        "per_second_budget_exhausted"
    )
    assert [(name, policy.window, policy.cap) for name, policy in DEFAULT_POLICIES.items()] == [
        ("alpaca", "per_run", 20),
        ("sec", "per_second", 8),
        ("finnhub", "per_run", 20),
        ("marketaux", "daily", 64),
        ("alpha_vantage", "daily", 8),
        ("gdelt", "per_run", 4),
        ("yahoo", "per_run", 10),
        ("federal_reserve", "per_run", 12),
        ("openfda", "per_run", 4),
    ]


@pytest.mark.parametrize(
    ("used", "requested"),
    [(-1, 1), (True, 1), (1.5, 1), (0, 0), (0, -1), (0, False), (0, 1.5)],
)
def test_budget_rejects_invalid_usage_inputs(used: object, requested: object) -> None:
    policy = ProviderBudgetPolicy.per_run("demo", cap=2)

    with pytest.raises(ValueError):
        policy.allow(used=used, requested=requested)


@pytest.mark.parametrize("cap", [0, -1, True, 1.5])
def test_budget_rejects_invalid_caps(cap: object) -> None:
    with pytest.raises(ValueError):
        ProviderBudgetPolicy.daily("demo", cap=cap)  # type: ignore[arg-type]


def test_http_client_accepts_json_suffix_and_default_feed_text_types() -> None:
    responses = iter(
        (
            httpx.Response(
                200,
                content=b'{"ok": true}',
                headers={"content-type": "application/problem+json; charset=utf-8"},
            ),
            httpx.Response(
                200,
                content=b"<rss />",
                headers={"content-type": "application/rss+xml"},
            ),
        )
    )

    def handler(request: httpx.Request) -> httpx.Response:
        response = next(responses)
        response.request = request
        return response

    http_client = _client(handler)
    client = NewsHttpClient("demo", client=http_client)

    assert client.get_json("https://api.example.test/json") == {"ok": True}
    assert client.get_text("https://api.example.test/feed") == "<rss />"
    client.close()


def test_http_client_text_response_allows_304_and_sanitizes_validators() -> None:
    responses = iter(
        (
            httpx.Response(
                200,
                content=b"<rss />",
                headers={
                    "content-type": "application/rss+xml",
                    "etag": '  "safe-etag"  ',
                    "last-modified": " Sat, 08 Aug 2026 00:00:00 GMT ",
                },
            ),
            httpx.Response(304, content=b"secret body", headers={"etag": '"same"'}),
        )
    )

    def handler(request: httpx.Request) -> httpx.Response:
        response = next(responses)
        response.request = request
        return response

    with NewsHttpClient("demo", client=_client(handler)) as client:
        success = client.get_text_response("https://api.example.test/feed")
        unchanged = client.get_text_response(
            "https://api.example.test/feed", allow_not_modified=True
        )

    assert success == NewsTextResponse(
        status_code=200,
        text="<rss />",
        etag='"safe-etag"',
        last_modified="Sat, 08 Aug 2026 00:00:00 GMT",
    )
    assert unchanged == NewsTextResponse(304, "", '"same"', None)


@pytest.mark.parametrize(
    "validator",
    [
        "x" * 257,
        "line\nbreak",
        "?api_key=secret",
        "Bearer hidden",
        "Authorization hidden",
        "Authorization: Bearer hidden",
        "https://user:password@example.test/value",
        "https://user%3Apass%40example.test/value",
        "https://user%253Apass%2540example.test/value",
        '"https://user:password@example.test/value"',
        'W/"https://user:password@example.test/value"',
        'W/"https%3A%2F%2Fuser%3Apassword%40example.test%2Fvalue"',
        'W/"https%253A%252F%252Fuser%253Apassword%2540example.test%252Fvalue"',
    ],
)
def test_http_client_discards_unsafe_http_validators(validator: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b"feed",
            headers={
                "content-type": "text/plain",
                "etag": validator,
                "last-modified": validator,
            },
            request=request,
        )

    with NewsHttpClient("demo", client=_client(handler)) as client:
        response = client.get_text_response("https://api.example.test/feed")

    assert response.etag is None
    assert response.last_modified is None
    assert "password" not in repr(response)


@pytest.mark.parametrize(
    "validator",
    [
        '"ordinary-etag"',
        'W/"ordinary-etag"',
        'W/"https://example.test/value"',
    ],
)
def test_http_client_retains_safe_wrapped_and_embedded_url_validators(
    validator: str,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b"feed",
            headers={"content-type": "text/plain", "etag": validator},
            request=request,
        )

    with NewsHttpClient("demo", client=_client(handler)) as client:
        response = client.get_text_response("https://api.example.test/feed")

    assert response.etag == validator


def test_http_client_rejects_304_without_explicit_opt_in() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            304,
            content=b"must not be accepted",
            headers={"content-type": "text/plain"},
            request=request,
        )

    with NewsHttpClient("demo", client=_client(handler)) as client:
        with pytest.raises(ProviderError) as captured:
            client.get_text_response("https://api.example.test/feed")

    assert captured.value.category == "invalid_response"


@pytest.mark.parametrize("content_type", [None, "text/html"])
def test_http_client_rejects_missing_or_wrong_json_content_type(
    content_type: str | None,
) -> None:
    headers = {} if content_type is None else {"content-type": content_type}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b'{"token": "secret"}', headers=headers, request=request)

    with NewsHttpClient("demo", client=_client(handler)) as client:
        with pytest.raises(ProviderError) as captured:
            client.get_json("https://private.example/path?api_key=hidden")

    assert captured.value.category == "invalid_response"
    assert captured.value.retryable is False
    assert "secret" not in str(captured.value)
    assert "hidden" not in str(captured.value)


def test_http_client_rejects_invalid_json_without_leaking_body() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b'{"api_key": "secret"',
            headers={"content-type": "application/json"},
            request=request,
        )

    with NewsHttpClient("demo", client=_client(handler)) as client:
        with pytest.raises(ProviderError) as captured:
            client.get_json("https://api.example.test/json")

    assert captured.value.category == "invalid_response"
    assert "api_key" not in str(captured.value)
    assert "secret" not in str(captured.value)
    _assert_safe_provider_error(
        captured.value,
        category="invalid_response",
        retryable=False,
    )


def test_http_client_maps_deep_json_recursion_to_safe_invalid_response() -> None:
    payload = ("[" * 10_000 + "0" + "]" * 10_000).encode()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=payload,
            headers={"content-type": "application/json"},
            request=request,
        )

    with NewsHttpClient("demo", client=_client(handler)) as client:
        with pytest.raises(ProviderError) as captured:
            client.get_json("https://api.example.test/deep")

    _assert_safe_provider_error(
        captured.value,
        category="invalid_response",
        retryable=False,
    )


def test_http_client_caps_decompressed_stream_at_five_mib() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            stream=_ChunkedStream((b"x" * (3 * 1024 * 1024), b"y" * (3 * 1024 * 1024))),
            request=request,
        )

    with NewsHttpClient("demo", client=_client(handler)) as client:
        with pytest.raises(ProviderError) as captured:
            client.get_json("https://api.example.test/large")

    assert captured.value.category == "invalid_response"
    assert captured.value.retryable is False


def test_http_client_maps_content_decoding_failure_as_invalid_response() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            stream=_ChunkedStream((b"not-a-valid-gzip-stream",)),
            headers={
                "content-type": "application/json",
                "content-encoding": "gzip",
            },
            request=request,
        )

    with NewsHttpClient("demo", client=_client(handler)) as client:
        with pytest.raises(ProviderError) as captured:
            client.get_json("https://api.example.test/compressed")

    assert captured.value.category == "invalid_response"
    assert captured.value.retryable is False
    _assert_safe_provider_error(
        captured.value,
        category="invalid_response",
        retryable=False,
    )


def test_http_client_maps_text_decoding_failure_to_safe_invalid_response() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b"\xff",
            headers={"content-type": "text/plain; charset=utf-8"},
            request=request,
        )

    with NewsHttpClient("demo", client=_client(handler)) as client:
        with pytest.raises(ProviderError) as captured:
            client.get_text("https://api.example.test/text")

    _assert_safe_provider_error(
        captured.value,
        category="invalid_response",
        retryable=False,
    )


@pytest.mark.parametrize(
    ("status_code", "category", "retryable"),
    [
        (401, "authentication", False),
        (403, "unavailable", False),
        (429, "rate_limited", True),
        (500, "unavailable", True),
        (503, "unavailable", True),
    ],
)
def test_http_client_maps_safe_status_errors(
    status_code: int,
    category: str,
    retryable: bool,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status_code,
            text="secret response body",
            headers={"retry-after": "7"},
            request=request,
        )

    with NewsHttpClient("demo", client=_client(handler)) as client:
        with pytest.raises(ProviderError) as captured:
            client.get_json("https://api.example.test/news?token=hidden")

    error = captured.value
    assert error.category == category
    assert error.status_code == status_code
    assert error.retryable is retryable
    assert error.retry_after_seconds == (7.0 if status_code in {429, 503} else None)
    assert "secret response body" not in str(error)
    assert "hidden" not in str(error)


def test_http_client_attaches_http_date_retry_after() -> None:
    retry_at = datetime.now(UTC) + timedelta(seconds=60)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            503,
            headers={"retry-after": format_datetime(retry_at, usegmt=True)},
            request=request,
        )

    with NewsHttpClient("demo", client=_client(handler)) as client:
        with pytest.raises(ProviderError) as captured:
            client.get_text("https://api.example.test/feed")

    assert captured.value.retry_after_seconds is not None
    assert 0.0 <= captured.value.retry_after_seconds <= 60.0


def test_http_client_maps_transport_errors_without_raw_exception_text() -> None:
    target_url = "".join(("https://", "private.example", "/path?token=hidden"))

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("api_key=secret transport detail", request=request)

    with NewsHttpClient("demo", client=_client(handler)) as client:
        with pytest.raises(ProviderError) as captured:
            client.get_json(target_url)

    error = captured.value
    assert error.category == "unavailable"
    assert error.retryable is True
    assert error.status_code is None
    assert "secret" not in str(error)
    assert "private.example" not in str(error)
    rendered_traceback = "".join(format_exception(error))
    assert "api_key=secret" not in rendered_traceback
    assert "private.example" not in rendered_traceback
    _assert_safe_provider_error(error, category="unavailable", retryable=True)


def test_http_client_maps_malformed_credential_url_to_safe_invalid_response() -> None:
    malformed_url = "".join(("https://[invalid", "?api_key=secret"))

    with NewsHttpClient("demo", client=_client(lambda request: httpx.Response(200))) as client:
        with pytest.raises(ProviderError) as captured:
            client.get_json(malformed_url)

    _assert_safe_provider_error(
        captured.value,
        category="invalid_response",
        retryable=False,
    )


@pytest.mark.parametrize("error_type", [ValueError, RuntimeError])
def test_http_client_maps_ordinary_stream_entry_errors_to_safe_invalid_response(
    error_type: type[Exception],
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        del request
        raise error_type("api_key=secret request construction detail")

    with NewsHttpClient("demo", client=_client(handler)) as client:
        with pytest.raises(ProviderError) as captured:
            client.get_json("https://api.example.test/news")

    _assert_safe_provider_error(
        captured.value,
        category="invalid_response",
        retryable=False,
    )


def test_http_client_supports_custom_text_content_type_and_closes_injected_client() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b"feed",
            headers={"content-type": "application/vnd.demo"},
            request=request,
        )

    injected = _client(handler)
    wrapper = NewsHttpClient("demo", client=injected)

    assert (
        wrapper.get_text(
            "https://api.example.test/feed",
            accepted_content_types=("application/vnd.demo",),
        )
        == "feed"
    )
    assert injected.is_closed is False
    wrapper.close()
    assert injected.is_closed is True


def test_http_client_context_manager_closes_client_after_error() -> None:
    injected = _client(
        lambda request: httpx.Response(
            200,
            content=b"not-json",
            headers={"content-type": "application/json"},
            request=request,
        )
    )

    with pytest.raises(ProviderError):
        with NewsHttpClient("demo", client=injected) as wrapper:
            wrapper.get_json("https://api.example.test/json")

    assert injected.is_closed is True


def test_provider_error_retry_after_extension_is_backward_compatible() -> None:
    legacy = ProviderError("legacy", retryable=False)
    delayed = ProviderError("retry later", retryable=True, retry_after_seconds=3.5)

    assert legacy.retry_after_seconds is None
    assert delayed.retry_after_seconds == 3.5


def test_registry_preserves_order_and_enumeration_performs_no_probes() -> None:
    sec = _Provider("sec")
    alpaca = _Provider("alpaca")
    registry = NewsProviderRegistry((sec, alpaca))

    assert PROVIDER_DISPLAY_ORDER == (
        "alpaca",
        "sec",
        "finnhub",
        "marketaux",
        "alpha_vantage",
        "gdelt",
        "yahoo",
        "federal_reserve",
        "openfda",
    )
    assert registry.names() == PROVIDER_DISPLAY_ORDER
    assert registry.get("alpaca") is alpaca
    assert registry.get("finnhub") is None
    assert registry.configured_providers() == (alpaca, sec)
    assert registry.selected(("sec", "alpaca", "finnhub")) == (
        ("sec", sec),
        ("alpaca", alpaca),
        ("finnhub", None),
    )
    assert alpaca.probe_calls == sec.probe_calls == 0


def test_registry_returns_explicit_unconfigured_placeholders() -> None:
    alpaca = _Provider("alpaca")

    probes = NewsProviderRegistry((alpaca,)).probes()

    assert tuple(probe.provider for probe in probes) == PROVIDER_DISPLAY_ORDER
    assert probes[0].state is NewsProviderState.HEALTHY
    assert all(probe.state is NewsProviderState.UNCONFIGURED for probe in probes[1:])
    assert all(probe.configured is False for probe in probes[1:])
    assert probes[1].capabilities == NEWS_PROVIDER_CAPABILITIES["sec"]


def test_registry_rejects_unknown_duplicate_and_mismatched_provider_contracts() -> None:
    with pytest.raises(ValueError, match="unknown news provider"):
        NewsProviderRegistry(
            (_Provider("unknown", capabilities=NewsProviderCapabilities(True, True)),)
        )

    with pytest.raises(ValueError, match="duplicate news provider"):
        NewsProviderRegistry((_Provider("alpaca"), _Provider("alpaca")))

    wrong_capabilities = NewsProviderCapabilities(False, False)
    with pytest.raises(ValueError, match="capabilities"):
        NewsProviderRegistry((_Provider("alpaca", capabilities=wrong_capabilities),))

    wrong_probe = _Provider("alpaca", probe_capabilities=wrong_capabilities)
    with pytest.raises(ValueError, match="probe capabilities"):
        NewsProviderRegistry((wrong_probe,)).probes()


def test_registry_rejects_probe_with_wrong_provider_name() -> None:
    provider = _Provider("alpaca")
    provider.probe = lambda: NewsProviderProbe(  # type: ignore[method-assign]
        "sec",
        True,
        NewsProviderState.HEALTHY,
        NEWS_PROVIDER_CAPABILITIES["alpaca"],
    )

    with pytest.raises(ValueError, match="probe provider"):
        NewsProviderRegistry((provider,)).probes()

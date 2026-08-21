from __future__ import annotations

import base64
import json
from collections.abc import Callable, Iterator, Mapping
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from traceback import format_exception

import pytest

from us_stock_quant.application.news_ports import NewsProvider
from us_stock_quant.domain.news import (
    NewsFetchRequest,
    NewsProviderState,
    NewsUniverseIdentity,
)
from us_stock_quant.infrastructure.federal_reserve_news_provider import (
    DEFAULT_FEDERAL_RESERVE_FEEDS,
    FederalReserveNewsProvider,
)
from us_stock_quant.infrastructure.gdelt_news_provider import GdeltNewsProvider
from us_stock_quant.infrastructure.news_provider_base import (
    NEWS_PROVIDER_CAPABILITIES,
    NewsTextResponse,
)
from us_stock_quant.infrastructure.openfda_news_provider import OpenFdaNewsProvider
from us_stock_quant.infrastructure.provider_errors import ProviderError
from us_stock_quant.infrastructure.yahoo_news_provider import YahooNewsProvider

FIXTURES = Path(__file__).parents[1] / "fixtures" / "news"
NOW = datetime(2026, 8, 8, 12, tzinfo=UTC)
HOSTILE_SENTINEL = "hostile-public-provider-secret-sentinel"


class _HostileMapping(Mapping[str, object]):
    def __getitem__(self, key: str) -> object:
        del key
        raise RuntimeError(HOSTILE_SENTINEL)

    def __iter__(self) -> Iterator[str]:
        raise RuntimeError(HOSTILE_SENTINEL)

    def __len__(self) -> int:
        raise RuntimeError(HOSTILE_SENTINEL)

    def __deepcopy__(self, memo: object) -> _HostileMapping:
        del memo
        return self


def _json_fixture(name: str) -> object:
    return json.loads((FIXTURES / name).read_text())


def _text_fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


def _request(
    *,
    universe: tuple[NewsUniverseIdentity, ...] = (
        NewsUniverseIdentity("AAPL", "Apple Inc."),
        NewsUniverseIdentity("NVDA", "NVIDIA Corporation"),
    ),
    cursor: str | None = None,
    limit: int = 100,
) -> NewsFetchRequest:
    return NewsFetchRequest(
        since=datetime(2026, 8, 1, 3, 4, 5, tzinfo=UTC),
        until=datetime(2026, 8, 8, 4, 5, 6, tzinfo=UTC),
        universe=universe,
        cursor=cursor,
        limit=limit,
        scope="all",
    )


class _JsonClient:
    def __init__(self, *results: object, default: object | None = None) -> None:
        self.results = list(results)
        self.default = {"articles": []} if default is None else default
        self.calls: list[tuple[str, dict[str, object], dict[str, str]]] = []

    def get_json(
        self,
        url: str,
        *,
        params: Mapping[str, object] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> object:
        self.calls.append((url, dict(params or {}), dict(headers or {})))
        result = self.results.pop(0) if self.results else deepcopy(self.default)
        if isinstance(result, BaseException):
            raise result
        return deepcopy(result)


class _TextClient:
    def __init__(self, *results: object) -> None:
        self.results = list(results)
        self.calls: list[tuple[str, dict[str, object], dict[str, str], bool]] = []

    def get_text_response(
        self,
        url: str,
        *,
        params: Mapping[str, object] | None = None,
        headers: Mapping[str, str] | None = None,
        accepted_content_types: tuple[str, ...] = (),
        allow_not_modified: bool = False,
    ) -> NewsTextResponse:
        del accepted_content_types
        self.calls.append((url, dict(params or {}), dict(headers or {}), allow_not_modified))
        result = self.results.pop(0)
        if isinstance(result, BaseException):
            raise result
        assert isinstance(result, NewsTextResponse)
        return result


class _YahooFactory:
    def __init__(self, results: Mapping[str, object]) -> None:
        self.results = dict(results)
        self.calls: list[tuple[str, int, str]] = []

    def __call__(self, symbol: str) -> object:
        parent = self

        class _Ticker:
            def get_news(self, *, count: int, tab: str) -> object:
                parent.calls.append((symbol, count, tab))
                result = parent.results.get(symbol, [])
                if isinstance(result, BaseException):
                    raise result
                return deepcopy(result)

        return _Ticker()


def _decode_cursor(value: str) -> object:
    padded = value + "=" * (-len(value) % 4)
    return json.loads(base64.urlsafe_b64decode(padded).decode())


def _encode_payload(payload: object) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(encoded).decode().rstrip("=")


def _assert_fixed_schema_error(captured: pytest.ExceptionInfo[ProviderError]) -> None:
    rendered = "".join(
        (str(captured.value), repr(captured.value), "".join(format_exception(captured.value)))
    )
    assert captured.value.category == "schema_changed"
    assert captured.value.retryable is False
    assert captured.value.__cause__ is captured.value.__context__ is None
    assert HOSTILE_SENTINEL not in rendered


@pytest.mark.parametrize(
    ("provider_name", "expected_official"),
    [("gdelt", False), ("yahoo", False), ("federal_reserve", True), ("openfda", True)],
)
def test_public_provider_maps_fixture_without_raw_body(
    provider_name: str,
    expected_official: bool,
) -> None:
    if provider_name == "gdelt":
        provider = GdeltNewsProvider(
            client=_JsonClient(_json_fixture("gdelt_articles.json")), clock=lambda: NOW
        )
    elif provider_name == "yahoo":
        factory = _YahooFactory({"AAPL": _json_fixture("yahoo_news.json"), "NVDA": []})
        provider = YahooNewsProvider(ticker_factory=factory, clock=lambda: NOW)
    elif provider_name == "federal_reserve":
        provider = FederalReserveNewsProvider(
            feeds=(("press_releases", "https://www.federalreserve.gov/feeds/press_all.xml"),),
            client=_TextClient(
                NewsTextResponse(200, _text_fixture("federal_reserve_feed.xml"), '"feed-1"', None)
            ),
            clock=lambda: NOW,
        )
    else:
        provider = OpenFdaNewsProvider(
            client=_JsonClient(
                _json_fixture("openfda_enforcement.json"),
                {"meta": {"last_updated": "2026-08-08"}, "results": []},
            ),
            clock=lambda: NOW,
        )

    page = provider.fetch(_request())

    assert page.request_count >= 1
    assert page.items
    assert all(item.is_official is expected_official for item in page.items)
    assert all("raw" not in item.metadata and "body" not in item.metadata for item in page.items)
    assert "must never be retained" not in repr(page)
    assert provider.capabilities == NEWS_PROVIDER_CAPABILITIES[provider_name]


def test_gdelt_chunks_sanitized_deterministic_terms_caps_calls_and_never_claims_symbols() -> None:
    universe = tuple(
        NewsUniverseIdentity(f"T{index:02d}", f'Company {index} " OR secret:key')
        for index in range(60)
    )
    client = _JsonClient(default={"articles": []})

    page = GdeltNewsProvider(client=client, clock=lambda: NOW).fetch(_request(universe=universe))

    assert len(client.calls) == page.request_count == 4
    for url, params, headers in client.calls:
        assert url == "https://api.gdeltproject.org/api/v2/doc/doc"
        assert headers == {}
        assert set(params) == {
            "query",
            "mode",
            "format",
            "maxrecords",
            "startdatetime",
            "enddatetime",
        }
        assert params["mode"] == "artlist"
        assert params["format"] == "json"
        assert params["maxrecords"] == 250
        assert params["startdatetime"] == "20260801030405"
        assert params["enddatetime"] == "20260808040506"
        assert "secret:key" not in str(params["query"])
        assert str(params["query"]).count(" OR ") <= 23
    assert page.exhausted is True
    assert page.next_cursor is None
    assert all(item.symbols == () for item in page.items)


def test_gdelt_spaces_requests_with_a_safe_margin_over_the_public_five_second_limit() -> None:
    elapsed = 0.0
    sleeps: list[float] = []

    def monotonic() -> float:
        return elapsed

    def sleep(seconds: float) -> None:
        nonlocal elapsed
        sleeps.append(seconds)
        elapsed += seconds

    universe = tuple(
        NewsUniverseIdentity(f"T{index:02d}", f"Company {index}") for index in range(13)
    )
    provider = GdeltNewsProvider(
        client=_JsonClient(default={"articles": []}),
        clock=lambda: NOW,
        monotonic=monotonic,
        sleeper=sleep,
    )

    page = provider.fetch(_request(universe=universe))

    assert page.request_count == 2
    assert sleeps == [6.0]


def test_gdelt_maps_http_200_rate_limit_body_failure_to_retryable_limit() -> None:
    provider = GdeltNewsProvider(
        client=_JsonClient(
            ProviderError(
                "invalid JSON",
                category="invalid_response",
                retryable=False,
                status_code=200,
            )
        ),
        clock=lambda: NOW,
        sleeper=lambda _seconds: None,
    )

    with pytest.raises(ProviderError) as captured:
        provider.fetch(_request(universe=()))

    assert captured.value.category == "rate_limited"
    assert captured.value.retryable is True
    assert captured.value.status_code == 200
    assert captured.value.retry_after_seconds == 6.0
    assert captured.value.consumed_requests == 1


def test_gdelt_empty_universe_is_one_generic_query_and_deduplicates_first_seen_id() -> None:
    payload = _json_fixture("gdelt_articles.json")
    assert isinstance(payload, dict)
    payload["articles"] = [payload["articles"][0], deepcopy(payload["articles"][0])]
    client = _JsonClient(payload)

    page = GdeltNewsProvider(client=client, clock=lambda: NOW).fetch(_request(universe=()))

    assert page.request_count == len(client.calls) == 1
    assert client.calls[0][1]["query"] == "sourcelang:english"
    assert len(page.items) == 1
    assert len(page.items[0].provider_item_id or "") == 64
    assert page.items[0].url == "https://news.example.test/apple-services"
    assert dict(page.items[0].metadata) == {
        "source_country": "United States",
        "language": "English",
        "domain": "news.example.test",
    }


def test_gdelt_discards_credential_like_source_fields_and_quarantines_time_overflow() -> None:
    payload = _json_fixture("gdelt_articles.json")
    assert isinstance(payload, dict)
    safe = payload["articles"][0]
    safe["domain"] = "Authorization Bearer hidden"
    unsafe = deepcopy(safe)
    unsafe["url"] = "https://news.example.test/overflow"
    unsafe["seendate"] = "999999999999999999999999999999999999"
    payload["articles"] = [safe, unsafe]

    page = GdeltNewsProvider(client=_JsonClient(payload), clock=lambda: NOW).fetch(
        _request(universe=())
    )

    assert page.items[0].source_name == "GDELT"
    assert "domain" not in page.items[0].metadata
    assert len(page.rejected) == 1
    assert "hidden" not in repr(page)


def test_gdelt_rejects_more_than_250_articles_as_fixed_schema_error() -> None:
    client = _JsonClient({"articles": [{} for _ in range(251)]})

    with pytest.raises(ProviderError) as captured:
        GdeltNewsProvider(client=client, clock=lambda: NOW).fetch(_request(universe=()))

    _assert_fixed_schema_error(captured)


def test_yahoo_maps_current_and_legacy_schemas_and_rotates_exact_groups() -> None:
    current = _json_fixture("yahoo_news.json")
    legacy = [
        {
            "uuid": "legacy-1",
            "title": "Legacy synthetic story",
            "publisher": "Legacy Publisher",
            "link": "https://legacy.example.test/story?token=discarded",
            "providerPublishTime": 1786096800,
            "relatedTickers": ["T10", "AAPL", "BAD TOKEN=secret"],
            "type": "STORY",
        }
    ]
    universe = tuple(
        NewsUniverseIdentity(f"T{index:02d}", f"Company {index}") for index in range(21)
    )
    factory = _YahooFactory({"T00": current, "T10": legacy})
    provider = YahooNewsProvider(ticker_factory=factory, clock=lambda: NOW)

    first = provider.fetch(_request(universe=universe, cursor="group:0"))
    second = provider.fetch(_request(universe=universe, cursor="group:1"))

    assert [call[0] for call in factory.calls[:10]] == [f"T{index:02d}" for index in range(10)]
    assert [call[0] for call in factory.calls[10:20]] == [
        f"T{index:02d}" for index in range(10, 20)
    ]
    assert all(call[1:] == (10, "news") for call in factory.calls)
    assert first.next_cursor == "group:1" and first.exhausted is False
    assert second.next_cursor == "group:2" and second.exhausted is False
    current_item = first.items[0]
    assert current_item.symbols == ("T00", "NVDA", "MSFT")
    assert current_item.url == "https://finance.example.test/nvidia"
    assert dict(current_item.metadata) == {"content_type": "STORY"}
    legacy_item = second.items[0]
    assert legacy_item.provider_item_id == "legacy-1"
    assert legacy_item.symbols == ("T10", "AAPL")
    assert legacy_item.url == "https://legacy.example.test/story"


@pytest.mark.parametrize(
    "published_at",
    ["2026-07-31T23:59:59Z", "2026-08-08T04:05:07Z"],
)
def test_yahoo_discards_news_outside_the_requested_time_window(published_at: str) -> None:
    stale = _json_fixture("yahoo_news.json")
    assert isinstance(stale, list)
    assert isinstance(stale[0], dict)
    assert isinstance(stale[0]["content"], dict)
    stale[0]["content"]["pubDate"] = published_at
    factory = _YahooFactory({"AAPL": stale})

    page = YahooNewsProvider(ticker_factory=factory, clock=lambda: NOW).fetch(
        _request(universe=(NewsUniverseIdentity("AAPL", "Apple"),))
    )

    assert page.items == ()
    assert page.rejected == ()
    assert page.request_count == 1


@pytest.mark.parametrize(
    "cursor",
    ["group:-1", "group:1x", "batch:1", "group:", "group:00", "group:01", "group:" + "9" * 5000],
)
def test_yahoo_rejects_invalid_cursor_before_calls(cursor: str) -> None:
    factory = _YahooFactory({})
    with pytest.raises(ValueError, match="^invalid Yahoo news cursor$") as captured:
        YahooNewsProvider(ticker_factory=factory, clock=lambda: NOW).fetch(_request(cursor=cursor))
    assert factory.calls == []
    assert captured.value.__cause__ is captured.value.__context__ is None


def test_yahoo_accepts_canonical_nine_digit_cursor() -> None:
    factory = _YahooFactory({})
    universe = tuple(
        NewsUniverseIdentity(f"T{index:02d}", f"Company {index}") for index in range(11)
    )

    page = YahooNewsProvider(ticker_factory=factory, clock=lambda: NOW).fetch(
        _request(universe=universe, cursor="group:999999999")
    )

    assert factory.calls == [("T10", 10, "news")]
    assert page.next_cursor == "group:0"


def test_yahoo_all_unknown_nonempty_rows_are_wholesale_schema_drift() -> None:
    factory = _YahooFactory({"AAPL": [{"unexpected": "shape"}]})
    provider = YahooNewsProvider(ticker_factory=factory, clock=lambda: NOW)

    with pytest.raises(ProviderError) as captured:
        provider.fetch(_request(universe=(NewsUniverseIdentity("AAPL", "Apple"),)))

    _assert_fixed_schema_error(captured)
    probe = YahooNewsProvider(
        ticker_factory=_YahooFactory({"AAPL": [{"unexpected": "shape"}]}),
        clock=lambda: NOW,
    ).probe()
    assert probe.state is NewsProviderState.UNAVAILABLE
    assert probe.message == "Yahoo News returned an invalid response."


@pytest.mark.parametrize(
    "drift",
    [
        {"content": None},
        {"content": {"headline": "unexpected nested shape"}},
        {"content": _HostileMapping()},
    ],
)
def test_yahoo_nested_wholesale_schema_drift_is_unavailable_and_chain_free(
    drift: object,
) -> None:
    provider = YahooNewsProvider(ticker_factory=_YahooFactory({"AAPL": [drift]}), clock=lambda: NOW)

    with pytest.raises(ProviderError) as captured:
        provider.fetch(_request(universe=(NewsUniverseIdentity("AAPL", "Apple"),)))

    _assert_fixed_schema_error(captured)
    probe = YahooNewsProvider(
        ticker_factory=_YahooFactory({"AAPL": [drift]}), clock=lambda: NOW
    ).probe()
    assert probe.state is NewsProviderState.UNAVAILABLE
    assert probe.message == "Yahoo News returned an invalid response."


def test_yahoo_mixed_valid_and_nested_drift_quarantines_only_drift() -> None:
    valid = _json_fixture("yahoo_news.json")
    assert isinstance(valid, list)
    provider = YahooNewsProvider(
        ticker_factory=_YahooFactory({"AAPL": [valid[0], {"content": {"headline": "unexpected"}}]}),
        clock=lambda: NOW,
    )

    page = provider.fetch(_request(universe=(NewsUniverseIdentity("AAPL", "Apple"),)))

    assert len(page.items) == 1
    assert len(page.rejected) == 1


def test_yahoo_structurally_current_but_malformed_row_is_quarantined() -> None:
    malformed = {
        "content": {
            "title": None,
            "canonicalUrl": None,
            "pubDate": None,
            "finance": None,
        }
    }
    provider = YahooNewsProvider(
        ticker_factory=_YahooFactory({"AAPL": [malformed]}), clock=lambda: NOW
    )

    page = provider.fetch(_request(universe=(NewsUniverseIdentity("AAPL", "Apple"),)))

    assert page.items == ()
    assert len(page.rejected) == 1


def test_yahoo_mixed_recognizable_and_unknown_rows_quarantines_only_unknown() -> None:
    valid = _json_fixture("yahoo_news.json")
    assert isinstance(valid, list)
    provider = YahooNewsProvider(
        ticker_factory=_YahooFactory({"AAPL": [valid[0], {"unexpected": "shape"}]}),
        clock=lambda: NOW,
    )

    page = provider.fetch(_request(universe=(NewsUniverseIdentity("AAPL", "Apple"),)))

    assert len(page.items) == 1
    assert len(page.rejected) == 1


def test_yahoo_rejects_more_than_ten_rows_per_ticker_as_fixed_schema_error() -> None:
    valid = _json_fixture("yahoo_news.json")
    assert isinstance(valid, list)
    provider = YahooNewsProvider(
        ticker_factory=_YahooFactory({"AAPL": [deepcopy(valid[0]) for _ in range(11)]}),
        clock=lambda: NOW,
    )

    with pytest.raises(ProviderError) as captured:
        provider.fetch(_request(universe=(NewsUniverseIdentity("AAPL", "Apple"),)))

    _assert_fixed_schema_error(captured)


def test_yahoo_invalid_root_is_schema_changed_and_bad_sibling_is_quarantined() -> None:
    valid = _json_fixture("yahoo_news.json")
    assert isinstance(valid, list)
    page = YahooNewsProvider(
        ticker_factory=_YahooFactory({"AAPL": [valid[0], _HostileMapping()]}),
        clock=lambda: NOW,
    ).fetch(_request(universe=(NewsUniverseIdentity("AAPL", "Apple"),)))
    assert len(page.items) == 1
    assert len(page.rejected) == 1
    assert HOSTILE_SENTINEL not in repr(page)

    with pytest.raises(ProviderError) as captured:
        YahooNewsProvider(
            ticker_factory=_YahooFactory({"AAPL": _HostileMapping()}), clock=lambda: NOW
        ).fetch(_request(universe=(NewsUniverseIdentity("AAPL", "Apple"),)))
    assert str(captured.value) == "Yahoo News returned an invalid response."
    assert captured.value.category == "schema_changed"
    assert captured.value.__cause__ is captured.value.__context__ is None


def test_federal_reserve_default_allowlist_is_official_deterministic_and_bounded() -> None:
    categories = [category for category, _ in DEFAULT_FEDERAL_RESERVE_FEEDS]
    assert categories == [
        "press_releases",
        "monetary_policy",
        "speeches",
        "testimony",
        "enforcement",
        "statistical_releases",
    ]
    assert len(DEFAULT_FEDERAL_RESERVE_FEEDS) <= 12
    assert dict(DEFAULT_FEDERAL_RESERVE_FEEDS)["statistical_releases"] == (
        "https://www.federalreserve.gov/feeds/datadownload.xml"
    )
    assert all(
        url.startswith("https://www.federalreserve.gov/feeds/")
        for _, url in DEFAULT_FEDERAL_RESERVE_FEEDS
    )

    with pytest.raises(ValueError, match="^invalid Federal Reserve feed allowlist$"):
        FederalReserveNewsProvider(feeds=(("press_releases", "https://evil.test/feeds/a.xml"),))
    with pytest.raises(ValueError, match="^invalid Federal Reserve feed allowlist$"):
        FederalReserveNewsProvider(
            feeds=(
                ("same", "https://www.federalreserve.gov/feeds/a.xml"),
                ("same", "https://www.federalreserve.gov/feeds/b.xml"),
            )
        )


def test_federal_reserve_keeps_healthy_feeds_when_one_feed_fails() -> None:
    client = _TextClient(
        NewsTextResponse(200, "<rss><channel /></rss>", '"working"', None),
        ProviderError(
            "missing feed",
            category="invalid_response",
            retryable=False,
            status_code=404,
        ),
    )
    provider = FederalReserveNewsProvider(
        feeds=(
            ("press_releases", "https://www.federalreserve.gov/feeds/press_all.xml"),
            ("statistical_releases", "https://www.federalreserve.gov/feeds/missing.xml"),
        ),
        client=client,
        clock=lambda: NOW,
    )

    page = provider.fetch(_request(universe=()))

    assert page.request_count == 2
    assert page.items == ()
    assert len(page.rejected) == 1
    assert page.rejected[0].provider_item_id == "statistical_releases"
    assert page.rejected[0].reason == "provider_subset_unavailable"
    assert dict(page.rejected[0].safe_fields) == {
        "reason_code": "invalid_response",
        "status_code": 404,
    }


def test_federal_reserve_304_roundtrip_retains_validators_and_advances_as_of() -> None:
    url = "https://www.federalreserve.gov/feeds/press_all.xml"
    first_client = _TextClient(
        NewsTextResponse(
            200, "<rss><channel /></rss>", ' "etag-1" ', "Sat, 08 Aug 2026 00:00:00 GMT"
        )
    )
    first = FederalReserveNewsProvider(
        feeds=(("press_releases", url),), client=first_client, clock=lambda: NOW
    ).fetch(_request(universe=()))
    decoded = _decode_cursor(first.next_cursor or "")
    assert decoded == {
        "as_of": "2026-08-08T04:05:06+00:00",
        "feeds": {
            "press_releases": {
                "etag": '"etag-1"',
                "last_modified": "Sat, 08 Aug 2026 00:00:00 GMT",
            }
        },
    }

    second_client = _TextClient(NewsTextResponse(304, "", None, None))
    second = FederalReserveNewsProvider(
        feeds=(("press_releases", url),), client=second_client, clock=lambda: NOW
    ).fetch(_request(universe=(), cursor=first.next_cursor))
    assert second.items == ()
    assert second.request_count == 1
    assert second.exhausted is True
    assert second_client.calls[0][2] == {
        "If-None-Match": '"etag-1"',
        "If-Modified-Since": "Sat, 08 Aug 2026 00:00:00 GMT",
    }
    assert second_client.calls[0][3] is True
    assert _decode_cursor(second.next_cursor or "")["feeds"] == decoded["feeds"]


@pytest.mark.parametrize(
    "validator",
    [
        "https://user:pass@example.test/etag",
        "https://user%3Apass%40example.test/etag",
        "https://user%253Apass%2540example.test/etag",
        '"https://user:pass@example.test/etag"',
        'W/"https://user:pass@example.test/etag"',
        'W/"https%3A%2F%2Fuser%3Apass%40example.test%2Fetag"',
        'W/"https%253A%252F%252Fuser%253Apass%2540example.test%252Fetag"',
    ],
)
def test_federal_reserve_rejects_encoded_userinfo_cursor_without_replay(
    validator: str,
) -> None:
    cursor = _encode_payload(
        {
            "as_of": "2026-08-08T04:05:06+00:00",
            "feeds": {"press_releases": {"etag": validator, "last_modified": None}},
        }
    )
    client = _TextClient()

    with pytest.raises(ValueError, match="^invalid Federal Reserve news cursor$") as captured:
        FederalReserveNewsProvider(
            feeds=(("press_releases", "https://www.federalreserve.gov/feeds/a.xml"),),
            client=client,
            clock=lambda: NOW,
        ).fetch(_request(cursor=cursor))

    assert client.calls == []
    assert captured.value.__cause__ is captured.value.__context__ is None
    rendered = "".join(
        (str(captured.value), repr(captured.value), "".join(format_exception(captured.value)))
    )
    assert "user:pass" not in rendered
    assert "user%3Apass" not in rendered


def test_federal_reserve_maximal_allowlist_cursor_roundtrips_within_bound() -> None:
    categories = tuple(f"c{index:02d}_" + "x" * 59 for index in range(12))
    assert all(len(category) == 63 for category in categories)
    feeds = tuple(
        (category, f"https://www.federalreserve.gov/feeds/{index}.xml")
        for index, category in enumerate(categories)
    )
    etag = "a" * 256
    modified = "b" * 256
    first_client = _TextClient(
        *(NewsTextResponse(200, "<rss><channel /></rss>", etag, modified) for _ in feeds)
    )
    first = FederalReserveNewsProvider(feeds=feeds, client=first_client, clock=lambda: NOW).fetch(
        _request(universe=())
    )

    assert first.next_cursor is not None
    assert len(first.next_cursor.encode()) <= 16_384

    second_client = _TextClient(*(NewsTextResponse(304, "", None, None) for _ in feeds))
    second = FederalReserveNewsProvider(feeds=feeds, client=second_client, clock=lambda: NOW).fetch(
        _request(universe=(), cursor=first.next_cursor)
    )
    assert second.request_count == 12
    assert all(
        call[2] == {"If-None-Match": etag, "If-Modified-Since": modified}
        for call in second_client.calls
    )


def test_federal_reserve_rejects_noncanonical_and_incomplete_cursors_before_calls() -> None:
    feeds = (
        ("press_releases", "https://www.federalreserve.gov/feeds/a.xml"),
        ("speeches", "https://www.federalreserve.gov/feeds/b.xml"),
    )
    canonical_payload = {
        "as_of": "2026-08-08T04:05:06+00:00",
        "feeds": {
            "press_releases": {"etag": None, "last_modified": None},
            "speeches": {"etag": None, "last_modified": None},
        },
    }
    canonical = _encode_payload(canonical_payload)
    incomplete = deepcopy(canonical_payload)
    del incomplete["feeds"]["speeches"]
    variants = (
        canonical + "=",
        base64.urlsafe_b64encode(json.dumps(canonical_payload, indent=1).encode())
        .decode()
        .rstrip("="),
        base64.urlsafe_b64encode(
            json.dumps(
                {"feeds": canonical_payload["feeds"], "as_of": canonical_payload["as_of"]},
                separators=(",", ":"),
            ).encode()
        )
        .decode()
        .rstrip("="),
        _encode_payload(incomplete),
    )
    for cursor in variants:
        client = _TextClient()
        with pytest.raises(ValueError, match="^invalid Federal Reserve news cursor$") as captured:
            FederalReserveNewsProvider(feeds=feeds, client=client, clock=lambda: NOW).fetch(
                _request(cursor=cursor)
            )
        assert client.calls == []
        assert captured.value.__cause__ is captured.value.__context__ is None


def test_federal_reserve_rejects_more_than_500_entries_as_fixed_schema_error() -> None:
    text = "<rss><channel>" + "<item />" * 501 + "</channel></rss>"
    provider = FederalReserveNewsProvider(
        feeds=(("press_releases", "https://www.federalreserve.gov/feeds/a.xml"),),
        client=_TextClient(NewsTextResponse(200, text, None, None)),
        clock=lambda: NOW,
    )

    with pytest.raises(ProviderError) as captured:
        provider.fetch(_request(universe=()))

    _assert_fixed_schema_error(captured)


def test_federal_reserve_caps_the_large_official_statistical_archive() -> None:
    items = "".join(
        f"""<item rdf:about="https://www.federalreserve.gov/feeds/data/{index}">
        <title>Statistical update {index}</title>
        <link>https://www.federalreserve.gov/feeds/data/{index}</link>
        <dc:date>2026-08-07T15:00:00Z</dc:date>
        </item>"""
        for index in range(501)
    )
    text = (
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
        'xmlns="http://purl.org/rss/1.0/" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/">'
        f"{items}</rdf:RDF>"
    )
    provider = FederalReserveNewsProvider(
        feeds=(
            (
                "statistical_releases",
                "https://www.federalreserve.gov/feeds/datadownload.xml",
            ),
        ),
        client=_TextClient(NewsTextResponse(200, text, None, None)),
        clock=lambda: NOW,
    )

    page = provider.fetch(_request(universe=()))

    assert len(page.items) == 100
    assert page.items[0].provider_item_id == "https://www.federalreserve.gov/feeds/data/0"
    assert page.items[-1].provider_item_id == "https://www.federalreserve.gov/feeds/data/99"


@pytest.mark.parametrize(
    "cursor",
    [
        "not-base64",
        base64.urlsafe_b64encode(b'{"as_of":null,"feeds":{},"extra":1}').decode().rstrip("="),
        base64.urlsafe_b64encode(
            b'{"as_of":"2026-08-08T00:00:00Z","feeds":{"press_releases":{"etag":"Bearer hidden"}}}'
        )
        .decode()
        .rstrip("="),
        "x" * 9000,
    ],
)
def test_federal_reserve_rejects_invalid_cursor_before_calls(cursor: str) -> None:
    client = _TextClient()
    with pytest.raises(ValueError, match="^invalid Federal Reserve news cursor$"):
        FederalReserveNewsProvider(
            feeds=(("press_releases", "https://www.federalreserve.gov/feeds/a.xml"),),
            client=client,
            clock=lambda: NOW,
        ).fetch(_request(cursor=cursor))
    assert client.calls == []


def test_federal_reserve_maps_rss_and_atom_quarantines_bad_items() -> None:
    rss = NewsTextResponse(200, _text_fixture("federal_reserve_feed.xml"), None, None)
    atom = NewsTextResponse(
        200,
        """<feed xmlns="http://www.w3.org/2005/Atom">
        <entry><id>atom-1</id><title>Official synthetic statistical release</title>
        <summary>Short atom excerpt.</summary><published>2026-08-07T15:00:00Z</published>
        <link href="https://www.federalreserve.gov/releases/example.htm" /></entry></feed>""",
        None,
        None,
    )
    client = _TextClient(rss, atom)
    provider = FederalReserveNewsProvider(
        feeds=(
            ("press_releases", "https://www.federalreserve.gov/feeds/a.xml"),
            ("statistical_releases", "https://www.federalreserve.gov/feeds/b.xml"),
        ),
        client=client,
        clock=lambda: NOW,
    )

    page = provider.fetch(_request(universe=()))

    assert [item.provider_item_id for item in page.items] == ["fed-guid-1", "atom-1"]
    assert [dict(item.metadata)["feed_category"] for item in page.items] == [
        "press_releases",
        "statistical_releases",
    ]
    assert page.items[0].event_at == datetime(2026, 8, 7, 18, tzinfo=UTC)
    assert page.items[1].event_at is None
    assert len(page.rejected) == 1
    assert (
        page.items[0].url
        == "https://www.federalreserve.gov/newsevents/pressreleases/monetary20260807a.htm"
    )


def test_federal_reserve_maps_the_official_rss_one_rdf_feed() -> None:
    rss_one = """<?xml version="1.0" encoding="utf-8"?>
    <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
      xmlns="http://purl.org/rss/1.0/" xmlns:dc="http://purl.org/dc/elements/1.1/">
      <channel rdf:about="http://www.federalreserve.gov/feeds/">
        <title>FRB: Data Download Program</title>
      </channel>
      <item rdf:about="http://www.federalreserve.gov/feeds/DataDownload.html#old">
        <title>Old statistical release</title>
        <link>http://www.federalreserve.gov/feeds/DataDownload.html#old</link>
        <dc:date>2019-10-17T09:15:00-04:00</dc:date>
      </item>
      <item rdf:about="http://www.federalreserve.gov/feeds/DataDownload.html#3939">
        <title>Official &mdash; statistical release update</title>
        <link>http://www.federalreserve.gov/feeds/DataDownload.html#3939</link>
        <description>Short official update.</description>
        <dc:date>2026-08-07T15:00:00-04:00</dc:date>
      </item>
    </rdf:RDF>"""
    provider = FederalReserveNewsProvider(
        feeds=(
            (
                "statistical_releases",
                "https://www.federalreserve.gov/feeds/datadownload.xml",
            ),
        ),
        client=_TextClient(NewsTextResponse(200, rss_one, None, None)),
        clock=lambda: NOW,
    )

    page = provider.fetch(_request(universe=()))

    assert len(page.items) == 1
    assert page.items[0].title == "Official — statistical release update"
    assert page.items[0].provider_item_id.endswith("#3939")
    assert page.items[0].published_at == datetime(2026, 8, 7, 19, tzinfo=UTC)
    assert page.items[0].url == "https://www.federalreserve.gov/feeds/DataDownload.html"


def test_openfda_once_per_day_cursor_params_and_dataset_timestamp_separation() -> None:
    payload = _json_fixture("openfda_enforcement.json")
    client = _JsonClient(payload, {"meta": {"last_updated": "2026-08-06"}, "results": []})
    provider = OpenFdaNewsProvider(client=client, clock=lambda: NOW)

    first = provider.fetch(_request(universe=(), limit=250))

    assert first.request_count == 2
    assert [call[0] for call in client.calls] == [
        "https://api.fda.gov/drug/enforcement.json",
        "https://api.fda.gov/device/enforcement.json",
    ]
    assert all(
        call[1] == {"search": "report_date:[20260801 TO 20260808]", "limit": 100}
        for call in client.calls
    )
    assert _decode_cursor(first.next_cursor or "") == {"device": "2026-08-08", "drug": "2026-08-08"}
    assert first.items[0].published_at == datetime(2026, 8, 7, tzinfo=UTC)
    assert dict(first.items[0].metadata)["dataset_last_updated"] == "2026-08-08"
    assert len(first.rejected) == 1

    client.calls.clear()
    second = provider.fetch(_request(universe=(), cursor=first.next_cursor))
    assert second.request_count == 0
    assert second.items == ()
    assert client.calls == []


def test_openfda_treats_official_no_matches_404_as_successful_empty_day() -> None:
    no_matches = ProviderError(
        "No matches found",
        category="invalid_response",
        retryable=False,
        status_code=404,
    )
    client = _JsonClient(no_matches, no_matches)

    page = OpenFdaNewsProvider(client=client, clock=lambda: NOW).fetch(_request(universe=()))

    assert page.items == ()
    assert page.rejected == ()
    assert page.request_count == 2
    assert _decode_cursor(page.next_cursor or "") == {
        "device": "2026-08-08",
        "drug": "2026-08-08",
    }


def test_openfda_rejects_more_than_requested_results_as_fixed_schema_error() -> None:
    provider = OpenFdaNewsProvider(
        client=_JsonClient({"results": [{} for _ in range(6)]}, default={"results": []}),
        clock=lambda: NOW,
    )

    with pytest.raises(ProviderError) as captured:
        provider.fetch(_request(universe=(), limit=5))

    _assert_fixed_schema_error(captured)


def test_openfda_rejects_noncanonical_cursors_before_calls() -> None:
    canonical_payload = {"device": None, "drug": None}
    canonical = _encode_payload(canonical_payload)
    variants = (
        canonical + "=",
        base64.urlsafe_b64encode(b'{"drug":null,"device":null}').decode().rstrip("="),
        base64.urlsafe_b64encode(b'{ "device": null, "drug": null }').decode().rstrip("="),
    )
    for cursor in variants:
        client = _JsonClient(default={"results": []})
        with pytest.raises(ValueError, match="^invalid openFDA news cursor$") as captured:
            OpenFdaNewsProvider(client=client, clock=lambda: NOW).fetch(
                _request(universe=(), cursor=cursor)
            )
        assert client.calls == []
        assert captured.value.__cause__ is captured.value.__context__ is None


@pytest.mark.parametrize(
    "cursor",
    [
        "not-base64",
        base64.urlsafe_b64encode(b'{"drug":null,"device":null,"extra":1}').decode().rstrip("="),
        base64.urlsafe_b64encode(b'{"drug":"today","device":null}').decode().rstrip("="),
    ],
)
def test_openfda_rejects_invalid_cursor_before_calls(cursor: str) -> None:
    client = _JsonClient(default={"results": []})
    with pytest.raises(ValueError, match="^invalid openFDA news cursor$"):
        OpenFdaNewsProvider(client=client, clock=lambda: NOW).fetch(
            _request(universe=(), cursor=cursor)
        )
    assert client.calls == []


@pytest.mark.parametrize(
    ("provider_factory", "failure", "state", "message"),
    [
        (
            lambda failure: GdeltNewsProvider(client=_JsonClient(failure), clock=lambda: NOW),
            ProviderError("raw", category="unavailable", retryable=True, status_code=503),
            NewsProviderState.DEGRADED,
            "GDELT News is temporarily unavailable.",
        ),
        (
            lambda failure: YahooNewsProvider(
                ticker_factory=_YahooFactory({"AAPL": failure}), clock=lambda: NOW
            ),
            ProviderError("raw", category="schema_changed", retryable=False),
            NewsProviderState.UNAVAILABLE,
            "Yahoo News returned an invalid response.",
        ),
        (
            lambda failure: FederalReserveNewsProvider(
                feeds=(("press_releases", "https://www.federalreserve.gov/feeds/a.xml"),),
                client=_TextClient(failure),
                clock=lambda: NOW,
            ),
            ProviderError("raw", category="rate_limited", retryable=True, status_code=429),
            NewsProviderState.DEGRADED,
            "Federal Reserve News is temporarily unavailable.",
        ),
        (
            lambda failure: OpenFdaNewsProvider(client=_JsonClient(failure), clock=lambda: NOW),
            ProviderError("raw", category="unavailable", retryable=False, status_code=403),
            NewsProviderState.UNAVAILABLE,
            "openFDA News access is unavailable.",
        ),
    ],
)
def test_public_probes_are_one_call_honest_and_chain_free(
    provider_factory: Callable[[ProviderError], NewsProvider],
    failure: ProviderError,
    state: NewsProviderState,
    message: str,
) -> None:
    provider = provider_factory(failure)
    probe = provider.probe()
    assert probe.state is state
    assert probe.message == message


@pytest.mark.parametrize(
    "provider",
    [
        GdeltNewsProvider(client=_JsonClient(_HostileMapping()), clock=lambda: NOW),
        OpenFdaNewsProvider(client=_JsonClient(_HostileMapping()), clock=lambda: NOW),
    ],
)
def test_public_hostile_roots_are_fixed_chain_free_schema_errors(
    provider: NewsProvider,
) -> None:
    with pytest.raises(ProviderError) as captured:
        provider.fetch(_request(universe=()))
    rendered = "".join(
        (str(captured.value), repr(captured.value), "".join(format_exception(captured.value)))
    )
    assert captured.value.category == "schema_changed"
    assert captured.value.retryable is False
    assert captured.value.__cause__ is captured.value.__context__ is None
    assert HOSTILE_SENTINEL not in rendered


def test_public_provider_reprs_are_fixed_and_safe() -> None:
    assert repr(GdeltNewsProvider(client=_JsonClient())) == "GdeltNewsProvider(configured=True)"
    assert (
        repr(YahooNewsProvider(ticker_factory=_YahooFactory({})))
        == "YahooNewsProvider(configured=True)"
    )
    assert repr(FederalReserveNewsProvider()) == "FederalReserveNewsProvider(configured=True)"
    assert repr(OpenFdaNewsProvider(client=_JsonClient())) == "OpenFdaNewsProvider(configured=True)"

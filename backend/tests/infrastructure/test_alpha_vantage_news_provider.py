from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from traceback import format_exception
from typing import cast

import pytest
from pydantic import SecretStr

from us_stock_quant.domain.news import (
    NewsFetchRequest,
    NewsProviderState,
    NewsUniverseIdentity,
)
from us_stock_quant.infrastructure.alpha_vantage_news_provider import AlphaVantageNewsProvider
from us_stock_quant.infrastructure.news_provider_base import NEWS_PROVIDER_CAPABILITIES
from us_stock_quant.infrastructure.provider_errors import ProviderError

FIXTURES = Path(__file__).parents[1] / "fixtures" / "news"
NOW = datetime(2026, 8, 8, 12, tzinfo=UTC)
HOSTILE_SENTINEL = "hostile-root-row-secret-sentinel"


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


def _fixture() -> object:
    return json.loads((FIXTURES / "alpha_vantage_feed.json").read_text())


def _priority_universe(size: int = 410) -> tuple[NewsUniverseIdentity, ...]:
    identities = [
        NewsUniverseIdentity("AAPL", "Apple", rank=1, is_holding=True),
        NewsUniverseIdentity("NVDA", "Nvidia", rank=2, is_top30=True),
        NewsUniverseIdentity("AAPL", "Apple duplicate", rank=1, is_holding=True),
    ]
    identities.extend(
        NewsUniverseIdentity(
            f"T{index:03d}",
            f"Company {index}",
            rank=index + 10,
            is_top30=True,
        )
        for index in range(max(0, size - 2))
    )
    return tuple(identities)


def _request(
    *,
    universe: tuple[NewsUniverseIdentity, ...] | None = None,
    cursor: str | None = None,
) -> NewsFetchRequest:
    return NewsFetchRequest(
        since=datetime(2026, 8, 1, 3, 4, 5, tzinfo=UTC),
        until=datetime(2026, 8, 8, 4, 5, 6, tzinfo=UTC),
        universe=_priority_universe() if universe is None else universe,
        cursor=cursor,
        limit=100,
        scope="all",
    )


class _JsonClient:
    def __init__(self, *results: object, default: object | None = None) -> None:
        self.results = list(results)
        self.default = {"feed": []} if default is None else default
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


def _provider(
    client: _JsonClient,
    *,
    topics: tuple[str, ...] = ("technology", "financial_markets"),
) -> AlphaVantageNewsProvider:
    return AlphaVantageNewsProvider(
        SecretStr("alpha-test-secret"),
        topics=topics,
        client=client,
        clock=lambda: NOW,
    )


def test_alpha_vantage_caps_priority_batches_at_eight_daily_requests() -> None:
    client = _JsonClient(default={"feed": []})
    provider = _provider(client)

    page = provider.fetch(_request())

    assert page.request_count == 8
    batches = [cast(str, call[1]["tickers"]).split(",") for call in client.calls]
    assert all(len(batch) <= 50 for batch in batches)
    assert batches[0][:2] == ["AAPL", "NVDA"]
    assert len({symbol for batch in batches for symbol in batch}) == 400
    assert page.covered_symbols == tuple(symbol for batch in batches for symbol in batch)
    assert page.next_cursor == "batch:8"
    assert page.exhausted is False
    assert client.calls[0] == (
        "https://www.alphavantage.co/query",
        {
            "function": "NEWS_SENTIMENT",
            "tickers": ",".join(batches[0]),
            "topics": "technology,financial_markets",
            "time_from": "20260801T0304",
            "time_to": "20260808T0405",
            "limit": 50,
            "apikey": "alpha-test-secret",
        },
        {},
    )
    assert provider.name == "alpha_vantage"
    assert provider.capabilities == NEWS_PROVIDER_CAPABILITIES["alpha_vantage"]


def test_alpha_vantage_resumes_and_zero_budget_preserves_cursor() -> None:
    resume_client = _JsonClient(default={"feed": []})
    page = _provider(resume_client).fetch(_request(cursor="batch:8"), requests_remaining=8)
    assert len(resume_client.calls) == 1
    assert cast(str, resume_client.calls[0][1]["tickers"]).split(",")[0] == "T398"
    assert page.next_cursor is None
    assert page.exhausted is True

    zero_client = _JsonClient(default={"feed": []})
    zero = _provider(zero_client).fetch(_request(cursor="batch:1"), requests_remaining=0)
    assert zero_client.calls == []
    assert zero.request_count == 0
    assert zero.next_cursor == "batch:1"
    assert zero.exhausted is False


@pytest.mark.parametrize("successful_requests", [0, 1])
def test_alpha_vantage_failure_reports_every_consumed_request(successful_requests: int) -> None:
    results = [{"feed": []}] * successful_requests
    results.append(ProviderError("wire failed", category="unavailable", retryable=True))
    client = _JsonClient(*results)

    with pytest.raises(ProviderError) as captured:
        _provider(client).fetch(_request(), requests_remaining=successful_requests + 1)

    assert captured.value.consumed_requests == successful_requests + 1
    assert len(client.calls) == successful_requests + 1


def test_alpha_vantage_uses_topics_for_market_wide_when_no_priority_exists() -> None:
    client = _JsonClient({"feed": []})
    universe = (
        NewsUniverseIdentity("AAPL", "Apple"),
        NewsUniverseIdentity("MSFT", "Microsoft"),
    )

    page = _provider(client, topics=(" Technology ", "technology", "ipo")).fetch(
        _request(universe=universe)
    )

    assert page.request_count == 1
    assert "tickers" not in client.calls[0][1]
    assert client.calls[0][1]["topics"] == "technology,ipo"
    assert page.exhausted is True


def test_alpha_vantage_market_wide_omits_topics_when_none_configured() -> None:
    client = _JsonClient({"feed": []})

    _provider(client, topics=()).fetch(_request(universe=()))

    assert "tickers" not in client.calls[0][1]
    assert "topics" not in client.calls[0][1]


@pytest.mark.parametrize("remaining", [-1, True, 1.5, "2"])
def test_alpha_vantage_rejects_invalid_budget_before_requests(remaining: object) -> None:
    client = _JsonClient(default={"feed": []})

    with pytest.raises(ValueError, match="^requests_remaining must be a nonnegative integer$"):
        _provider(client).fetch(_request(), requests_remaining=cast(int, remaining))

    assert client.calls == []


@pytest.mark.parametrize("cursor", ["batch:-1", "batch:1x", "group:1"])
def test_alpha_vantage_rejects_invalid_cursor_before_requests(cursor: str) -> None:
    client = _JsonClient(default={"feed": []})

    with pytest.raises(ValueError, match="^invalid Alpha Vantage news cursor$"):
        _provider(client).fetch(_request(cursor=cursor))

    assert client.calls == []


@pytest.mark.parametrize("topics", [("bad-topic",), ("white space",), ("秘密",)])
def test_alpha_vantage_rejects_unsafe_topics_at_construction(topics: tuple[str, ...]) -> None:
    with pytest.raises(ValueError, match="^invalid Alpha Vantage news topic$"):
        _provider(_JsonClient(), topics=topics)


def test_alpha_vantage_maps_sentiment_as_metadata_not_importance() -> None:
    client = _JsonClient(_fixture())
    universe = (
        NewsUniverseIdentity("AAPL", "Apple", is_holding=True),
        NewsUniverseIdentity("NVDA", "Nvidia"),
    )

    page = _provider(client).fetch(_request(universe=universe))

    assert len(page.items) == 1
    item = page.items[0]
    assert item.provider_item_id is not None
    assert len(item.provider_item_id) == 64
    assert item.symbols == ("AAPL",)
    assert item.url == "https://analysis.example.test/apple-outlook"
    assert dict(item.metadata) == {
        "overall_sentiment_label": "Somewhat-Bullish",
        "overall_sentiment_score": 0.245,
        "source_domain": "analysis.example.test",
        "entities": ("AAPL",),
    }
    assert "importance" not in item.metadata
    assert len(item.excerpt or "") <= 600
    assert [entry.provider_item_id for entry in page.rejected] == [None]
    rendered = repr(page)
    for forbidden in (
        "private-301",
        "full content",
        "ticker_sentiment_score",
        "relevance_score",
    ):
        assert forbidden not in rendered


def test_alpha_vantage_deterministic_fallback_id_deduplicates_items() -> None:
    payload = _fixture()
    assert isinstance(payload, dict)
    payload["feed"] = [payload["feed"][0], deepcopy(payload["feed"][0])]

    first = _provider(_JsonClient(payload)).fetch(
        _request(universe=(NewsUniverseIdentity("AAPL", "Apple", is_holding=True),))
    )
    second = _provider(_JsonClient(payload)).fetch(
        _request(universe=(NewsUniverseIdentity("AAPL", "Apple", is_holding=True),))
    )

    assert len(first.items) == 1
    assert first.items[0].provider_item_id == second.items[0].provider_item_id


@pytest.mark.parametrize("key", ["Information", "Note"])
def test_alpha_vantage_detects_rate_limit_before_feed_mapping(key: str) -> None:
    payload = {"feed": "malformed", key: "raw vendor quota details with apikey=private"}

    with pytest.raises(ProviderError) as captured:
        _provider(_JsonClient(payload)).fetch(_request(universe=()))

    assert str(captured.value) == "Alpha Vantage News rate limit reached."
    assert captured.value.category == "rate_limited"
    assert captured.value.retryable is True
    assert captured.value.__cause__ is None
    assert captured.value.__context__ is None
    assert "private" not in str(captured.value)


@pytest.mark.parametrize("payload", [[], {}, {"feed": {}}, {"news": []}])
def test_alpha_vantage_rejects_invalid_root_schema(payload: object) -> None:
    with pytest.raises(ProviderError) as captured:
        _provider(_JsonClient(payload)).fetch(_request(universe=()))

    assert str(captured.value) == "Alpha Vantage News returned an invalid response."
    assert captured.value.category == "schema_changed"
    assert captured.value.retryable is False
    assert captured.value.__cause__ is None
    assert captured.value.__context__ is None


def test_alpha_vantage_quarantines_percent_encoded_userinfo() -> None:
    payload = _fixture()
    assert isinstance(payload, dict)
    row = payload["feed"][0]
    row["url"] = "https://user%40example.test:pass%2Fvalue@analysis.example.test/item"
    payload["feed"] = [row]

    page = _provider(_JsonClient(payload)).fetch(
        _request(universe=(NewsUniverseIdentity("AAPL", "Apple", is_holding=True),))
    )

    assert page.items == ()
    assert page.rejected[0].provider_item_id is None
    assert "pass%2Fvalue" not in repr(page)


def test_alpha_vantage_unsafe_bearer_id_uses_deterministic_fallback() -> None:
    payload = _fixture()
    assert isinstance(payload, dict)
    payload["feed"][0]["id"] = "Bearer private-id"
    payload["feed"] = [payload["feed"][0]]

    page = _provider(_JsonClient(payload)).fetch(
        _request(universe=(NewsUniverseIdentity("AAPL", "Apple", is_holding=True),))
    )

    assert len(page.items) == 1
    assert page.items[0].provider_item_id != "Bearer private-id"
    assert len(page.items[0].provider_item_id or "") == 64
    assert "private-id" not in repr(page)


def test_alpha_vantage_contains_hostile_root_as_fixed_schema_error_and_honest_probe() -> None:
    request = _request(universe=())
    fetch_client = _JsonClient(_HostileMapping())

    with pytest.raises(ProviderError) as captured:
        _provider(fetch_client).fetch(request)

    rendered = "".join(
        (
            str(captured.value),
            repr(captured.value),
            "".join(format_exception(captured.value)),
        )
    )
    assert str(captured.value) == "Alpha Vantage News returned an invalid response."
    assert captured.value.category == "schema_changed"
    assert captured.value.retryable is False
    assert captured.value.__cause__ is None
    assert captured.value.__context__ is None
    assert HOSTILE_SENTINEL not in rendered

    probe_client = _JsonClient(_HostileMapping())
    probe = _provider(probe_client).probe()
    assert len(probe_client.calls) == 1
    assert probe.state is NewsProviderState.UNAVAILABLE
    assert probe.message == "Alpha Vantage News returned an invalid response."


def test_alpha_vantage_quarantines_hostile_mapping_row_and_keeps_valid_sibling() -> None:
    payload = _fixture()
    assert isinstance(payload, dict)
    payload["feed"] = [payload["feed"][0], _HostileMapping()]

    page = _provider(_JsonClient(payload)).fetch(
        _request(universe=(NewsUniverseIdentity("AAPL", "Apple", is_holding=True),))
    )

    assert len(page.items) == 1
    assert len(page.rejected) == 1
    assert page.rejected[0].provider_item_id is None
    assert dict(page.rejected[0].safe_fields) == {}
    assert HOSTILE_SENTINEL not in repr(page)


def test_alpha_vantage_quarantines_hostile_nested_ticker_and_keeps_valid_sibling() -> None:
    payload = _fixture()
    assert isinstance(payload, dict)
    valid = deepcopy(payload["feed"][0])
    valid["id"] = "alpha-valid-sibling"
    invalid = deepcopy(valid)
    invalid["id"] = "alpha-hostile-ticker"
    invalid["ticker_sentiment"] = [_HostileMapping()]
    payload["feed"] = [invalid, valid]

    page = _provider(_JsonClient(payload)).fetch(
        _request(universe=(NewsUniverseIdentity("AAPL", "Apple", is_holding=True),))
    )

    assert [item.provider_item_id for item in page.items] == ["alpha-valid-sibling"]
    assert len(page.rejected) == 1
    assert page.rejected[0].provider_item_id == "alpha-hostile-ticker"
    assert HOSTILE_SENTINEL not in repr(page)


def test_alpha_vantage_requires_nonblank_secretstr_at_construction() -> None:
    client = _JsonClient(default={"feed": []})

    for credential in (None, SecretStr(""), SecretStr("   "), "plain-text"):
        with pytest.raises(
            ValueError, match="^Alpha Vantage API key must be a nonblank SecretStr$"
        ):
            AlphaVantageNewsProvider(cast(SecretStr | None, credential), client=client)

    assert client.calls == []


@pytest.mark.parametrize(
    ("failure", "state", "message"),
    [
        (
            ProviderError("raw auth", category="authentication", retryable=False, status_code=401),
            NewsProviderState.UNAVAILABLE,
            "Alpha Vantage News authentication failed.",
        ),
        (
            ProviderError(
                "raw forbidden", category="unavailable", retryable=False, status_code=403
            ),
            NewsProviderState.UNAVAILABLE,
            "Alpha Vantage News access is unavailable.",
        ),
        (
            ProviderError("raw throttle", category="rate_limited", retryable=True, status_code=429),
            NewsProviderState.DEGRADED,
            "Alpha Vantage News is temporarily unavailable.",
        ),
        (
            ProviderError("raw schema", category="schema_changed", retryable=False),
            NewsProviderState.UNAVAILABLE,
            "Alpha Vantage News returned an invalid response.",
        ),
    ],
)
def test_alpha_vantage_probe_is_one_call_and_maps_honest_safe_states(
    failure: ProviderError,
    state: NewsProviderState,
    message: str,
) -> None:
    client = _JsonClient(failure)

    probe = _provider(client).probe()

    assert len(client.calls) == 1
    assert "tickers" not in client.calls[0][1]
    assert probe.configured is True
    assert probe.state is state
    assert probe.message == message


def test_alpha_vantage_empty_probe_is_healthy_and_repr_errors_are_secret_safe() -> None:
    healthy = _provider(_JsonClient({"feed": []}))
    assert healthy.probe().state is NewsProviderState.HEALTHY
    assert repr(healthy) == "AlphaVantageNewsProvider(configured=True)"

    failure = ProviderError(
        "authorization: bearer private-upstream-detail",
        category="unavailable",
        retryable=True,
    )
    broken = _provider(_JsonClient(failure))
    with pytest.raises(ProviderError) as captured:
        broken.fetch(_request(universe=()))
    rendered = "".join(
        (
            repr(broken),
            str(captured.value),
            repr(captured.value),
            "".join(format_exception(captured.value)),
        )
    )
    assert str(captured.value) == "Alpha Vantage News request failed."
    assert captured.value.__cause__ is None
    assert captured.value.__context__ is None
    for forbidden in ("alpha-test-secret", "private-upstream-detail"):
        assert forbidden not in rendered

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
from us_stock_quant.infrastructure.marketaux_news_provider import MarketauxNewsProvider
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
    return json.loads((FIXTURES / "marketaux_page.json").read_text())


def _universe(size: int = 120) -> tuple[NewsUniverseIdentity, ...]:
    identities = [
        NewsUniverseIdentity("AAPL", "Apple", rank=1, is_holding=True),
        NewsUniverseIdentity("NVDA", "Nvidia", rank=2, is_top30=True),
        NewsUniverseIdentity("AAPL", "Apple duplicate", rank=1, is_holding=True),
    ]
    identities.extend(
        NewsUniverseIdentity(f"T{index:03d}", f"Company {index}", rank=index + 10)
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
        universe=_universe() if universe is None else universe,
        cursor=cursor,
        limit=100,
        scope="all",
    )


class _JsonClient:
    def __init__(self, *results: object, default: object | None = None) -> None:
        self.results = list(results)
        self.default = {"data": []} if default is None else default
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


def _provider(client: _JsonClient) -> MarketauxNewsProvider:
    return MarketauxNewsProvider(
        SecretStr("marketaux-test-secret"), client=client, clock=lambda: NOW
    )


def test_marketaux_batches_symbols_and_stops_at_remaining_daily_budget() -> None:
    client = _JsonClient(default={"data": []})
    provider = _provider(client)

    page = provider.fetch(_request(), requests_remaining=2)

    assert page.request_count == 2
    batches = [cast(str, call[1]["symbols"]).split(",") for call in client.calls]
    assert all(len(batch) <= 50 for batch in batches)
    assert batches[0][:2] == ["AAPL", "NVDA"]
    assert len({symbol for batch in batches for symbol in batch}) == 100
    assert page.covered_symbols == tuple(symbol for batch in batches for symbol in batch)
    assert page.next_cursor == "batch:2"
    assert page.exhausted is False
    assert client.calls[0] == (
        "https://api.marketaux.com/v1/news/all",
        {
            "api_token": "marketaux-test-secret",
            "symbols": ",".join(batches[0]),
            "published_after": "2026-08-01T03:04:05+00:00",
            "published_before": "2026-08-08T04:05:06+00:00",
            "language": "en",
            "limit": 3,
        },
        {},
    )
    assert provider.name == "marketaux"
    assert provider.capabilities == NEWS_PROVIDER_CAPABILITIES["marketaux"]


def test_marketaux_resumes_cursor_and_exhausts_remaining_batches() -> None:
    client = _JsonClient(default={"data": []})

    page = _provider(client).fetch(_request(cursor="batch:1"), requests_remaining=99)

    assert len(client.calls) == 2
    assert cast(str, client.calls[0][1]["symbols"]).split(",")[0] == "T048"
    assert page.next_cursor is None
    assert page.exhausted is True


def test_marketaux_zero_budget_preserves_cursor_without_requests() -> None:
    client = _JsonClient(default={"data": []})

    page = _provider(client).fetch(_request(cursor="batch:1"), requests_remaining=0)

    assert client.calls == []
    assert page.request_count == 0
    assert page.next_cursor == "batch:1"
    assert page.exhausted is False


@pytest.mark.parametrize("successful_requests", [0, 1])
def test_marketaux_failure_reports_every_consumed_request(successful_requests: int) -> None:
    results = [{"data": []}] * successful_requests
    results.append(ProviderError("wire failed", category="unavailable", retryable=True))
    client = _JsonClient(*results)

    with pytest.raises(ProviderError) as captured:
        _provider(client).fetch(_request(), requests_remaining=successful_requests + 1)

    assert captured.value.consumed_requests == successful_requests + 1
    assert len(client.calls) == successful_requests + 1


@pytest.mark.parametrize("remaining", [-1, True, 1.5, "2"])
def test_marketaux_rejects_invalid_budget_before_requests(remaining: object) -> None:
    client = _JsonClient(default={"data": []})

    with pytest.raises(ValueError, match="^requests_remaining must be a nonnegative integer$"):
        _provider(client).fetch(_request(), requests_remaining=cast(int, remaining))

    assert client.calls == []


@pytest.mark.parametrize("cursor", ["batch:-1", "batch:1x", "group:1"])
def test_marketaux_rejects_invalid_cursor_before_requests(cursor: str) -> None:
    client = _JsonClient(default={"data": []})

    with pytest.raises(ValueError, match="^invalid Marketaux news cursor$"):
        _provider(client).fetch(_request(cursor=cursor))

    assert client.calls == []


def test_marketaux_market_wide_empty_universe_uses_one_batch_without_symbols() -> None:
    client = _JsonClient({"data": []})

    page = _provider(client).fetch(_request(universe=()))

    assert page.request_count == 1
    assert "symbols" not in client.calls[0][1]
    assert page.exhausted is True


def test_marketaux_maps_only_matched_entities_and_quarantines_malformed_sibling() -> None:
    client = _JsonClient(_fixture())
    universe = (
        NewsUniverseIdentity("AAPL", "Apple", is_holding=True),
        NewsUniverseIdentity("NVDA", "Nvidia", is_top30=True),
    )

    page = _provider(client).fetch(_request(universe=universe))

    assert len(page.items) == 1
    item = page.items[0]
    assert item.provider_item_id == "marketaux-201"
    assert item.symbols == ("AAPL", "NVDA")
    assert item.url == "https://wire.example.test/product-roundup"
    assert dict(item.metadata) == {
        "entities": ("AAPL", "NVDA"),
        "source_domain": "wire.example.test",
    }
    assert item.source_name == "Example Wire"
    assert [entry.provider_item_id for entry in page.rejected] == ["marketaux-bad-202"]
    rendered = repr(page)
    for forbidden in (
        "private-201",
        "full article body",
        "sentiment_score",
        "Unrelated vendor entity",
    ):
        assert forbidden not in rendered


def test_marketaux_deduplicates_items_and_strips_url_query_and_fragment() -> None:
    payload = _fixture()
    assert isinstance(payload, dict)
    payload["data"] = [payload["data"][0], deepcopy(payload["data"][0])]

    page = _provider(_JsonClient(payload)).fetch(
        _request(universe=(NewsUniverseIdentity("AAPL", "Apple"),))
    )

    assert len(page.items) == 1
    assert page.items[0].url == "https://wire.example.test/product-roundup"


def test_marketaux_quarantines_percent_encoded_userinfo_and_unsafe_id() -> None:
    payload = _fixture()
    assert isinstance(payload, dict)
    row = payload["data"][0]
    row["uuid"] = "https://vendor.test/item?api_key=private-id"
    row["url"] = "https://user%40example.test:pass%2Fvalue@wire.example.test/item"
    payload["data"] = [row]

    page = _provider(_JsonClient(payload)).fetch(
        _request(universe=(NewsUniverseIdentity("AAPL", "Apple"),))
    )

    assert page.items == ()
    assert page.rejected[0].provider_item_id is None
    assert dict(page.rejected[0].safe_fields) == {}
    assert "private-id" not in repr(page)
    assert "pass%2Fvalue" not in repr(page)


def test_marketaux_quarantine_omits_bearer_like_vendor_id() -> None:
    payload = _fixture()
    assert isinstance(payload, dict)
    payload["data"][0]["uuid"] = "Bearer private-id"
    payload["data"] = [payload["data"][0]]

    page = _provider(_JsonClient(payload)).fetch(
        _request(universe=(NewsUniverseIdentity("AAPL", "Apple"),))
    )

    assert page.items == ()
    assert page.rejected[0].provider_item_id is None
    assert "private-id" not in repr(page)


def test_marketaux_contains_hostile_root_as_fixed_schema_error_and_honest_probe() -> None:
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
    assert str(captured.value) == "Marketaux News returned an invalid response."
    assert captured.value.category == "schema_changed"
    assert captured.value.retryable is False
    assert captured.value.__cause__ is None
    assert captured.value.__context__ is None
    assert HOSTILE_SENTINEL not in rendered

    probe_client = _JsonClient(_HostileMapping())
    probe = _provider(probe_client).probe()
    assert len(probe_client.calls) == 1
    assert probe.state is NewsProviderState.UNAVAILABLE
    assert probe.message == "Marketaux News returned an invalid response."


def test_marketaux_quarantines_hostile_mapping_row_and_keeps_valid_sibling() -> None:
    payload = _fixture()
    assert isinstance(payload, dict)
    payload["data"] = [payload["data"][0], _HostileMapping()]

    page = _provider(_JsonClient(payload)).fetch(
        _request(universe=(NewsUniverseIdentity("AAPL", "Apple"),))
    )

    assert [item.provider_item_id for item in page.items] == ["marketaux-201"]
    assert len(page.rejected) == 1
    assert page.rejected[0].provider_item_id is None
    assert dict(page.rejected[0].safe_fields) == {}
    assert HOSTILE_SENTINEL not in repr(page)


def test_marketaux_quarantines_hostile_nested_entity_and_keeps_valid_sibling() -> None:
    payload = _fixture()
    assert isinstance(payload, dict)
    valid = deepcopy(payload["data"][0])
    invalid = deepcopy(valid)
    invalid["uuid"] = "marketaux-hostile-entity"
    invalid["entities"] = [_HostileMapping()]
    payload["data"] = [invalid, valid]

    page = _provider(_JsonClient(payload)).fetch(
        _request(universe=(NewsUniverseIdentity("AAPL", "Apple"),))
    )

    assert [item.provider_item_id for item in page.items] == ["marketaux-201"]
    assert len(page.rejected) == 1
    assert page.rejected[0].provider_item_id == "marketaux-hostile-entity"
    assert HOSTILE_SENTINEL not in repr(page)


@pytest.mark.parametrize("payload", [[], {}, {"data": {}}, {"news": []}])
def test_marketaux_rejects_invalid_root_schema(payload: object) -> None:
    with pytest.raises(ProviderError) as captured:
        _provider(_JsonClient(payload)).fetch(_request(universe=()))

    assert str(captured.value) == "Marketaux News returned an invalid response."
    assert captured.value.category == "schema_changed"
    assert captured.value.retryable is False
    assert captured.value.__cause__ is None
    assert captured.value.__context__ is None


def test_marketaux_requires_nonblank_secretstr_at_construction() -> None:
    client = _JsonClient(default={"data": []})

    for credential in (None, SecretStr(""), SecretStr("   "), "plain-text"):
        with pytest.raises(ValueError, match="^Marketaux API key must be a nonblank SecretStr$"):
            MarketauxNewsProvider(cast(SecretStr | None, credential), client=client)

    assert client.calls == []


@pytest.mark.parametrize(
    ("failure", "state", "message"),
    [
        (
            ProviderError("raw auth", category="authentication", retryable=False, status_code=401),
            NewsProviderState.UNAVAILABLE,
            "Marketaux News authentication failed.",
        ),
        (
            ProviderError(
                "raw forbidden", category="unavailable", retryable=False, status_code=403
            ),
            NewsProviderState.UNAVAILABLE,
            "Marketaux News access is unavailable.",
        ),
        (
            ProviderError("raw throttle", category="rate_limited", retryable=True, status_code=429),
            NewsProviderState.DEGRADED,
            "Marketaux News is temporarily unavailable.",
        ),
        (
            ProviderError("raw schema", category="schema_changed", retryable=False),
            NewsProviderState.UNAVAILABLE,
            "Marketaux News returned an invalid response.",
        ),
    ],
)
def test_marketaux_probe_is_one_call_and_maps_honest_safe_states(
    failure: ProviderError,
    state: NewsProviderState,
    message: str,
) -> None:
    client = _JsonClient(failure)

    probe = _provider(client).probe()

    assert len(client.calls) == 1
    assert "symbols" not in client.calls[0][1]
    assert probe.configured is True
    assert probe.state is state
    assert probe.message == message


def test_marketaux_empty_probe_is_healthy_and_repr_errors_are_secret_safe() -> None:
    healthy = _provider(_JsonClient({"data": []}))
    assert healthy.probe().state is NewsProviderState.HEALTHY
    assert repr(healthy) == "MarketauxNewsProvider(configured=True)"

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
    assert str(captured.value) == "Marketaux News request failed."
    assert captured.value.__cause__ is None
    assert captured.value.__context__ is None
    for forbidden in ("marketaux-test-secret", "private-upstream-detail"):
        assert forbidden not in rendered
